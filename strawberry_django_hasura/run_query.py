"""A read-only resource whose rows come from Python, not from a model.

Clients see the same queries as for a model. A :class:`RowSource` returns the
rows. :class:`InMemoryRowSource` filters, sorts and pages them in Python; a
source that reads another system can do that there.
"""

from __future__ import annotations

import dataclasses
import re
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from enum import Enum
from typing import Any, Protocol, cast

import strawberry
from django.db.models import F
from strawberry import UNSET
from strawberry.types import get_object_definition
from strawberry.types.base import StrawberryList, StrawberryOptional
from strawberry.types.enum import StrawberryEnumDefinition
from strawberry_django_aggregates import AggregateBuilder, make_row_model

from .comparisons import IDComparison, JSONComparison
from .connection import capped_limit, validate_pagination
from .filtering import (
    LIKE_OPERATORS,
    PORTABLE_LOOKUPS,
    check_regex,
    hasura_like_matches,
    validate_comparison_operand,
)
from .grouping import GroupField, _RowSourceGroups, build_groups_fields
from .inputs import (
    ID_WIRE_NAME,
    build_bool_exp,
    build_order_by,
    comparison_for_python_type,
    host_module,
)
from .ordering import order_clauses
from .resource import HasuraResource

# --- the in-memory dialect evaluator (Python sibling of where_to_q) ----------


def _ordered(
    op: Callable[[Any, Any], bool],
) -> Callable[[Any, Any], bool]:
    """Leave out a row whose value is null or can't be compared."""

    def predicate(value: Any, operand: Any) -> bool:
        if value is None:
            return False
        try:
            return op(value, operand)
        except TypeError:
            return False

    return predicate


def _like_op(name: str) -> Callable[[Any, Any], bool]:
    negated = name.startswith("n")
    return lambda value, operand: (
        hasura_like_matches(
            value, operand, case_sensitive=LIKE_OPERATORS[name]
        )
        is not negated
    )


# Hasura comparison attr (the python name behind the ``_eq`` wire field) -> a
# ``(row_value, operand) -> bool`` predicate. Mirrors ``filtering._LOOKUPS`` —
# the same portable operator set, evaluated in Python instead of compiled to a
# Django lookup.
_LOOKUP_OPS: dict[str, Callable[[Any, Any], bool]] = {
    "eq": lambda value, operand: value == operand,
    "neq": lambda value, operand: value != operand,
    "gt": _ordered(lambda value, operand: value > operand),
    "gte": _ordered(lambda value, operand: value >= operand),
    "lt": _ordered(lambda value, operand: value < operand),
    "lte": _ordered(lambda value, operand: value <= operand),
    "in_": lambda value, operand: value in operand,
    "nin": lambda value, operand: value not in operand,
    # The positive ``like`` family does not match a NULL row (Django's
    # ``col LIKE x`` is unknown for NULL → excluded); the negated family does
    # match NULL (verified: Django's ``filter(~Q(col__contains=x))`` returns
    # NULL rows, the same three-valued logic as ``_neq`` / ``_nin``).
    **{name: _like_op(name) for name in LIKE_OPERATORS},
    "iregex": lambda value, operand: (
        value is not None
        and re.search(operand, str(value), re.IGNORECASE) is not None
    ),
    "contains": lambda value, operand: _json_contains(value, operand),
}

# The two sibling builders must accept the same portable operator set: the
# model path compiles ``filtering._LOOKUPS`` to ORM lookups, this path runs
# ``_LOOKUP_OPS`` in Python. Adding an operator to one map but not the other
# would silently diverge the resources — fail loud at import instead.
if set(_LOOKUP_OPS) != PORTABLE_LOOKUPS:
    raise RuntimeError(
        "run_query._LOOKUP_OPS must mirror filtering._LOOKUPS key-for-key; "
        f"differs by {set(_LOOKUP_OPS) ^ PORTABLE_LOOKUPS}"
    )


def _json_equal(value: Any, operand: Any) -> bool:
    """JSON structural equality, keeping booleans distinct from numbers."""
    if isinstance(value, dict) and isinstance(operand, dict):
        return value.keys() == operand.keys() and all(
            _json_equal(value[key], item) for key, item in operand.items()
        )
    if isinstance(value, list) and isinstance(operand, list):
        return len(value) == len(operand) and all(
            _json_equal(left, right)
            for left, right in zip(value, operand, strict=True)
        )
    if type(value) in (int, float) and type(operand) in (int, float):
        return bool(value == operand)
    return type(value) is type(operand) and bool(value == operand)


def _json_contains(value: Any, operand: Any, *, nested: bool = False) -> bool:
    """JSONB containment: object subsets and unordered array subsets.

    Structure is preserved; scalar strings compare exactly. PostgreSQL's
    top-level array/primitive exception does not flatten nested containers.
    """
    if isinstance(operand, dict):
        return isinstance(value, dict) and all(
            key in value and _json_contains(value[key], item, nested=True)
            for key, item in operand.items()
        )
    if isinstance(operand, list):
        return isinstance(value, list) and all(
            any(_json_contains(item, wanted, nested=True) for item in value)
            for wanted in operand
        )
    if isinstance(value, list) and not nested:
        return any(_json_equal(item, operand) for item in value)
    return _json_equal(value, operand)


def _comparison_matches(value: Any, comparison: Any) -> bool | None:
    """AND together every operator set on one field comparison.

    The public ``id`` surface is GraphQL ``String`` (operands deserialize
    to ``str``), but a row's id may be ``int`` / ``uuid``; coerce the value
    to text for an ``IDComparison`` so ``_eq`` / ``_in`` / ``_neq`` agree with
    ``<res>_by_pk`` (which matches by string) for non-string ids.

    Unmapped operators are rejected up front by :func:`_validate_where` (once
    per request, so an empty row source still fails loud), not here.
    """
    compare_value = (
        str(value)
        if value is not None and isinstance(comparison, IDComparison)
        else value
    )
    constrained = False
    for attr, predicate in _LOOKUP_OPS.items():
        operand = getattr(comparison, attr, UNSET)
        if operand is UNSET:
            continue
        constrained = True
        if isinstance(comparison, JSONComparison) and attr in {"eq", "neq"}:
            equal = _json_equal(compare_value, operand)
            matched = equal if attr == "eq" else not equal
        else:
            matched = predicate(compare_value, operand)
        if not matched:
            return False
    is_null = getattr(comparison, "is_null", UNSET)
    if is_null is not UNSET and (value is None) != bool(is_null):
        return False
    return True if constrained or is_null is not UNSET else None


def _validate_comparison(comparison: Any) -> None:
    """Raise if a field comparison sets an operator the evaluator cannot map.

    Mirrors ``filtering.comparison_to_q``: an operator this path does not
    evaluate raises rather than being silently dropped — on a permission-naive
    read a dropped filter would *widen* the result set.
    """
    for field in dataclasses.fields(comparison):
        operand = getattr(comparison, field.name, UNSET)
        validate_comparison_operand(field.name, operand)
        if field.name == "iregex" and operand is not UNSET:
            check_regex(operand)
        if field.name in _LOOKUP_OPS or field.name == "is_null":
            continue
        if operand is not UNSET:
            raise ValueError(
                f"filter operator {field.name!r} is accepted in the SDL but "
                "not supported by the in-memory row source"
            )


def _validate_where(where: Any) -> None:
    """Walk a ``<res>_bool_exp`` once, raising on any unmapped operator.

    Run once per request (before iterating rows) so the fail-fast fires even
    when the row source is empty — unlike a per-row check, which a zero-row
    source would skip, silently accepting an unsupported filter.
    """
    if where is None or where is UNSET:
        return
    for field in dataclasses.fields(where):
        value = getattr(where, field.name, UNSET)
        if value is UNSET or value is None:
            continue
        if field.name in ("and_", "or_"):
            for sub in value:
                _validate_where(sub)
        elif field.name == "not_":
            _validate_where(value)
        else:
            _validate_comparison(value)


def _where_result(where: Any, row: Any) -> bool | None:
    """Evaluate a validated predicate; None preserves Django's empty Q."""
    if where is None or where is UNSET:
        return None
    constrained = False
    for field in dataclasses.fields(where):
        value = getattr(where, field.name, UNSET)
        if value is UNSET or value is None:
            continue
        result: bool | None
        if field.name in {"and_", "or_"}:
            children = [
                child
                for sub in value
                if (child := _where_result(sub, row)) is not None
            ]
            combine = all if field.name == "and_" else any
            result = combine(children) if children else None
        elif field.name == "not_":
            child = _where_result(value, row)
            result = not child if child is not None else None
        else:
            result = _comparison_matches(_row_value(row, field.name), value)
        if result is False:
            return False
        constrained |= result is not None
    return True if constrained else None


def _row_value(row: Any, name: str) -> Any:
    value = getattr(row, name, None)
    # Enum comparisons use the declared string-value contract, consistently
    # for ordinary Enum, IntEnum, and string enum rows and for ordering.
    if isinstance(value, Enum):
        return str(value.value)
    # Non-pk UUID fields also use String_comparison_exp.
    return str(value) if isinstance(value, uuid.UUID) else value


def _sort_key(
    value: Any, *, nulls_first: bool, descending: bool
) -> tuple[bool, Any]:
    # Python reverses the whole key for descending order, so invert the null
    # group before sorting. The placeholder never compares with real values.
    before_reverse = nulls_first != descending
    null_group = value is not None if before_reverse else value is None
    return (null_group, "" if value is None else value)


def _field_sorter(
    name: str, *, nulls_first: bool, descending: bool
) -> Callable[[Any], tuple[bool, Any]]:
    return lambda row: _sort_key(
        _row_value(row, name),
        nulls_first=nulls_first,
        descending=descending,
    )


def order_rows(
    rows: Sequence[Any],
    order_by: list[Any] | None,
    *,
    id_field: str | None = None,
) -> list[Any]:
    """Sort rows. ``id_field`` comes last, so that pages never overlap."""
    clauses = order_clauses(order_by)
    if id_field is not None:
        clauses = [*clauses, F(id_field).asc(nulls_last=True)]
    result = list(rows)
    for clause in reversed(clauses):
        descending = clause.descending
        field = cast(Any, clause.expression).name
        result.sort(
            key=_field_sorter(
                field,
                nulls_first=bool(clause.nulls_first),
                descending=descending,
            ),
            reverse=descending,
        )
    return result


def apply_in_memory(
    rows: Iterable[Any],
    where: Any,
    order_by: list[Any] | None,
    limit: int | None,
    offset: int | None,
    *,
    id_field: str | None = None,
) -> list[Any]:
    """Filter, sort and page rows."""
    validate_pagination(limit, offset)
    _validate_where(where)
    matched = [row for row in rows if _where_result(where, row) is not False]
    ordered = order_rows(matched, order_by, id_field=id_field)
    start = offset or 0
    return ordered[start:] if limit is None else ordered[start : start + limit]


# --- the row source seam (pushdown) ------------------------------------------


class RowSource(Protocol):
    """Returns the rows of a computed resource.

    ``query`` filters, sorts and pages them; ``count`` counts all that match.
    With ``limit=None`` it must return every matching row, because groups are
    made from them.
    """

    def query(
        self,
        info: strawberry.Info,
        *,
        where: Any,
        order_by: list[Any] | None,
        limit: int | None,
        offset: int | None,
    ) -> list[Any]: ...

    def count(self, info: strawberry.Info, *, where: Any) -> int: ...


class InMemoryRowSource:
    """A :class:`RowSource` over the rows ``get_rows(info)`` returns.

    It calls ``get_rows`` for every list and count, and keeps nothing.
    """

    def __init__(
        self,
        get_rows: Callable[[strawberry.Info], Iterable[Any]],
        *,
        id_field: str = ID_WIRE_NAME,
    ):
        self._get_rows = get_rows
        self._id_field = id_field

    def _rows(self, info: strawberry.Info) -> list[Any]:
        return list(self._get_rows(info))

    def query(
        self,
        info: strawberry.Info,
        *,
        where: Any,
        order_by: list[Any] | None,
        limit: int | None,
        offset: int | None,
    ) -> list[Any]:
        validate_pagination(limit, offset)
        return apply_in_memory(
            self._rows(info),
            where,
            order_by,
            limit,
            offset,
            id_field=self._id_field,
        )

    def count(self, info: strawberry.Info, *, where: Any) -> int:
        _validate_where(where)
        return sum(
            1
            for row in self._rows(info)
            if _where_result(where, row) is not False
        )


# --- the builder -------------------------------------------------------------


def _node_field_types(node: type) -> dict[str, Any]:
    """The type of each field, by its Python name."""
    definition = get_object_definition(node)
    if definition is None:
        raise TypeError(f"{node!r} is not a strawberry type")
    return {field.python_name: field.type for field in definition.fields}


def _node_field_python_types(node: type) -> dict[str, Any]:
    """The scalar of each field, by its Python name."""
    return {
        name: _python_type_of(field_type)
        for name, field_type in _node_field_types(node).items()
    }


def _group_column_type(field_type: Any) -> Any:
    """The column type to group by. An enum stays an enum; a list raises."""
    if isinstance(field_type, StrawberryOptional):
        field_type = field_type.of_type
    if isinstance(field_type, StrawberryList):
        raise TypeError("a list column has no single group key")
    if isinstance(field_type, StrawberryEnumDefinition):
        return field_type.wrapped_cls
    return field_type


def _group_row_model(
    res: str,
    prefix: str,
    field_types: Mapping[str, Any],
    groupable: Sequence[str],
) -> Any:
    """Describe the columns to group by as a model without a table."""
    columns: dict[str, Any] = {}
    for column in groupable:
        try:
            columns[column] = _group_column_type(field_types[column])
        except TypeError as exc:
            raise TypeError(
                f"hasura_run_query_resource({res!r}) cannot group by "
                f"column {column!r}: {exc}"
            ) from exc
    try:
        return make_row_model(prefix, columns)
    except TypeError as exc:
        raise TypeError(
            f"hasura_run_query_resource({res!r}) cannot group by its "
            f"declared column(s): {exc}"
        ) from exc


def _python_type_of(field_type: Any) -> Any:
    """The scalar to filter by. An enum is filtered by its text value."""
    while hasattr(field_type, "of_type"):
        field_type = field_type.of_type
    if isinstance(field_type, StrawberryEnumDefinition) or hasattr(
        field_type, "_enum_definition"
    ):
        return str
    if (
        field_type is strawberry.ID
        or getattr(field_type, "__name__", None) == "ID"
    ):
        return strawberry.ID
    return field_type


def _count_aggregate_type(name: str) -> type:
    """Build the aggregate type: computed rows only have a ``count``."""
    aggregate = type(
        f"{name}__aggregate", (), {"__annotations__": {"count": int}}
    )
    return strawberry.type(aggregate, name=f"{name}_aggregate_fields")


def _aggregate_container(
    res: str,
    node: type,
    source: RowSource,
    count_type: type,
    max_rows: int | None,
) -> type:
    """Build ``<res>_aggregate``, as ``connection`` does for a queryset."""

    def resolve_aggregate(self: Any, info: strawberry.Info) -> Any:
        return count_type(count=source.count(info, where=self.where))

    resolve_aggregate.__annotations__ = {
        "self": Any,
        "info": strawberry.Info,
        "return": count_type,
    }

    def resolve_nodes(self: Any, info: strawberry.Info) -> Any:
        return source.query(
            info, where=self.where, order_by=None, limit=max_rows, offset=None
        )

    resolve_nodes.__annotations__ = {
        "self": Any,
        "info": strawberry.Info,
        "return": list[node],  # type: ignore[valid-type]
    }

    namespace: dict[str, Any] = {
        "__annotations__": {"where": strawberry.Private[Any]},  # type: ignore[misc]
        "aggregate": strawberry.field(resolver=resolve_aggregate),
        "nodes": strawberry.field(resolver=resolve_nodes),
    }
    container = type(f"{res}__container", (), namespace)
    return strawberry.type(container, name=f"{res}_aggregate")


def hasura_run_query_resource(
    node: type,
    *,
    name: str,
    filterable: Sequence[str],
    sortable: Sequence[str],
    source: RowSource,
    id_field: str = ID_WIRE_NAME,
    max_rows: int | None = None,
    groupable: Sequence[str] | None = None,
    max_groups: int | None = None,
    group_fields: Mapping[str, GroupField] | None = None,
) -> HasuraResource:
    """Build a read-only resource whose rows come from ``source``.

    ``node`` is the type of a row, and gives each column its type. The other
    arguments work as for ``hasura_resource``. ``id_field`` is the field
    ``<name>_by_pk`` reads and must be in ``filterable``. Grouping reads all
    matching rows, and its ``aggregate`` only has ``count``.
    """
    res = name
    capped_limit(None, max_rows)
    capped_limit(None, max_groups)
    groupable = list(groupable or [])
    module = host_module(res)
    node_types = _node_field_types(node)
    field_types = _node_field_python_types(node)
    missing = [
        col
        for col in (*filterable, *sortable, *groupable)
        if col not in field_types
    ]
    if missing:
        raise TypeError(
            f"hasura_run_query_resource({name!r}) declares unknown node "
            f"field(s) {missing!r}"
        )
    if id_field not in filterable:
        # ``<res>_by_pk`` filters by it.
        raise TypeError(
            f"hasura_run_query_resource({name!r}) id_field {id_field!r} must "
            f"be listed in filterable {list(filterable)!r}"
        )
    bool_exp = build_bool_exp(
        res,
        {
            col: (
                IDComparison
                if col == id_field
                else comparison_for_python_type(field_types[col])
            )
            for col in filterable
        },
        module,
    )
    order_by_input = build_order_by(res, list(sortable), module)
    count_type = _count_aggregate_type(res)
    container = _aggregate_container(res, node, source, count_type, max_rows)

    groups_field: Any = None
    groups_count_field: Any = None
    groups_types: list[type] = []
    if groupable:
        row_model = _group_row_model(res, res, node_types, groupable)
        group_builder = AggregateBuilder(
            model=row_model,
            name_prefix=res,
            aggregate_fields=[],
            group_by_fields=groupable,
        )

        def group_rows(info: strawberry.Info, where: Any) -> list[Any]:
            return source.query(
                info, where=where, order_by=None, limit=None, offset=None
            )

        groups_field, groups_count_field, groups_types = build_groups_fields(
            builder=group_builder,
            built=group_builder.build(),
            aggregate_type=count_type,
            resource_name=res,
            filter_type=bool_exp,
            executor=_RowSourceGroups(rows=group_rows, row_model=row_model),
            max_groups=max_groups,
            group_fields=group_fields,
            order_by_type=order_by_input,
        )

    def resolve_list(
        self: Any,
        info: strawberry.Info,
        where: Any = None,
        order_by: Any = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Any]:
        validate_pagination(limit, offset)
        return source.query(
            info,
            where=where,
            order_by=order_by,
            limit=capped_limit(limit, max_rows),
            offset=offset,
        )

    resolve_list.__annotations__ = {
        "self": Any,
        "info": strawberry.Info,
        "where": bool_exp | None,
        "order_by": list[order_by_input] | None,  # type: ignore[valid-type]
        "limit": int | None,
        "offset": int | None,
        "return": list[node],  # type: ignore[valid-type]
    }

    def resolve_aggregate(
        self: Any, info: strawberry.Info, where: Any = None
    ) -> Any:
        return container(where=where)

    resolve_aggregate.__annotations__ = {
        "self": Any,
        "info": strawberry.Info,
        "where": bool_exp | None,
        "return": container,
    }

    def resolve_by_pk(self: Any, info: strawberry.Info, id: str) -> Any | None:
        where = bool_exp(**{id_field: IDComparison(eq=id)})
        rows = source.query(
            info, where=where, order_by=None, limit=1, offset=None
        )
        return rows[0] if rows else None

    resolve_by_pk.__annotations__ = {
        "self": Any,
        "info": strawberry.Info,
        "id": str,
        "return": node | None,
    }

    query_fields = {
        res: strawberry.field(resolver=resolve_list, name=res),
        f"{res}_aggregate": strawberry.field(
            resolver=resolve_aggregate, name=f"{res}_aggregate"
        ),
        f"{res}_by_pk": strawberry.field(
            resolver=resolve_by_pk, name=f"{res}_by_pk"
        ),
    }
    if groupable:
        query_fields[f"{res}_groups"] = groups_field
        query_fields[f"{res}_groups_count"] = groups_count_field
    query = strawberry.type(type(f"{res}__query", (), query_fields))
    mutation = strawberry.type(type(f"{res}__mutation", (), {}))
    return HasuraResource(
        query=query,
        mutation=mutation,
        types=[container, count_type, bool_exp, order_by_input, *groups_types],
        name=res,
        node_type=node,
    )
