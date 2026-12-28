"""Build the input types of a resource: ``<res>_bool_exp``, ``<res>_order_by``.

Models and computed rows share them.
"""

from __future__ import annotations

import datetime
import decimal
import re
import sys
import types
import uuid
from enum import Enum, Flag
from itertools import count
from typing import Any, cast

import strawberry
from django.db.models import Choices
from strawberry import UNSET
from strawberry.scalars import JSON
from strawberry.types import get_object_definition
from strawberry.types.enum import StrawberryEnumDefinition
from strawberry_django_aggregates import BigInt

from .comparisons import (
    BigIntComparison,
    BooleanComparison,
    DateComparison,
    DateTimeComparison,
    DecimalComparison,
    EnumComparison,
    FloatComparison,
    IDComparison,
    IntComparison,
    JSONComparison,
    StringComparison,
    TimeComparison,
)
from .ordering import OrderBy

#: The name of the public id for clients. Its filter takes strings.
ID_WIRE_NAME = "id"

_MODULE_IDS = count()

#: The filter input for each Python type.
COMPARISON_FOR_TYPE: dict[Any, type] = {
    str: StringComparison,
    uuid.UUID: StringComparison,
    int: IntComparison,
    BigInt: BigIntComparison,
    float: FloatComparison,
    decimal.Decimal: DecimalComparison,
    bool: BooleanComparison,
    datetime.datetime: DateTimeComparison,
    datetime.date: DateComparison,
    datetime.time: TimeComparison,
    strawberry.ID: IDComparison,
    JSON: JSONComparison,
}


def comparison_for_python_type(python: Any) -> type:
    """Return the filter input for a Python type, or raise."""
    if isinstance(python, type) and issubclass(python, Enum):
        return cast("type", EnumComparison[python])
    comparison = COMPARISON_FOR_TYPE.get(python)
    if comparison is None:
        raise TypeError(
            f"python type {python!r} has no Hasura comparison input; "
            "it is not a filterable scalar"
        )
    return comparison


def choices_enum_of(field: Any) -> Any | None:
    """The enum of a django-choices-field column, as strawberry-django has it.

    A flag column is not one choice, so it stays an integer.
    """
    choices_enum = getattr(field, "choices_enum", None)
    if (
        not isinstance(choices_enum, type)
        or not issubclass(choices_enum, Choices)
        or issubclass(choices_enum, Flag)
    ):
        return None
    if not hasattr(choices_enum, "__strawberry_definition__"):
        strawberry.enum(choices_enum)
    return choices_enum


#: Names the aggregates library gives its types that Hasura spells differently.
_HASURA_NAMES = {
    "Aggregate": "aggregate_fields",
    "GroupBySpec": "group_by",
    "GroupOrder": "group_order_by",
}


def name_like_hasura(prefix: str, *generated: type) -> None:
    """Name the aggregates library's types as Hasura names its own.

    ``notes_notesSumFields`` becomes ``notes_notes_sum_fields``. Reaches the
    types and enums their fields and arguments use, and leaves any without
    ``prefix`` alone.
    """
    pending: list[Any] = list(generated)
    seen: set[int] = set()
    while pending:
        item = pending.pop()
        while hasattr(item, "of_type"):
            item = item.of_type
        definition: Any = (
            item
            if isinstance(item, StrawberryEnumDefinition)
            else get_object_definition(item)
        )
        if definition is None or id(definition) in seen:
            continue
        seen.add(id(definition))
        if isinstance(definition, StrawberryEnumDefinition):
            name = definition.wrapped_cls.__name__
        else:
            name = definition.origin.__name__
            for field in definition.fields:
                pending += [field.type, *(arg.type for arg in field.arguments)]
        kind = name.removeprefix(prefix)
        if kind != name and kind[:1].isupper():
            snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", kind).lower()
            definition.name = f"{prefix}_{_HASURA_NAMES.get(kind, snake)}"


def host_module(name: str) -> types.ModuleType:
    """A module for the generated types of one resource.

    ``<res>_bool_exp`` contains itself, and Strawberry looks up its name in
    the module of the type.
    """
    # Two schemas may each build a resource with the same name.
    module_name = f"{__name__}._generated.{name}_{next(_MODULE_IDS)}"
    module = types.ModuleType(module_name)
    sys.modules[module_name] = module
    return module


def input_type(
    name: str,
    annotations: dict[str, Any],
    *,
    module: types.ModuleType,
    defaults: dict[str, Any] | None = None,
    fields: dict[str, Any] | None = None,
) -> type:
    """Build an input type from its annotations.

    ``fields`` holds a ``strawberry.field(...)`` for names such as ``_and``.
    """
    namespace: dict[str, Any] = {
        "__annotations__": annotations,
        "__module__": module.__name__,
    }
    for attr, value in (defaults or {}).items():
        namespace[attr] = value
    for attr, value in (fields or {}).items():
        namespace[attr] = value
    built = strawberry.input(type(name, (), namespace), name=name)
    setattr(module, name, built)
    return built


def build_bool_exp(
    res: str,
    comparisons_by_field: dict[str, type],
    module: types.ModuleType,
) -> type:
    """Build ``<res>_bool_exp`` from a filter input for each column.

    A ``__`` path becomes a field of the linked record's own
    ``<res>_<link>_bool_exp``.
    """
    bool_exp_name = f"{res}_bool_exp"
    annotations: dict[str, Any] = {}
    linked: dict[str, dict[str, type]] = {}
    for path, comparison in comparisons_by_field.items():
        name, _, rest = path.partition("__")
        if rest:
            linked.setdefault(name, {})[rest] = comparison
        else:
            annotations[name] = comparison | None
    if clash := sorted(annotations.keys() & linked.keys()):
        raise ValueError(
            f"{bool_exp_name} filters {clash} both as a value and by its "
            "fields; filter its id by path instead, such as "
            f"'{clash[0]}__id'"
        )
    for name, paths in linked.items():
        annotations[name] = (
            build_bool_exp(f"{res}_{name}", paths, module) | None
        )
    defaults: dict[str, Any] = dict.fromkeys(annotations, UNSET)
    annotations |= {
        "and_": f"list[{bool_exp_name}] | None",
        "or_": f"list[{bool_exp_name}] | None",
        "not_": f"{bool_exp_name} | None",
    }
    fields = {
        "and_": strawberry.field(name="_and", default=UNSET),
        "or_": strawberry.field(name="_or", default=UNSET),
        "not_": strawberry.field(name="_not", default=UNSET),
    }
    return input_type(
        bool_exp_name,
        annotations,
        module=module,
        defaults=defaults,
        fields=fields,
    )


def build_order_by(
    res: str,
    sortable: list[str],
    module: types.ModuleType,
) -> type:
    """Build ``<res>_order_by``."""
    return input_type(
        f"{res}_order_by",
        dict.fromkeys(sortable, OrderBy | None),
        module=module,
        defaults=dict.fromkeys(sortable, UNSET),
    )
