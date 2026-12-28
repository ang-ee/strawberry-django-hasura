"""Resolve ``aggregate { count sum { ... } }``.

``strawberry-django-aggregates`` makes the type and runs the query, and its
type already has Hasura's shape. This module only reads which totals the
client asked for.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

import strawberry
from django.db.models import QuerySet
from strawberry.types.nodes import SelectedField, Selection
from strawberry_django_aggregates import (
    AggregateOp,
    compute_aggregation,
    group_by_alias,
    shape_aggregate_row,
)

_OP_FROM_WIRE: dict[str, AggregateOp] = {op.value: op for op in AggregateOp}


def _selected_fields(selections: list[Selection]) -> list[SelectedField]:
    """The selected fields, also those inside fragments."""
    out: list[SelectedField] = []
    for selection in selections:
        if isinstance(selection, SelectedField):
            out.append(selection)
        else:
            out.extend(_selected_fields(selection.selections))
    return out


def _ops_from_aggregate_blocks(
    blocks: list[SelectedField],
    json_paths: Mapping[str, str] | None = None,
) -> list[tuple[AggregateOp, str | None]]:
    """Turn the fields selected under ``aggregate`` into ``(op, column)``.

    ``count`` is always there, and nothing comes twice.
    """
    aliases = {group_by_alias(path, None): path for path in json_paths or {}}
    requested: list[tuple[AggregateOp, str | None]] = []
    for block in blocks:
        op = _OP_FROM_WIRE.get(block.name)
        if op is None:
            continue
        if op is AggregateOp.COUNT:
            requested.append((op, None))
            continue
        for member in _selected_fields(block.selections):
            if member.name.startswith("__"):
                continue
            requested.append((op, aliases.get(member.name, member.name)))
    if (AggregateOp.COUNT, None) not in requested:
        requested.insert(0, (AggregateOp.COUNT, None))
    seen: set[tuple[AggregateOp, str | None]] = set()
    out: list[tuple[AggregateOp, str | None]] = []
    for entry in requested:
        if entry not in seen:
            seen.add(entry)
            out.append(entry)
    return out


def _requested_ops(
    info: strawberry.Info,
    json_paths: Mapping[str, str] | None = None,
) -> list[tuple[AggregateOp, str | None]]:
    """The totals this query asks for."""
    blocks = [
        block
        for top in info.selected_fields
        for block in _selected_fields(top.selections)
    ]
    return _ops_from_aggregate_blocks(blocks, json_paths)


def make_aggregate_resolver(
    aggregate_type: type,
    *,
    json_paths: Mapping[str, str] | None = None,
) -> Callable[[strawberry.Info, Callable[[Any], QuerySet[Any]]], Any]:
    """Build the resolver of ``aggregate``.

    It is called with the function that returns the filtered rows.
    """
    active_json_paths = dict(json_paths or {})

    def resolve(
        info: strawberry.Info, get_queryset: Callable[[Any], QuerySet[Any]]
    ) -> Any:
        requested = _requested_ops(info, active_json_paths)
        rows = compute_aggregation(
            get_queryset(info),
            aggregates=requested,
            json_paths=active_json_paths,
        )
        row = rows[0] if rows else {}
        return shape_aggregate_row(
            aggregate_type, row, requested, json_paths=active_json_paths
        )

    return resolve
