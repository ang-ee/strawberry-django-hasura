"""Build the Hasura API of a model with one call: ``hasura_resource(...)``.

Filtering, ordering, paging, saving and aggregates have their own modules.
This one puts them together and names the result. ``CONTRACT.md`` shows the
schema it makes.
"""

from __future__ import annotations

import types
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from dataclasses import fields as dataclass_fields
from typing import Any, Protocol, cast

import strawberry
from django.core.exceptions import FieldDoesNotExist, FieldError
from django.db import transaction
from django.db.models import Field, Model, Q, QuerySet
from strawberry import UNSET
from strawberry.types import get_object_definition
from strawberry.types.field import StrawberryField
from strawberry_django.fields.types import (
    field_type_map,
    input_field_type_map,
)
from strawberry_django.queryset import run_type_get_queryset
from strawberry_django.resolvers import django_resolver
from strawberry_django_aggregates import AggregateBuilder, group_by_alias

from .aggregation import make_aggregate_resolver
from .comparisons import IDComparison
from .connection import (
    _optimize_queryset,
    capped_limit,
    make_aggregate_container,
    paginate,
)
from .deletion import DeletePreview, delete_preview
from .filtering import filter_queryset, where_to_q
from .grouping import GroupByExpressionProvider, GroupField, make_groups_field
from .inputs import (
    ID_WIRE_NAME,
    build_bool_exp,
    build_order_by,
    choices_enum_of,
    comparison_for_python_type,
    host_module,
    input_type,
    name_like_hasura,
)
from .mutations import ModelWriteBackend, back_columns, input_to_dict
from .ordering import (
    SortAlias,
    apply_ordering,
    prepare_sort_aliases,
    validate_sortable,
)
from .paths import ends_at_link, path_column


class FilterablePathError(ValueError):
    """A ``filterable`` path that doesn't exist or goes through many rows."""


class WriteBackend(Protocol):
    """Saves for ``hasura_resource`` in place of strawberry-django.

    ``data`` holds plain values, never Strawberry inputs. The backend checks
    who may write. ``delete`` returns the deleted row, or ``None``.
    """

    def create(self, info: strawberry.Info, data: dict[str, Any]) -> Any: ...

    def update(
        self, info: strawberry.Info, pk: str, data: dict[str, Any]
    ) -> Any: ...

    def delete(self, info: strawberry.Info, pk: str) -> Any | None: ...


@dataclass(frozen=True)
class NestedInsert:
    """A link given in ``lines``, and the model of its rows."""

    relation: str
    model: type[Model]


@dataclass(frozen=True)
class HasuraResource:
    """The API of one model.

    A schema inherits from ``query`` and ``mutation``. ``row_by_id(info, id)``
    returns the queryset of one row, within what ``get_queryset`` returns.
    """

    query: type
    mutation: type
    types: list[type]
    name: str | None = None
    node_type: type | None = None
    insert_input_type: type | None = None
    set_input_type: type | None = None
    nested_inserts: tuple[NestedInsert, ...] = ()
    nested_input_types: Mapping[str, type] = dataclass_field(
        default_factory=dict
    )
    row_by_id: Callable[[strawberry.Info, str], QuerySet[Any]] | None = None
    options: Mapping[str, Any] | None = None

    def change(
        self,
        info: strawberry.Info,
        id: str,
        method: Callable[[Any], Any],
        **values: Any,
    ) -> Any | None:
        """Call ``method`` on one row, save it and return it for the client.

        For a mutation that calls a model method, such as
        ``posts.change(info, id, Post.publish)``. ``values`` are set on the
        row first. The saved row is read again for the client's selection,
        and is ``None`` when ``get_queryset`` no longer returns it.
        """
        if self.row_by_id is None:
            raise TypeError(f"{self.name} was not made by hasura_resource")
        with transaction.atomic():
            row = self.row_by_id(info, id).get()
            for name, value in values.items():
                setattr(row, name, value)
            method(row)
            row.save()
        return _optimize_queryset(self.row_by_id(info, id), info).first()

    def extend(
        self,
        *,
        filterable: Sequence[str] = (),
        sortable: Sequence[str] = (),
        aggregatable: Sequence[str] = (),
        groupable: Sequence[str] = (),
        writable: Sequence[str] = (),
        insertable: Sequence[str] = (),
        updatable: Sequence[str] = (),
        lines: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        """Add columns to the lists this resource was made with.

        For an app that adds fields to another app's model. Call it before the
        schema is built: the resource is built again with the longer lists, and
        the root fields that schemas already inherit from ``query`` and
        ``mutation`` are pointed at the new version.
        """
        if self.options is None:
            raise TypeError(f"{self.name} was not made by hasura_resource")
        if groupable and not self.options["groupable"]:
            raise TypeError(
                f"{self.name} has no groups root to extend; "
                "give hasura_resource a groupable column first"
            )
        added = {
            "filterable": filterable,
            "sortable": sortable,
            "aggregatable": aggregatable,
            "groupable": groupable,
            "writable": writable,
            "insertable": [*writable, *insertable],
            "updatable": [*writable, *updatable],
        }
        options = dict(self.options)
        for name, columns in added.items():
            # None means every editable column, so it needs nothing added
            if options[name] is not None:
                options[name] = list(dict.fromkeys([*options[name], *columns]))
        if lines:
            known = options["lines"] or {}
            options["lines"] = known | {
                name: list(dict.fromkeys([*known.get(name, ()), *columns]))
                for name, columns in lines.items()
            }
        rebuilt = hasura_resource(**options)
        for holder in ("query", "mutation"):
            new = {
                field.python_name: field
                for field in _root_fields(getattr(rebuilt, holder))
            }
            for field in _root_fields(getattr(self, holder)):
                vars(field).update(vars(new[field.python_name]))
        for member in dataclass_fields(self):
            if member.name not in {"query", "mutation"}:
                object.__setattr__(
                    self, member.name, getattr(rebuilt, member.name)
                )


def _root_fields(holder: type) -> list[StrawberryField]:
    return get_object_definition(holder, strict=True).fields


def _column_python_type(field: Any, *, for_input: bool = False) -> Any:
    """The Python type strawberry-django gives a column.

    A link has the type of the key it stores. A subclass has the type of its
    base, and a column strawberry-django doesn't know raises.
    """
    if getattr(field, "many_to_one", False) or getattr(
        field, "one_to_one", False
    ):
        return _column_python_type(field.target_field, for_input=for_input)
    if (choices_enum := choices_enum_of(field)) is not None:
        return choices_enum
    type_map = (
        field_type_map | input_field_type_map if for_input else field_type_map
    )
    for klass in type(field).__mro__:
        if klass in type_map:
            return type_map[klass]
    raise TypeError(
        f"field {field.name!r} ({type(field).__name__}) has no "
        "strawberry-django type mapping; it cannot be exposed as a Hasura "
        "comparison / writable column"
    )


def _is_linked_id(path: str, id_column: str) -> bool:
    """Whether a ``__`` path ends at the public id of the linked record."""
    _, _, name = path.rpartition("__")
    return name != path and name == ("id" if id_column == "pk" else id_column)


def _filter_wire_path(model: type[Model], path: str, id_column: str) -> str:
    """The path a client filters by: a linked record's id is its ``id``."""
    if path == ID_WIRE_NAME:
        return path
    _filter_column(model, path)
    if _is_linked_id(path, id_column):
        return f"{path.rpartition('__')[0]}__{ID_WIRE_NAME}"
    if path == "pk" or path.endswith(("__id", "__pk")):
        link = path[:-2]
        name = id_column if link and id_column != "pk" else ID_WIRE_NAME
        raise FilterablePathError(
            f"filterable path {path!r} on {model.__name__} is the database "
            f"key; its public id is {link + name!r}"
        )
    if id_column != "pk" and ends_at_link(model, path):
        raise FilterablePathError(
            f"filterable path {path!r} on {model.__name__} compares the "
            f"database key; its public id is '{path}__{id_column}'"
        )
    return path


def _filter_column(model: type[Model], path: str) -> Any:
    """The column a filter compares.

    A plain link to many rows is allowed: ``tags`` asks if one of them is
    linked. A longer path can go through one, but must end at a column.
    """
    try:
        column, to_many = path_column(model, path)
    except FieldError as error:
        raise FilterablePathError(
            f"{model.__name__} can't be filtered by {path!r}: {error}"
        ) from error
    if to_many and "__" in path and ends_at_link(model, path):
        raise FilterablePathError(
            f"{model.__name__} can't be filtered by {path!r}: "
            "it ends at a to-many link; add the column to compare"
        )
    return column


def _writable_fields(
    model: type[Model],
    id_column: str,
    writable: Sequence[str] | None = None,
) -> list[Any]:
    """The fields a client may set: ``writable``, or all it can.

    A name in ``writable`` that can't be set raises.
    """
    out: list[Any] = []
    fields = (
        [model._meta.get_field(name) for name in writable]
        if writable is not None
        else model._meta.get_fields()
    )
    for field in fields:
        reason = _not_writable_reason(field, id_column)
        if reason is not None:
            if writable is not None:
                raise TypeError(
                    f"field {field.name!r} cannot be exposed as a Hasura "
                    f"writable column: {reason}"
                )
            continue
        out.append(field)
    return out


def _not_writable_reason(field: Any, id_column: str) -> str | None:
    if not isinstance(field, Field):
        return "it is a reverse relation accessor, not a column"
    if getattr(field, "primary_key", False):
        return "it is the primary key"
    if field.name == id_column:
        return "it is the public id column"
    if not getattr(field, "editable", False):
        return "it is not editable"
    if getattr(field, "many_to_many", False):
        return None
    if not getattr(field, "concrete", False):
        return "it is not a concrete column"
    if getattr(field, "auto_now", False) or getattr(
        field, "auto_now_add", False
    ):
        return "it is an automatic timestamp"
    return None


def _writable_python_type(field: Any) -> Any:
    """The type a client sends for one field."""
    if field.many_to_many:
        item_type = _column_python_type(field.target_field, for_input=True)
        return types.GenericAlias(list, (item_type,))
    return _column_python_type(field, for_input=True)


def _optional_on_insert(column: Any) -> bool:
    """Whether a new row can be saved without this field."""
    return (
        column.has_default()
        or column.has_db_default()
        or getattr(column, "null", False)
        or getattr(column, "blank", False)
    )


def _insert_input_type(
    name: str,
    fields: list[Any],
    module: types.ModuleType,
    *,
    with_id: bool = False,
    extra: Mapping[str, type] | None = None,
) -> type:
    """Build ``<name>`` from the fields a client may set.

    ``with_id`` is for lines: a line has an optional ``id``, and all its
    fields are optional. ``extra`` adds the lines to the input of their row.
    """
    annotations: dict[str, Any] = {}
    defaults: dict[str, Any] = {}
    if with_id:
        annotations["id"] = str | None
        defaults["id"] = UNSET
    for column in fields:
        if with_id and column.name == "id":
            raise TypeError(
                f"a field named 'id' collides with the id of a line in {name}"
            )
        python_type = _writable_python_type(column)
        optional = with_id or _optional_on_insert(column)
        annotations[column.name] = (
            python_type | None if optional else python_type
        )
        if optional:
            defaults[column.name] = UNSET
    for attr, attr_type in (extra or {}).items():
        annotations[attr] = attr_type | None
        defaults[attr] = UNSET
    return input_type(name, annotations, module=module, defaults=defaults)


def _child_relation(model: type[Model], relation: str) -> Any:
    """The link to many rows that ``relation`` names, or raise.

    Takes the ``related_name``, or ``line`` and ``line_set`` without one.
    """
    reverse: Any
    try:
        reverse = model._meta.get_field(relation)
    except FieldDoesNotExist:
        reverse = next(
            (
                rel
                for rel in model._meta.related_objects
                if rel.get_accessor_name() == relation
            ),
            None,
        )
        if reverse is None:
            raise FieldDoesNotExist(
                f"{model.__name__} has no relation {relation!r} "
                "(no field, related name, or reverse accessor matches)"
            ) from None
    if not getattr(reverse, "one_to_many", False):
        raise TypeError(
            f"lines {relation!r} on {model.__name__} is "
            f"{type(reverse).__name__}, not a reverse to-many foreign key"
        )
    return reverse


def hasura_resource(  # noqa: PLR0913 — declarative builder: one knob per facet
    node: type,
    *,
    model: type[Model],
    name: str | None = None,
    filterable: list[str],
    sortable: list[str],
    aggregatable: list[str],
    sortable_aliases: Mapping[str, str | SortAlias] | None = None,
    groupable: list[str] | None = None,
    json_paths: Mapping[str, str] | None = None,
    get_group_by_expressions: GroupByExpressionProvider | None = None,
    group_fields: Mapping[str, GroupField] | None = None,
    max_groups: int | None = None,
    max_rows: int | None = None,
    writable: list[str] | None = None,
    insertable: list[str] | None = None,
    updatable: list[str] | None = None,
    lines: Mapping[str, Sequence[str]] | None = None,
    insert: bool = True,
    update: bool = True,
    delete: bool = True,
    get_queryset: Callable[[strawberry.Info], QuerySet[Any]] | None = None,
    prepare_filter_queryset: Callable[[QuerySet[Any], Q], QuerySet[Any]]
    | None = None,
    get_aggregate_queryset: (
        Callable[[strawberry.Info], QuerySet[Any]] | None
    ) = None,
    write_backend: WriteBackend | None = None,
    id_column: str = "pk",
) -> HasuraResource:
    """Build the Hasura API of ``model``. ``node`` is the type of its rows.

    **What clients can use.** ``filterable``, ``sortable``, ``aggregatable``
    and ``groupable`` list the columns. ``filterable`` and ``groupable`` also
    take ``__`` paths through links: ``folder__title`` is the filter
    ``folder: {title: ...}``. ``groupable`` adds ``<name>_groups`` and
    ``<name>_groups_count``. ``max_rows`` and ``max_groups`` limit one page.

    **Writing.** ``writable`` lists the fields, by default all editable ones;
    ``insertable`` and ``updatable`` differ from it for one operation.
    ``insert``, ``update`` and ``delete`` switch an operation off.
    ``lines={"lines": ["title", "price"]}`` saves the rows that point to this
    one together with it. They do so by a foreign key or a generic one, with a
    ``GenericRelation`` on ``model``. strawberry-django validates and saves,
    unless ``write_backend`` does.

    **Rows.** ``get_queryset(info)`` returns the rows this client may use, by
    default through the ``get_queryset`` of ``node``. An update, a delete and
    a link reach only those rows. ``get_aggregate_queryset`` replaces it for
    totals and groups.

    **Ids.** ``id`` is the field ``id_column``, by default the primary key.
    The field converts its own values, as ``SqidsField`` of django-sqids does.

    **Calculated columns.** ``sortable_aliases`` sorts by an annotation: its
    name, or a :class:`SortAlias` that adds it when a client asks for it.
    ``prepare_filter_queryset(queryset, q)`` can add annotations a filter
    needs. ``get_group_by_expressions(info, queryset, spec)`` can replace the
    expression of a group key. ``json_paths`` gives the types of paths inside
    JSON fields. ``group_fields`` adds fields to each group, see
    :class:`~strawberry_django_hasura.GroupField`.

    The schema needs ``config=hasura_config()``.
    """
    options = dict(locals())
    res = name or model.__name__.lower()

    if get_queryset is None:

        def get_queryset(info: strawberry.Info) -> QuerySet[Any]:
            rows: QuerySet[Any] = run_type_get_queryset(
                model._default_manager.all(), node, info
            )
            return rows

    def row_by_id(info: strawberry.Info, id: str) -> QuerySet[Any]:
        return get_queryset(info).filter(**{id_column: id})

    if write_backend is None:
        write_backend = ModelWriteBackend(
            node,
            model,
            id_column,
            get_queryset,
            row_by_id,
            {name: _child_relation(model, name) for name in lines or {}},
        )
    capped_limit(None, max_rows)
    capped_limit(None, max_groups)
    active_json_paths = dict(json_paths or {})
    aliases: dict[str, str] = {}
    for path in {*aggregatable, *(groupable or []), *active_json_paths}:
        alias = group_by_alias(path, None)
        if alias in aliases and aliases[alias] != path:
            raise ValueError(
                f"Aggregate paths {aliases[alias]!r} and {path!r} "
                f"share alias {alias!r}"
            )
        aliases[alias] = path
    module = host_module(res)
    bool_exp = build_bool_exp(
        res,
        {
            _filter_wire_path(model, col, id_column): (
                IDComparison
                if col == ID_WIRE_NAME or _is_linked_id(col, id_column)
                else comparison_for_python_type(
                    _column_python_type(_filter_column(model, col))
                )
            )
            for col in filterable
        },
        module,
    )
    active_sortable_aliases = validate_sortable(
        model,
        sortable,
        id_column=id_column,
        sortable_aliases=sortable_aliases,
    )
    order_by_input = build_order_by(res, sortable, module)

    insert_fields = _writable_fields(
        model,
        id_column,
        insertable if insertable is not None else writable,
    )
    set_fields = _writable_fields(
        model,
        id_column,
        updatable if updatable is not None else writable,
    )
    nested_inserts: list[NestedInsert] = []
    nested_input_types: dict[str, type] = {}
    nested_arr_input_types: dict[str, type] = {}
    for relation, columns in (lines or {}).items():
        reverse = _child_relation(model, relation)
        if back := set(back_columns(reverse)) & set(columns):
            raise TypeError(
                f"column {back.pop()!r} links back to the parent; "
                "it is set for each line"
            )
        nested_inserts.append(NestedInsert(relation, reverse.related_model))
        line_input = _insert_input_type(
            f"{res}_{relation}_insert_input",
            _writable_fields(reverse.related_model, id_column, columns),
            module,
            with_id=True,
        )
        nested_input_types[relation] = line_input
        nested_arr_input_types[relation] = input_type(
            f"{res}_{relation}_arr_rel_insert_input",
            {"data": types.GenericAlias(list, (line_input,))},
            module=module,
        )

    insert_input: type | None = None
    if insert:
        insert_input = _insert_input_type(
            f"{res}_insert_input",
            insert_fields,
            module,
            extra=nested_arr_input_types,
        )

    set_input: type | None = None
    if update:
        set_input = input_type(
            f"{res}_set_input",
            {
                field.name: _writable_python_type(field) | None
                for field in set_fields
            }
            | {
                name: nested_arr_input_types[name] | None
                for name in lines or {}
            },
            module=module,
            defaults={
                name: UNSET
                for name in [*(f.name for f in set_fields), *(lines or {})]
            },
        )

    pk_columns_input: type | None = None
    if update:
        pk_columns_input = input_type(
            f"{res}_pk_columns_input",
            {"id": str},
            module=module,
        )

    aggregate_get_queryset = get_aggregate_queryset or get_queryset

    def _filtered(
        info: strawberry.Info,
        where: Any,
        source: Callable[[strawberry.Info], QuerySet[Any]],
    ) -> QuerySet[Any]:
        return filter_queryset(
            source(info),
            where_to_q(where, id_column=id_column, model=model),
            prepare_queryset=prepare_filter_queryset,
        )

    def filtered(info: strawberry.Info, where: Any) -> QuerySet[Any]:
        return _filtered(info, where, get_queryset)

    def filtered_aggregate(info: strawberry.Info, where: Any) -> QuerySet[Any]:
        return _filtered(info, where, aggregate_get_queryset)

    agg_builder = AggregateBuilder(
        model=model,
        name_prefix=res,
        aggregate_fields=aggregatable,
        group_by_fields=groupable or None,
        json_paths=active_json_paths,
    )
    agg_built = agg_builder.build()
    aggregate_type = cast("type", agg_built.aggregate_type)
    name_like_hasura(res, aggregate_type)
    aggregate_resolver = make_aggregate_resolver(
        aggregate_type, json_paths=active_json_paths
    )
    container = make_aggregate_container(
        f"{res}_aggregate",
        node,
        aggregate_type,
        filtered_queryset=filtered_aggregate,
        filtered_nodes_queryset=filtered,
        aggregate_resolver=aggregate_resolver,
        max_rows=max_rows,
    )
    groups_field: Any = None
    groups_count_field: Any = None
    groups_types: list[type] = []
    if groupable:
        groups_field, groups_count_field, groups_types = make_groups_field(
            builder=agg_builder,
            built=agg_built,
            resource_name=res,
            filter_type=bool_exp,
            get_queryset=aggregate_get_queryset,
            prepare_filter_queryset=prepare_filter_queryset,
            id_column=id_column,
            max_groups=max_groups,
            get_group_by_expressions=get_group_by_expressions,
            group_fields=group_fields,
            order_by_type=order_by_input,
            linked_ids={
                path: f"{path.rpartition('__')[0]}_id"
                for path in groupable
                if _is_linked_id(path, id_column)
            },
        )

    def resolve_list(
        self: Any,
        info: strawberry.Info,
        where: Any = None,
        order_by: Any = None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> Any:
        qs = prepare_sort_aliases(
            filtered(info, where),
            order_by,
            info=info,
            id_column=id_column,
            sortable_aliases=active_sortable_aliases,
        )
        qs = apply_ordering(
            qs,
            order_by,
            id_column=id_column,
            sortable_aliases=active_sortable_aliases,
        )
        return _optimize_queryset(
            paginate(qs, limit, offset, maximum=max_rows), info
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
        return _optimize_queryset(row_by_id(info, id), info).first()

    resolve_by_pk.__annotations__ = {
        "self": Any,
        "info": strawberry.Info,
        "id": str,
        "return": node | None,
    }

    query_fields = {
        res: strawberry.field(
            resolver=django_resolver(resolve_list), name=res
        ),
        f"{res}_aggregate": strawberry.field(
            resolver=resolve_aggregate, name=f"{res}_aggregate"
        ),
        f"{res}_by_pk": strawberry.field(
            resolver=django_resolver(resolve_by_pk), name=f"{res}_by_pk"
        ),
    }
    if groupable:
        query_fields[f"{res}_groups"] = groups_field
        query_fields[f"{res}_groups_count"] = groups_count_field
    if delete:

        def resolve_delete_preview(
            self: Any, info: strawberry.Info, where: Any
        ) -> DeletePreview:
            return delete_preview(filtered(info, where))

        resolve_delete_preview.__annotations__ = {
            "self": Any,
            "info": strawberry.Info,
            "where": bool_exp,
            "return": DeletePreview,
        }
        query_fields[f"{res}_delete_preview"] = strawberry.field(
            resolver=django_resolver(resolve_delete_preview),
            name=f"{res}_delete_preview",
            description="What deleting these records would do. "
            "Nothing is deleted.",
        )
    query = strawberry.type(type(f"{res}__query", (), query_fields))

    mutation_fields: dict[str, Any] = {}
    if insert:

        def resolve_insert(
            self: Any,
            info: strawberry.Info,
            object: Any,
        ) -> Any:
            data = input_to_dict(object)
            # In Hasura, ``lines: null`` means no lines were sent.
            for relation in nested_arr_input_types:
                if data.get(relation) is None:
                    data.pop(relation, None)
            return write_backend.create(info, data)

        resolve_insert.__annotations__ = {
            "self": Any,
            "info": strawberry.Info,
            "object": insert_input,
            "return": node | None,
        }
        mutation_fields[f"insert_{res}_one"] = strawberry.mutation(
            resolver=django_resolver(resolve_insert), name=f"insert_{res}_one"
        )
    if update:

        def resolve_update(
            self: Any,
            info: strawberry.Info,
            pk_columns: Any,
            _set: Any,
        ) -> Any:
            return write_backend.update(
                info, pk_columns.id, input_to_dict(_set)
            )

        resolve_update.__annotations__ = {
            "self": Any,
            "info": strawberry.Info,
            "pk_columns": pk_columns_input,
            "_set": set_input,
            "return": node | None,
        }
        mutation_fields[f"update_{res}_by_pk"] = strawberry.mutation(
            resolver=django_resolver(resolve_update),
            name=f"update_{res}_by_pk",
        )
    if delete:

        def resolve_delete(
            self: Any, info: strawberry.Info, id: str
        ) -> Any | None:
            return write_backend.delete(info, id)

        resolve_delete.__annotations__ = {
            "self": Any,
            "info": strawberry.Info,
            "id": str,
            "return": node | None,
        }
        mutation_fields[f"delete_{res}_by_pk"] = strawberry.mutation(
            resolver=django_resolver(resolve_delete),
            name=f"delete_{res}_by_pk",
        )

    mutation = strawberry.type(type(f"{res}__mutation", (), mutation_fields))

    return HasuraResource(
        query=query,
        mutation=mutation,
        types=[
            item
            for item in (
                container,
                aggregate_type,
                bool_exp,
                order_by_input,
                insert_input,
                set_input,
                pk_columns_input,
                *groups_types,
                *nested_input_types.values(),
                *nested_arr_input_types.values(),
            )
            if item is not None
        ],
        name=res,
        node_type=node,
        insert_input_type=insert_input,
        set_input_type=set_input,
        nested_inserts=tuple(nested_inserts),
        nested_input_types=nested_input_types,
        row_by_id=row_by_id,
        options=options,
    )
