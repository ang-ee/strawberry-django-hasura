"""Turn a ``<res>_bool_exp`` into a Django ``Q``.

A field of the input has the name of its Django field. A linked record is a
nested input: ``book: {title: ...}`` is the lookup ``book__title``. Ids are
passed on as they are: the Django field converts them.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any

from django.core.exceptions import FieldDoesNotExist
from django.db.models import Model, Q, QuerySet
from strawberry import UNSET

from .comparisons import IDComparison
from .errors import bad_input

# Operator -> its Django lookup, and whether it is negated.
_LOOKUPS: Mapping[str, tuple[str, bool]] = MappingProxyType(
    {
        "eq": ("", False),
        "neq": ("", True),
        "gt": ("__gt", False),
        "gte": ("__gte", False),
        "lt": ("__lt", False),
        "lte": ("__lte", False),
        "in_": ("__in", False),
        "nin": ("__in", True),
        "like": ("__contains", False),
        "nlike": ("__contains", True),
        "ilike": ("__icontains", False),
        "nilike": ("__icontains", True),
        "similar": ("__contains", False),
        "nsimilar": ("__contains", True),
        "iregex": ("__iregex", False),
        "contains": ("__contains", False),
    }
)

#: ``run_query`` checks at import that it knows the same operators.
PORTABLE_LOOKUPS = frozenset(_LOOKUPS)

_AND = "and_"
_OR = "or_"
_NOT = "not_"
#: Operators that take a ``%`` / ``_`` pattern -> whether case matters.
LIKE_OPERATORS = {
    "like": True,
    "nlike": True,
    "ilike": False,
    "nilike": False,
    "similar": True,
    "nsimilar": True,
}
_POSSESSIVE = re.compile(r"(?<!\\)[*+?}]\+")


def check_regex(pattern: str) -> None:
    """Refuse a pattern that Python or PostgreSQL can't read."""
    try:
        re.compile(pattern)
        valid = _POSSESSIVE.search(pattern) is None
    except re.error:
        valid = False
    if not valid:
        raise bad_input("This is not a valid search pattern.")


def hasura_like_lookup(
    operand: Any,
    *,
    case_sensitive: bool,
) -> tuple[str, Any]:
    """Return the Django lookup and value for a ``LIKE`` pattern.

    A pattern with ``%`` only at its ends uses ``startswith``, ``endswith`` or
    ``contains``. Any other pattern becomes a regular expression.
    """
    lookup, value = _portable_like_lookup(str(operand), case_sensitive)
    if lookup is not None:
        return lookup, value
    return (
        "__regex" if case_sensitive else "__iregex",
        _like_pattern_to_regex(str(operand)),
    )


def hasura_like_matches(
    value: Any,
    operand: Any,
    *,
    case_sensitive: bool,
) -> bool:
    """Whether ``value`` matches a ``LIKE`` pattern."""
    if value is None:
        return False
    pattern = str(operand)
    lookup, needle = _portable_like_lookup(pattern, case_sensitive)
    text = str(value)
    if not case_sensitive:
        text = text.lower()
        needle = str(needle).lower()
    if lookup is None:
        flags = 0 if case_sensitive else re.IGNORECASE
        return (
            re.match(_like_pattern_to_regex(pattern), str(value), flags)
            is not None
        )
    if lookup.endswith("exact"):
        return text == str(needle)
    if lookup.endswith("contains"):
        return str(needle) in text
    if lookup.endswith("startswith"):
        return text.startswith(str(needle))
    if lookup.endswith("endswith"):
        return text.endswith(str(needle))
    raise AssertionError(f"unsupported portable LIKE lookup {lookup!r}")


def _portable_like_lookup(
    pattern: str,
    case_sensitive: bool,
) -> tuple[str | None, str]:
    if "_" in pattern or "\\" in pattern:
        return None, pattern
    prefix = "__" if case_sensitive else "__i"
    count = pattern.count("%")
    if count == 0:
        return f"{prefix}exact", pattern
    if count == 1:
        if pattern.startswith("%"):
            return f"{prefix}endswith", pattern[1:]
        if pattern.endswith("%"):
            return f"{prefix}startswith", pattern[:-1]
    if count == 2 and pattern.startswith("%") and pattern.endswith("%"):
        inner = pattern[1:-1]
        if "%" not in inner:
            return f"{prefix}contains", inner
    return None, pattern


def _like_pattern_to_regex(pattern: str) -> str:
    parts = ["^"]
    escaped = False
    for char in pattern:
        if escaped:
            parts.append(re.escape(char))
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == "%":
            parts.append(".*")
        elif char == "_":
            parts.append(".")
        else:
            parts.append(re.escape(char))
    if escaped:
        parts.append(re.escape("\\"))
    parts.append("$")
    return "".join(parts)


def comparison_to_q(field: str, cmp: Any) -> Q:
    """Combine all operators set on one field with AND."""
    q = Q()
    for operator in dataclasses.fields(cmp):
        attr = operator.name
        val = getattr(cmp, attr, UNSET)
        if val is UNSET:
            continue
        validate_comparison_operand(attr, val)
        if attr == "is_null":
            suffix, negate, val = "__isnull", not val, True
        else:
            suffix, negate = _LOOKUPS[attr]
        if attr in LIKE_OPERATORS:
            suffix, val = hasura_like_lookup(
                val, case_sensitive=LIKE_OPERATORS[attr]
            )
        elif attr == "iregex":
            check_regex(val)
        elif attr in {"eq", "neq"} and isinstance(cmp, IDComparison):
            # A field can turn an unknown id into ``None``. ``= None`` would
            # match the rows without a link; ``IN`` matches none.
            suffix, val = "__in", [val]
        clause = Q(**{f"{field}{suffix}": val})
        q &= ~clause if negate else clause
    return q


def validate_comparison_operand(attr: str, value: Any) -> None:
    """Refuse ``null``, which is not the same as leaving the operator out."""
    if value is None:
        raise bad_input(
            f"Filter operator {attr!r} does not accept null; "
            "use _is_null with true or false"
        )


def filter_queryset(
    queryset: QuerySet[Any],
    predicate: Q,
    *,
    prepare_queryset: Callable[[QuerySet[Any], Q], QuerySet[Any]]
    | None = None,
) -> QuerySet[Any]:
    """Filter, with each row at most once.

    A link to many rows can match one row several times, so such a filter
    selects the rows by primary key. ``prepare_queryset`` gets the queryset
    and the ``Q`` first, also when the ``Q`` is empty.
    """
    if prepare_queryset is not None:
        queryset = prepare_queryset(queryset, predicate)
    matched = queryset.filter(predicate)
    if not _has_to_many_lookup(queryset.model, predicate):
        return matched
    return queryset.filter(pk__in=matched.order_by().values("pk"))


def _has_to_many_lookup(model: type[Model], predicate: Q) -> bool:
    for child in predicate.children:
        if isinstance(child, Q):
            if _has_to_many_lookup(model, child):
                return True
        elif isinstance(child, tuple) and isinstance(child[0], str):
            name = child[0].split("__", 1)[0]
            try:
                field = model._meta.get_field(name)
            except FieldDoesNotExist:
                continue
            if field.many_to_many or field.one_to_many:
                return True
    return False


def where_to_q(
    where: Any,
    *,
    id_column: str = "pk",
    path: str = "",
    model: type[Model] | None = None,
) -> Q:
    """Turn a ``<res>_bool_exp`` into a ``Q``.

    ``id_column`` is the Django field behind ``id``, here and on linked
    records. ``path`` is the link ``where`` is about, such as ``"book__"``, and
    ``model`` the model it leads to. Only a filter through a link to many rows
    needs ``model``.
    """
    if where is None or where is UNSET:
        return Q()

    def translate(
        value: Any, path: str = path, model: type[Model] | None = model
    ) -> Q:
        return where_to_q(value, id_column=id_column, path=path, model=model)

    q = Q()
    for f in dataclasses.fields(where):
        val = getattr(where, f.name, UNSET)
        if val is UNSET or val is None:
            continue
        if f.name == _AND:
            for sub in val:
                q &= translate(sub)
        elif f.name == _OR:
            any_q = Q()
            for sub in val:
                any_q |= translate(sub)
            q &= any_q
        elif f.name == _NOT:
            q &= ~translate(val)
        elif hasattr(val, _AND):
            link = model._meta.get_field(f.name) if model else None
            linked: Any = link and link.related_model
            if model and link and (link.many_to_many or link.one_to_many):
                # As in Hasura, each condition asks if there is such a row, so
                # two of them can be met by different rows.
                rows = linked._default_manager.filter(
                    translate(val, "", linked)
                )
                having = model._base_manager.filter(**{f"{f.name}__in": rows})
                q &= Q(**{f"{path}pk__in": having.values("pk")})
            else:
                q &= translate(val, f"{path}{f.name}__", linked)
        else:
            column = id_column if f.name == "id" else f.name
            q &= comparison_to_q(f"{path}{column}", val)
    return q
