"""Apply ``order_by: [<res>_order_by!]`` to a queryset.

Nulls are placed as in Hasura on every database, and the primary key comes
last, so that pages never overlap.
"""

from __future__ import annotations

import dataclasses
import enum
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast

import strawberry
from django.core.exceptions import FieldError
from django.db.models import F, Model, QuerySet
from django.db.models.expressions import Combinable
from django.db.models.expressions import OrderBy as DjangoOrderBy
from strawberry import UNSET

from .paths import path_column

SortAliasExpression = Callable[[strawberry.Info, QuerySet[Any]], Combinable]
"""Returns the Django expression to sort by.

It gets the rows the client may see, already filtered.
"""


@strawberry.enum(name="order_by")
class OrderBy(enum.Enum):
    """Direction, and where nulls go."""

    asc = "asc"
    asc_nulls_first = "asc_nulls_first"
    asc_nulls_last = "asc_nulls_last"
    desc = "desc"
    desc_nulls_first = "desc_nulls_first"
    desc_nulls_last = "desc_nulls_last"


@dataclass(frozen=True)
class SortAlias:
    """Sorts by the annotation ``path``.

    Without ``expression`` the queryset must have the annotation already.
    With it, the annotation is added only when a client sorts by it.
    """

    path: str
    expression: SortAliasExpression | None = None

    def prepare(
        self, info: strawberry.Info, queryset: QuerySet[Any]
    ) -> QuerySet[Any]:
        """Add the annotation without selecting it."""

        if self.expression is None:
            return queryset
        if self.path in queryset.query.annotations:
            raise ValueError(
                f"Sortable alias annotation {self.path!r} is already "
                "installed by the source; declare it as a plain alias"
            )
        value = self.expression(info, queryset)
        if not isinstance(value, Combinable):
            raise ValueError(
                f"Sortable alias expression for {self.path!r} must return "
                f"a Django expression, not {type(value).__name__}"
            )
        prepared: QuerySet[Any] = queryset.alias(**{self.path: value})
        return prepared


def _sort_aliases(
    aliases: Mapping[str, str | SortAlias] | None,
) -> dict[str, SortAlias]:
    """Turn plain annotation names into :class:`SortAlias`."""

    normalized: dict[str, SortAlias] = {}
    for name, alias in (aliases or {}).items():
        if isinstance(alias, str):
            alias = SortAlias(alias)
        elif not isinstance(alias, SortAlias):
            raise ValueError(
                f"Sortable alias {name!r} must map to an annotation name "
                "or a SortAlias"
            )
        normalized[name] = alias
    return normalized


def validate_sortable(
    model: type[Model],
    fields: list[str],
    *,
    id_column: str = "pk",
    sortable_aliases: Mapping[str, str | SortAlias] | None = None,
) -> dict[str, SortAlias]:
    """Refuse columns that don't exist or go through many rows.

    Returns the aliases as :class:`SortAlias`.
    """
    aliases = _sort_aliases(sortable_aliases)
    lazy_paths: dict[str, str] = {}
    native_names = {
        name
        for field in model._meta.get_fields()
        for name in (field.name, getattr(field, "attname", field.name))
    } | {"id", "pk", id_column}
    for wire_name, alias in aliases.items():
        if (
            not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", wire_name)
            or "__" in wire_name
            or wire_name in native_names
            or wire_name not in fields
        ):
            raise ValueError(
                f"Sortable alias {wire_name!r} must be a declared, "
                "non-colliding wire field"
            )
        if (
            not isinstance(alias.path, str)
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", alias.path)
            or "__" in alias.path
            or alias.path in native_names
        ):
            raise ValueError(
                f"Sortable alias {wire_name!r} must target an annotation "
                "identifier, not a model field or path"
            )
        if alias.expression is not None and not callable(alias.expression):
            raise ValueError(
                f"Sortable alias {wire_name!r} expression must be a "
                "callable provider"
            )
        if alias.expression is not None:
            lazy_paths[alias.path] = wire_name
    for wire_name, alias in aliases.items():
        owner = lazy_paths.get(alias.path)
        if owner is not None and owner != wire_name:
            raise ValueError(
                f"Sortable alias {wire_name!r} shares lazily prepared "
                f"annotation {alias.path!r} with {owner!r}"
            )
    for wire_name in fields:
        if wire_name in aliases:
            continue
        path = id_column if wire_name == "id" else wire_name
        try:
            _, to_many = path_column(model, path)
        except FieldError as error:
            raise ValueError(
                f"Invalid sortable field {wire_name!r}"
            ) from error
        if to_many:
            raise ValueError(
                f"Sortable field {wire_name!r} must not cross a to-many "
                "relation"
            )
    return aliases


def _selected_columns(clauses: list[DjangoOrderBy]) -> set[str]:
    return {cast(Any, clause.expression).name for clause in clauses}


def prepare_sort_aliases(
    queryset: QuerySet[Any],
    order_by: list[Any] | None,
    *,
    info: strawberry.Info,
    id_column: str = "id",
    sortable_aliases: Mapping[str, str | SortAlias] | None = None,
) -> QuerySet[Any]:
    """Add the annotations that ``order_by`` needs.

    Call it before :func:`apply_ordering`.
    """
    aliases = _sort_aliases(sortable_aliases)
    clauses = _order_clauses(order_by, id_column=id_column, aliases=aliases)
    if not clauses:
        return queryset
    selected = _selected_columns(clauses)
    for alias in aliases.values():
        if alias.expression is not None and alias.path in selected:
            queryset = alias.prepare(info, queryset)
    return queryset


def order_clauses(
    order_by: list[Any] | None,
    *,
    id_column: str = "id",
    sortable_aliases: Mapping[str, str | SortAlias] | None = None,
) -> list[DjangoOrderBy]:
    """Turn an ``order_by`` list into Django ``OrderBy`` expressions."""
    aliases = _sort_aliases(sortable_aliases)
    return _order_clauses(order_by, id_column=id_column, aliases=aliases)


def _order_clauses(
    order_by: list[Any] | None,
    *,
    id_column: str,
    aliases: Mapping[str, SortAlias],
) -> list[DjangoOrderBy]:
    clauses: list[DjangoOrderBy] = []
    for entry in order_by or []:
        for f in dataclasses.fields(entry):
            direction = getattr(entry, f.name, UNSET)
            if direction is UNSET or direction is None:
                continue
            column = aliases[f.name].path if f.name in aliases else f.name
            if f.name == "id":
                column = id_column
            ascending = direction in (
                OrderBy.asc,
                OrderBy.asc_nulls_first,
                OrderBy.asc_nulls_last,
            )
            nulls_first = direction in (
                OrderBy.asc_nulls_first,
                OrderBy.desc,
                OrderBy.desc_nulls_first,
            )
            expression = F(column)
            if ascending:
                clause = (
                    expression.asc(nulls_first=True)
                    if nulls_first
                    else expression.asc(nulls_last=True)
                )
            else:
                clause = (
                    expression.desc(nulls_first=True)
                    if nulls_first
                    else expression.desc(nulls_last=True)
                )
            clauses.append(clause)
    return clauses


def apply_ordering(
    queryset: QuerySet[Any],
    order_by: list[Any] | None,
    *,
    id_column: str = "id",
    sortable_aliases: Mapping[str, str | SortAlias] | None = None,
) -> QuerySet[Any]:
    """Order by what the client asked for, then by primary key.

    Without ``order_by`` the queryset keeps its own order. An annotation must
    already be there, see :func:`prepare_sort_aliases`.
    """
    aliases = _sort_aliases(sortable_aliases)
    clauses = _order_clauses(order_by, id_column=id_column, aliases=aliases)
    if not clauses:
        return queryset
    selected = _selected_columns(clauses)
    for wire_name, alias in aliases.items():
        annotation = alias.path
        if (
            annotation in selected
            and annotation not in queryset.query.annotations
        ):
            raise ValueError(
                f"Sortable alias {wire_name!r} requires queryset annotation "
                f"{annotation!r}"
            )
    pk = queryset.model._meta.pk
    if pk is not None and not selected.intersection(
        {"pk", pk.name, pk.attname}
    ):
        clauses.append(F("pk").asc(nulls_last=True))
    return queryset.order_by(*clauses)
