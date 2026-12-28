"""Helpers for Hasura mutation inputs (insert / update / delete by pk).

The owner of persistence is the Django model, saved by strawberry-django
unless the caller brings a write backend; this only translates the Hasura
input envelopes into model kwargs:

- ``insert_<resource>_one(object: <resource>_insert_input)`` →
  ``create(**...)``.
- ``update_<resource>_by_pk(pk_columns: ..., _set: <resource>_set_input)``
  → patch only the *set* fields, so an omitted column is never clobbered.
- ``delete_<resource>_by_pk(id: String)`` → the model's ``delete()``.

``input_to_dict`` is dialect-agnostic — the insert / ``_set`` envelope
reduces to the same "set (non-UNSET) fields as kwargs" as any GraphQL input.
It recurses into nested input objects (Hasura array-relationship inserts —
``<relation>: {data: [<child>...]}``) so the caller's write backend receives
plain nested dicts, never half-decoded strawberry input instances. Only a
declared strawberry **input** reduces: any other value — a scalar, a list of
scalar operands (an m2m ``[ID!]`` array), a tuple, or a custom-scalar value
that happens to be a dataclass — passes through verbatim.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import strawberry
from django.core.exceptions import ValidationError
from django.db.models import Model, QuerySet
from django.forms import ModelChoiceField
from strawberry import UNSET
from strawberry.types import get_object_definition
from strawberry_django.mutations import resolvers
from strawberry_django.queryset import run_type_get_queryset

from .connection import _optimize_queryset


@dataclass(frozen=True)
class ModelWriteBackend:
    """The default ``write_backend``: strawberry-django validates and saves.

    A linked row must be one that the ``get_queryset`` of its type returns.
    The saved row is read again for the client's selection, and is ``None``
    when ``get_queryset`` no longer returns it.
    """

    node: type
    model: type[Model]
    id_column: str
    get_queryset: Callable[[strawberry.Info], QuerySet[Any]]
    row_by_id: Callable[[strawberry.Info, str], QuerySet[Any]]

    def create(self, info: strawberry.Info, data: dict[str, Any]) -> Any:
        data = self._link(info, data)
        row = resolvers.create(info, self.model, data, key_attr=self.id_column)
        return self._read(info, self.get_queryset(info).filter(pk=row.pk))

    def update(
        self, info: strawberry.Info, pk: str, data: dict[str, Any]
    ) -> Any:
        row = self.row_by_id(info, pk).get()
        data = self._link(info, data)
        resolvers.update(info, row, data, key_attr=self.id_column)
        return self._read(info, self.get_queryset(info).filter(pk=row.pk))

    def delete(self, info: strawberry.Info, pk: str) -> Any | None:
        row = self._read(info, self.row_by_id(info, pk))
        return None if row is None else resolvers.delete(info, row)

    def _read(self, info: strawberry.Info, rows: QuerySet[Any]) -> Any | None:
        return _optimize_queryset(rows, info).first()

    def _link(
        self, info: strawberry.Info, data: dict[str, Any]
    ) -> dict[str, Any]:
        """Replace the ids of linked rows with the rows themselves."""
        definition = get_object_definition(self.node, strict=True)
        types = {
            getattr(field, "django_name", None) or field.python_name: getattr(
                field, "django_type", None
            )
            for field in definition.fields
        }
        linked: dict[str, Any] = {}
        errors: dict[str, ValidationError] = {}
        for name, value in data.items():
            related = self.model._meta.get_field(name).related_model
            if related is None or value is None:
                continue
            rows = run_type_get_queryset(
                related._default_manager.all(), types.get(name), info
            )
            choice = ModelChoiceField(rows, to_field_name=self.id_column)
            try:
                linked[name] = (
                    [choice.clean(item) for item in value]
                    if isinstance(value, list)
                    else choice.clean(value)
                )
            except ValidationError as error:
                errors[name] = error
        if errors:
            raise ValidationError(errors)
        return data | linked


def input_to_dict(value: Any) -> dict[str, Any]:
    """Return declared fields and public instance extras, skipping UNSET."""
    out: dict[str, Any] = {}
    fields = value.__strawberry_definition__.fields
    declared_names = {field.python_name for field in fields}
    for field in fields:
        v = getattr(value, field.python_name, UNSET)
        if v is not UNSET:
            out[field.python_name] = _reduce(v)
    # Input extensions may exist only as values on the converted instance.
    # Slotted inputs without an instance dictionary have no extras.
    for name, v in getattr(value, "__dict__", {}).items():
        if (
            name not in declared_names
            and not name.startswith("_")
            and v is not UNSET
        ):
            out[name] = _reduce(v)
    return out


def _reduce(value: Any) -> Any:
    """Reduce one input field value, recursing through nested input objects."""
    if _is_input_instance(value):
        return input_to_dict(value)
    if isinstance(value, list):
        return [_reduce(item) for item in value]
    return value


def _is_input_instance(value: Any) -> bool:
    """Return whether ``value`` is a strawberry **input** instance.

    The check is strawberry's own type definition (``is_input``), not "is a
    dataclass": a custom scalar may parse to a plain dataclass value (a
    ``Money``/``GeoPoint`` object) that must reach the write backend intact,
    never flattened to a dict.
    """
    definition = get_object_definition(type(value))
    return definition is not None and definition.is_input
