"""Paging, and the ``<res>_aggregate { aggregate nodes }`` type."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import strawberry
from django.db.models import QuerySet
from strawberry_django import optimizer
from strawberry_django.resolvers import django_resolver

from .errors import bad_input


def _optimize_queryset(
    queryset: QuerySet[Any], info: strawberry.Info
) -> QuerySet[Any]:
    """Load what the client selected with as few queries as possible."""
    extension = optimizer.optimizer.get()
    if extension is not None:
        return extension.optimize(queryset, info=info)
    return optimizer.optimize(queryset, info)


def validate_pagination(limit: int | None, offset: int | None) -> None:
    """Refuse a negative limit or offset."""
    for name, value in (("limit", limit), ("offset", offset)):
        if value is not None and value < 0:
            raise bad_input(f"{name} must be greater than or equal to zero")


def capped_limit(limit: int | None, maximum: int | None) -> int | None:
    """Return the smaller of what was asked for and what is allowed."""
    validate_pagination(limit, None)
    if maximum is not None and maximum < 0:
        raise ValueError("maximum must be greater than or equal to zero")
    if maximum is None:
        return limit
    return maximum if limit is None else min(limit, maximum)


def paginate(
    queryset: QuerySet[Any],
    limit: int | None,
    offset: int | None,
    *,
    maximum: int | None = None,
) -> QuerySet[Any]:
    """Return one page. Rows without an order are ordered by primary key."""
    validate_pagination(limit, offset)
    limit = capped_limit(limit, maximum)
    if not queryset.ordered:
        queryset = queryset.order_by("pk")
    start = offset or 0
    if limit is None:
        return queryset[start:] if start else queryset
    return queryset[start : start + limit]


def make_aggregate_container(
    name: str,
    node_type: type,
    aggregate_type: type,
    *,
    filtered_queryset: Callable[[Any, Any], QuerySet[Any]],
    filtered_nodes_queryset: Callable[[Any, Any], QuerySet[Any]] | None = None,
    aggregate_resolver: Callable[[Any, Callable[[Any], QuerySet[Any]]], Any],
    max_rows: int | None = None,
) -> type:
    """Build ``<res>_aggregate``.

    ``aggregate`` and ``nodes`` use the same filter. ``nodes`` can have rows
    of its own through ``filtered_nodes_queryset``.
    """

    def resolve_aggregate(self: Any, info: strawberry.Info) -> Any:
        return aggregate_resolver(
            info, lambda i: filtered_queryset(i, self.where)
        )

    resolve_aggregate.__annotations__ = {
        "self": Any,
        "info": strawberry.Info,
        "return": aggregate_type,
    }

    def resolve_nodes(self: Any, info: strawberry.Info) -> Any:
        source = filtered_nodes_queryset or filtered_queryset
        queryset = source(info, self.where)
        queryset = (
            paginate(queryset, max_rows, None)
            if max_rows is not None
            else queryset
        )
        return _optimize_queryset(queryset, info)

    resolve_nodes.__annotations__ = {
        "self": Any,
        "info": strawberry.Info,
        "return": list[node_type],  # type: ignore[valid-type]
    }

    namespace: dict[str, Any] = {
        "__annotations__": {
            "where": strawberry.Private[Any],  # type: ignore[misc]
        },
        "aggregate": strawberry.field(
            resolver=django_resolver(resolve_aggregate)
        ),
        "nodes": strawberry.field(
            resolver=django_resolver(resolve_nodes),
        ),
    }
    container = type(f"{name}__container", (), namespace)
    return strawberry.type(container, name=name)
