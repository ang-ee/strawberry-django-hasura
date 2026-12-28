"""Group rows and total each group: ``<res>_groups``.

Hasura v2 has no such query and refine never sends one, so its shape follows
Hasura v3. ``strawberry-django-aggregates`` makes the types and runs the
query; this module gives them Hasura's names. The rows of a computed resource
are grouped in Python, with the same types.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from inspect import Parameter, Signature
from keyword import iskeyword
from typing import Any, Protocol, cast

import strawberry
from django.db.models import Q, QuerySet
from django.db.models.expressions import Combinable
from strawberry.annotation import StrawberryAnnotation
from strawberry.types import get_object_definition
from strawberry_django.resolvers import django_resolver
from strawberry_django_aggregates import (
    AggregateOp,
    GranularityNotApplicable,
    OrderFieldNotAllowed,
    compute_aggregation,
    compute_row_aggregation,
    shape_aggregate_row,
)

from .aggregation import _ops_from_aggregate_blocks, _selected_fields
from .connection import capped_limit, validate_pagination
from .errors import bad_input
from .filtering import filter_queryset, where_to_q
from .having import build_having, flatten_having
from .inputs import choices_enum_of, host_module, name_like_hasura
from .paths import path_column

GroupByExpressionProvider = Callable[
    [strawberry.Info, QuerySet[Any], list[tuple[str, Any]]],
    Mapping[str, Combinable],
]

Spec = list[tuple[str, Any]]
Requested = list[tuple[AggregateOp, str | None]]


@dataclasses.dataclass(frozen=True)
class GroupFieldBatch:
    """One page of groups, as the ``resolve`` of a :class:`GroupField` gets it.

    ``groups`` have their ``key`` and ``aggregate``. ``where`` is the filter
    the client sent, ``group_by`` lists ``(path, granularity)``, and
    ``arguments`` are those of this field.
    """

    info: strawberry.Info
    groups: Sequence[Any]
    where: Any
    group_by: Sequence[tuple[str, Any]]
    arguments: Mapping[str, Any]


@dataclasses.dataclass(frozen=True)
class GroupFieldInputs:
    """The inputs of the resource that a group field can take as arguments."""

    order_by: type | None


@dataclasses.dataclass(frozen=True)
class GroupField:
    """A field added to each group, filled for a whole page at once.

    ``resolve`` returns one value for each group, in the same order. If it
    raises, every group gets that error. It must itself read only rows the
    client may see. ``arguments`` maps names to types, or is a function that
    gets :class:`GroupFieldInputs` and returns such a mapping.
    """

    type: Any
    resolve: Callable[[GroupFieldBatch], Sequence[Any]]
    arguments: (
        Mapping[str, Any] | Callable[[GroupFieldInputs], Mapping[str, Any]]
    ) = dataclasses.field(default_factory=dict)
    defaults: Mapping[str, Any] = dataclasses.field(default_factory=dict)
    description: str | None = None


@dataclasses.dataclass
class _GroupPage:
    """One page of groups, and what each added field returned for it."""

    where: Any
    group_by: Sequence[tuple[str, Any]]
    groups: list[Any] = dataclasses.field(default_factory=list)
    outcomes: dict[tuple[str, str], Sequence[Any] | Exception] = (
        dataclasses.field(default_factory=dict)
    )


# GraphQL reserves ``__`` names, so no added field can have these.
_PAGE = "__group_page"
_INDEX = "__group_index"


def _group_field_resolver(
    name: str, declared: GroupField, parameters: Sequence[Parameter]
) -> Any:
    """Resolve the page once, and return the value of this group."""

    def resolve(self: Any, info: strawberry.Info, **selected: Any) -> Any:
        page: _GroupPage = getattr(self, _PAGE)
        key = (name, str(info.path.key))
        if key not in page.outcomes:
            outcome: Sequence[Any] | Exception
            try:
                outcome = declared.resolve(
                    GroupFieldBatch(
                        info=info,
                        groups=page.groups,
                        where=page.where,
                        group_by=page.group_by,
                        arguments=selected,
                    )
                )
            except Exception as error:  # noqa: BLE001 - re-raised per group
                outcome = error
            else:
                if len(outcome) != len(page.groups):
                    outcome = ValueError(
                        f"Group field {name!r} returned {len(outcome)} values "
                        f"for {len(page.groups)} groups."
                    )
            page.outcomes[key] = outcome
        outcome = page.outcomes[key]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome[getattr(self, _INDEX)]

    resolve.__signature__ = Signature(  # type: ignore[attr-defined]
        [
            Parameter("self", Parameter.POSITIONAL_OR_KEYWORD, annotation=Any),
            Parameter(
                "info",
                Parameter.POSITIONAL_OR_KEYWORD,
                annotation=strawberry.Info,
            ),
            *parameters,
        ],
        return_annotation=declared.type,
    )
    resolve.__annotations__ = {
        "self": Any,
        "info": strawberry.Info,
        **{parameter.name: parameter.annotation for parameter in parameters},
        "return": declared.type,
    }
    resolve.__name__ = name
    return resolve


def _group_field(
    name: str, declared: GroupField, inputs: GroupFieldInputs
) -> Any:
    arguments = (
        declared.arguments(inputs)
        if callable(declared.arguments)
        else declared.arguments
    )
    parameters = _group_field_parameters(name, arguments, declared.defaults)
    return strawberry.field(
        resolver=django_resolver(
            _group_field_resolver(name, declared, parameters)
        ),
        name=name,
        description=declared.description,
    )


def _group_field_parameters(
    field: str, arguments: Mapping[str, Any], defaults: Mapping[str, Any]
) -> list[Parameter]:
    """Turn the declared arguments into parameters, or refuse them."""
    for name, annotation in arguments.items():
        if (
            not isinstance(name, str)
            or not name.isidentifier()
            or iskeyword(name)
            or name.startswith("__")
            or name in {"self", "root", "info"}
        ):
            raise TypeError(
                f"group field {field!r} arguments name {name!r} is an invalid "
                "or reserved Python parameter name"
            )
        if isinstance(annotation, str) or annotation is None:
            raise TypeError(
                f"group field {field!r} arguments type for {name!r} must be "
                "an input type, not a string annotation or None"
            )
    if stray := sorted(defaults.keys() - arguments.keys()):
        raise TypeError(
            f"group field {field!r} arguments defaults name no argument: "
            f"{stray}"
        )
    return [
        Parameter(
            name,
            Parameter.KEYWORD_ONLY,
            annotation=annotation,
            default=defaults.get(name, Parameter.empty),
        )
        for name, annotation in arguments.items()
    ]


class GroupExecutor(Protocol):
    """Groups the rows of a resource: ``rows`` one page, ``count`` all groups.

    Both get arguments already translated for ``strawberry-django-aggregates``.
    """

    def rows(
        self,
        info: strawberry.Info,
        where: Any,
        spec: Spec,
        requested: Requested,
        having: dict[str, Any],
        order_by: list[tuple[str, str, str | None]],
        limit: int | None,
        offset: int,
    ) -> list[dict[str, Any]]: ...

    def count(
        self,
        info: strawberry.Info,
        where: Any,
        spec: Spec,
        requested: Requested,
        having: dict[str, Any],
    ) -> int: ...


class _QuerysetGroups:
    """Group the rows of a model in SQL."""

    def __init__(
        self,
        *,
        builder: Any,
        filtered_queryset: Callable[[strawberry.Info, Any], QuerySet[Any]],
        get_group_by_expressions: GroupByExpressionProvider | None,
    ) -> None:
        self._builder = builder
        self._filtered = filtered_queryset
        self._expressions = get_group_by_expressions

    def _source(
        self, info: strawberry.Info, where: Any, spec: Spec
    ) -> tuple[QuerySet[Any], Mapping[str, Combinable] | None]:
        qs = self._filtered(info, where)
        if self._expressions is None:
            return qs, None
        return qs, self._expressions(info, qs, spec)

    def rows(
        self,
        info: strawberry.Info,
        where: Any,
        spec: Spec,
        requested: Requested,
        having: dict[str, Any],
        order_by: list[tuple[str, str, str | None]],
        limit: int | None,
        offset: int,
    ) -> list[dict[str, Any]]:
        qs, expressions = self._source(info, where, spec)
        rows: list[dict[str, Any]] = compute_aggregation(
            qs,
            group_by=spec,
            aggregates=requested,
            group_by_expressions=expressions,
            having=having,
            order_by=order_by,
            limit=limit,
            offset=offset,
            json_paths=self._builder.json_paths,
        )
        return rows

    def count(
        self,
        info: strawberry.Info,
        where: Any,
        spec: Spec,
        requested: Requested,
        having: dict[str, Any],
    ) -> int:
        qs, expressions = self._source(info, where, spec)
        return int(
            self._builder.count_groups(
                qs,
                spec,
                requested,
                having,
                group_by_expressions=expressions,
            )
        )


class _RowSourceGroups:
    """Group the rows of a ``RowSource`` in Python."""

    def __init__(
        self,
        *,
        rows: Callable[[strawberry.Info, Any], list[Any]],
        row_model: Any,
    ) -> None:
        self._rows = rows
        self._row_model = row_model

    def rows(
        self,
        info: strawberry.Info,
        where: Any,
        spec: Spec,
        requested: Requested,
        having: dict[str, Any],
        order_by: list[tuple[str, str, str | None]],
        limit: int | None,
        offset: int,
    ) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = compute_row_aggregation(
            self._rows(info, where),
            model=self._row_model,
            group_by=spec,
            aggregates=requested,
            having=having,
            order_by=order_by,
            limit=limit,
            offset=offset,
        )
        return rows

    def count(
        self,
        info: strawberry.Info,
        where: Any,
        spec: Spec,
        requested: Requested,
        having: dict[str, Any],
    ) -> int:
        return len(
            compute_row_aggregation(
                self._rows(info, where),
                model=self._row_model,
                group_by=spec,
                aggregates=requested,
                having=having,
            )
        )


def make_groups_field(
    *,
    builder: Any,
    built: Any,
    resource_name: str,
    filter_type: type,
    get_queryset: Any,
    prepare_filter_queryset: Callable[[QuerySet[Any], Q], QuerySet[Any]]
    | None = None,
    id_column: str = "pk",
    max_groups: int | None = None,
    get_group_by_expressions: GroupByExpressionProvider | None = None,
    group_fields: Mapping[str, GroupField] | None = None,
    order_by_type: type | None = None,
    linked_ids: Mapping[str, str] | None = None,
) -> tuple[Any, Any, list[type]]:
    """Group the rows of a model, see :func:`build_groups_fields`."""

    def filtered_queryset(info: strawberry.Info, where: Any) -> QuerySet[Any]:
        qs: QuerySet[Any] = get_queryset(info)
        return filter_queryset(
            qs,
            where_to_q(where, id_column=id_column, model=builder.model),
            prepare_queryset=prepare_filter_queryset,
        )

    return build_groups_fields(
        builder=builder,
        built=built,
        aggregate_type=built.aggregate_type,
        resource_name=resource_name,
        filter_type=filter_type,
        executor=_QuerysetGroups(
            builder=builder,
            filtered_queryset=filtered_queryset,
            get_group_by_expressions=get_group_by_expressions,
        ),
        max_groups=max_groups,
        group_fields=group_fields,
        order_by_type=order_by_type,
        linked_ids=linked_ids,
    )


def build_groups_fields(
    *,
    builder: Any,
    built: Any,
    aggregate_type: type,
    resource_name: str,
    filter_type: type,
    executor: GroupExecutor,
    max_groups: int | None = None,
    group_fields: Mapping[str, GroupField] | None = None,
    order_by_type: type | None = None,
    linked_ids: Mapping[str, str] | None = None,
) -> tuple[Any, Any, list[type]]:
    """Build ``<res>_groups`` and ``<res>_groups_count``, and their types.

    ``aggregate_type`` is the type ``<res>_aggregate`` has too. ``linked_ids``
    maps the path of a linked record's id to its name for the client.
    """
    group_fields = dict(group_fields or {})
    if clash := sorted({"key", "aggregate"} & group_fields.keys()):
        raise ValueError(
            f"Group fields {clash} collide with {resource_name}_group fields"
        )
    for name in group_fields:
        if not name.isidentifier() or iskeyword(name) or name.startswith("__"):
            raise TypeError(f"Group field name {name!r} is not a field name")
    module = host_module(resource_name)
    group_key_type = built.group_key_type
    own_enums = _use_own_enums(builder, group_key_type)
    linked_ids = linked_ids or {}
    _name_linked_ids(group_key_type, built.groupable_field_enum, linked_ids)
    path_of = {name: path for path, name in linked_ids.items()}
    group_by_spec = built.group_by_spec
    name_like_hasura(
        builder.name_prefix,
        aggregate_type,
        group_key_type,
        group_by_spec,
        built.group_order_input,
    )
    having_input = build_having(
        builder.name_prefix, aggregate_type, built.having_input, module
    )
    group_order_input = built.group_order_input

    annotations: dict[str, Any] = {
        "key": group_key_type,
        "aggregate": aggregate_type,
    }
    namespace: dict[str, Any] = {
        "__module__": module.__name__,
        "__annotations__": annotations,
    }
    if group_fields:
        annotations[_PAGE] = strawberry.Private[_GroupPage]
        annotations[_INDEX] = strawberry.Private[int]
        namespace[_PAGE] = None
        namespace[_INDEX] = 0
        inputs = GroupFieldInputs(order_by=order_by_type)
        for name, declared in group_fields.items():
            namespace[name] = _group_field(name, declared, inputs)
    group_type = strawberry.type(
        type(f"{resource_name}_group", (), namespace),
        name=f"{resource_name}_group",
    )

    def resolve_groups(
        self: Any,
        info: strawberry.Info,
        group_by: list[Any],
        where: Any = None,
        having: Any = None,
        order_by: Any = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Any]:
        del self
        validate_pagination(limit, offset)
        spec = builder.translate_group_by(group_by)
        requested = _requested_group_ops(info, builder.json_paths)
        having_dict = builder.translate_having(
            flatten_having(having, built.having_input), requested
        )
        order_terms = builder.translate_order_by(
            [
                dataclasses.replace(
                    term, field=path_of.get(term.field, term.field)
                )
                for term in order_by or []
            ],
            spec,
            requested,
        )
        rows = executor.rows(
            info,
            where,
            spec,
            requested,
            having_dict,
            order_terms,
            capped_limit(limit, max_groups),
            offset or 0,
        )
        page = _GroupPage(where=where, group_by=spec) if group_fields else None
        groups = [
            group_type(
                key=_with_own_enums(
                    builder.shape_group_key(group_key_type, row, spec),
                    own_enums,
                ),
                aggregate=shape_aggregate_row(
                    aggregate_type,
                    row,
                    requested,
                    json_paths=builder.json_paths,
                ),
                **({_PAGE: page, _INDEX: index} if page is not None else {}),
            )
            for index, row in enumerate(rows)
        ]
        if page is not None:
            page.groups = groups
        return groups

    resolve_groups.__annotations__ = {
        "self": Any,
        "info": strawberry.Info,
        "group_by": list[group_by_spec],  # type: ignore[valid-type]
        "where": filter_type | None,
        "having": having_input | None,
        "order_by": list[group_order_input] | None,  # type: ignore[valid-type]
        "limit": int | None,
        "offset": int | None,
        "return": list[group_type],  # type: ignore[valid-type]
    }

    def resolve_groups_count(
        self: Any,
        info: strawberry.Info,
        group_by: list[Any],
        where: Any = None,
        having: Any = None,
    ) -> int:
        del self
        spec = builder.translate_group_by(group_by)
        requested: Requested = [(AggregateOp.COUNT, None)]
        having_dict = builder.translate_having(
            flatten_having(having, built.having_input), requested
        )
        return executor.count(info, where, spec, requested, having_dict)

    resolve_groups_count.__annotations__ = {
        "self": Any,
        "info": strawberry.Info,
        "group_by": list[group_by_spec],  # type: ignore[valid-type]
        "where": filter_type | None,
        "having": having_input | None,
        "return": int,
    }
    types = [
        group_type,
        group_key_type,
        group_by_spec,
        having_input,
        group_order_input,
    ]
    return (
        strawberry.field(
            resolver=django_resolver(_refusing_bad_input()(resolve_groups)),
            name=f"{resource_name}_groups",
        ),
        strawberry.field(
            resolver=django_resolver(
                _refusing_bad_input()(resolve_groups_count)
            ),
            name=f"{resource_name}_groups_count",
        ),
        types,
    )


@contextmanager
def _refusing_bad_input() -> Iterator[None]:
    """Report a column or granularity that can't be used as bad input."""
    try:
        yield
    except (OrderFieldNotAllowed, GranularityNotApplicable) as error:
        raise bad_input(str(error)) from error


def _name_linked_ids(
    group_key_type: type, groupable: type, linked_ids: Mapping[str, str]
) -> None:
    """Call a linked record's id ``folder_id``, not by its column."""
    key: Any = get_object_definition(group_key_type, strict=True)
    if clash := sorted(
        {field.python_name for field in key.fields} & set(linked_ids.values())
    ):
        raise ValueError(f"{clash} would name two columns to group by")
    for field in key.fields:
        if name := linked_ids.get(field.python_name):
            field.graphql_name = name
    for option in cast("Any", groupable).__strawberry_definition__.values:
        if name := linked_ids.get(option.value):
            option.name = name.upper()


def _use_own_enums(builder: Any, group_key_type: type) -> dict[str, type]:
    """Type a choices column in the key with the enum its record shows.

    The aggregates library makes an enum of its own for each group key. It
    keeps that one when the column may be blank and its enum has no such value.
    """
    found: dict[str, type] = {}
    definition = get_object_definition(group_key_type, strict=True)
    fields = {field.python_name: field for field in definition.fields}
    for path in builder.group_by_fields or ():
        if path in (builder.json_paths or {}):
            continue
        column, _ = path_column(builder.model, path)
        own = choices_enum_of(column)
        if own is None or (
            column.blank and "" not in {member.value for member in own}
        ):
            continue
        field = fields[path]
        field.type_annotation = StrawberryAnnotation(own | None)
        found[path] = own
    return found


def _with_own_enums(key: Any, own_enums: Mapping[str, type]) -> Any:
    for name, own in own_enums.items():
        if (member := getattr(key, name)) is not None:
            setattr(key, name, own(member.value))
    return key


def _requested_group_ops(
    info: strawberry.Info,
    json_paths: Mapping[str, str] | None = None,
) -> list[tuple[Any, str | None]]:
    """The totals the client asked for under ``aggregate``."""
    blocks = [
        agg_field
        for top in info.selected_fields
        for field in _selected_fields(top.selections)
        if field.name == "aggregate"
        for agg_field in _selected_fields(field.selections)
    ]
    return _ops_from_aggregate_blocks(blocks, json_paths)
