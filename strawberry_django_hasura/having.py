"""The ``<res>_having`` filter over the totals of a group.

It has the shape of the ``aggregate`` it filters: ``having: {count: {_gt: 5},
sum: {word_count: {_gt: 100}}}``. The aggregates library owns which measures
exist and applies them; this only translates to its flat input.
"""

from __future__ import annotations

import dataclasses
import types
from typing import Any, get_args

from strawberry import UNSET
from strawberry.types import get_object_definition

from .errors import bad_input
from .filtering import validate_comparison_operand
from .inputs import (
    COMPARISON_FOR_TYPE,
    comparison_for_python_type,
    input_type,
)

#: Comparison attribute -> the suffix the aggregates library gives it.
_SUFFIXES = {
    "eq": "eq",
    "neq": "neq",
    "gt": "gt",
    "gte": "gte",
    "lt": "lt",
    "lte": "lte",
    "in_": "in",
    "nin": "not_in",
}


def build_having(
    prefix: str,
    aggregate_type: type,
    flat_input: type,
    module: types.ModuleType,
) -> type:
    """Build ``<prefix>_having`` for the measures ``flat_input`` offers."""
    operands = {
        field.name.removesuffix("_eq"): get_args(field.type)[0]
        for field in dataclasses.fields(flat_input)
        if field.name.endswith("_eq")
        and get_args(field.type)[0] in COMPARISON_FOR_TYPE
    }

    def build(name: str, measures: dict[str, Any]) -> type:
        return input_type(
            name,
            {attr: measure | None for attr, measure in measures.items()},
            module=module,
            defaults=dict.fromkeys(measures, UNSET),
        )

    measures: dict[str, Any] = {"count": comparison_for_python_type(int)}
    definition = get_object_definition(aggregate_type, strict=True)
    for operator in definition.fields:
        inner = getattr(operator.type, "of_type", operator.type)
        columns = get_object_definition(inner)
        if columns is None:
            continue
        found = {
            column.python_name: comparison_for_python_type(operands[measure])
            for column in columns.fields
            if (measure := f"{operator.python_name}_{column.python_name}")
            in operands
        }
        if found:
            measures[operator.python_name] = build(
                f"{prefix}_{operator.python_name}_having", found
            )
    return build(f"{prefix}_having", measures)


def flatten_having(having: Any, flat_input: type) -> Any:
    """Return the aggregates library's own input with the same conditions."""
    if having is None or having is UNSET:
        return None
    return flat_input(**dict(_conditions(having)))


def _conditions(node: Any, measure: str = "") -> Any:
    for field in dataclasses.fields(node):
        value = getattr(node, field.name)
        if value is UNSET:
            continue
        if field.name in _SUFFIXES:
            validate_comparison_operand(field.name, value)
            yield f"{measure}_{_SUFFIXES[field.name]}", value
        elif hasattr(node, "eq"):
            raise bad_input(f"having does not support _{field.name}")
        elif value is not None:
            yield from _conditions(
                value, f"{measure}_{field.name}" if measure else field.name
            )
