"""Save, change and delete rows through strawberry-django."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any

import strawberry
from django.core.exceptions import NON_FIELD_ERRORS, ValidationError
from django.db import transaction
from django.db.models import ManyToOneRel, Model, QuerySet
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

    ``lines`` are the reverse foreign keys and generic relations whose rows are
    saved with this one, by wire name.
    """

    node: type
    model: type[Model]
    id_column: str
    get_queryset: Callable[[strawberry.Info], QuerySet[Any]]
    row_by_id: Callable[[strawberry.Info, str], QuerySet[Any]]
    lines: Mapping[str, Any] = dataclass_field(default_factory=dict)

    def create(self, info: strawberry.Info, data: dict[str, Any]) -> Any:
        data, lines = self._split(data)
        with transaction.atomic():
            data = self._link(info, self.model, self.node, data)
            row = self._save(info, self.model(), data)
            self._save_lines(info, row, lines, {})
        return self._read(info, self.get_queryset(info).filter(pk=row.pk))

    def update(
        self, info: strawberry.Info, pk: str, data: dict[str, Any]
    ) -> Any:
        data, lines = self._split(data)
        errors: dict[str, Any] = {}
        with transaction.atomic():
            row = self.row_by_id(info, pk).get()
            try:
                data = self._link(info, self.model, self.node, data)
                self._save(info, row, data)
            except ValidationError as error:
                if not lines:
                    raise
                errors = error.update_error_dict({})
            self._save_lines(info, row, lines, errors)
        return self._read(info, self.get_queryset(info).filter(pk=row.pk))

    def delete(self, info: strawberry.Info, pk: str) -> Any | None:
        row = self._read(info, self.row_by_id(info, pk))
        return None if row is None else resolvers.delete(info, row)

    def _read(self, info: strawberry.Info, rows: QuerySet[Any]) -> Any | None:
        return _optimize_queryset(rows, info).first()

    def _save(
        self, info: strawberry.Info, row: Model, data: dict[str, Any]
    ) -> Any:
        # Also for a new row: ``resolvers.create`` validates a copy, and loses
        # what ``clean()`` sets. A Django form saves the row it validated.
        return resolvers.update(info, row, data, key_attr=self.id_column)

    def _split(
        self, data: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
        """Separate the row's own values from its lines."""
        lines = {
            name: data[name]["data"] for name in self.lines if data.get(name)
        }
        own = {k: v for k, v in data.items() if k not in self.lines}
        return own, lines

    def _save_lines(
        self,
        info: strawberry.Info,
        parent: Model,
        lines: dict[str, list[dict[str, Any]]],
        errors: dict[str, Any],
    ) -> None:
        """Make the lines of ``parent`` the given ones, in the given order.

        A line with an ``id`` is changed, one without is added, and a line
        that isn't given is deleted. All errors are raised together, with keys
        such as ``lines.0.price``.
        """
        for name, rows in lines.items():
            relation = self.lines[name]
            model = relation.related_model
            by_key = isinstance(relation, ManyToOneRel)
            accessor = (
                relation.get_accessor_name() if by_key else relation.name
            )
            node = _linked_types(self.node).get(accessor)
            manager = getattr(parent, accessor)
            owner = (parent,) if by_key else (manager.content_type, parent.pk)
            back = dict(zip(back_columns(relation), owner, strict=True))
            current = {
                str(getattr(line, self.id_column)): line
                for line in run_type_get_queryset(manager.all(), node, info)
            }
            for key in current.keys() - {row.get("id") for row in rows}:
                current.pop(key).delete()
            saved: list[Any] = []
            for index, row in enumerate(rows):
                try:
                    line = self._line(row.get("id"), current)
                    values = self._link(
                        info,
                        model,
                        node,
                        {k: v for k, v in row.items() if k != "id"},
                    )
                    if line is None:
                        line = self._save(info, model(**back), values)
                    elif any(getattr(line, k) != v for k, v in values.items()):
                        self._save(info, line, values)
                    saved.append(line)
                except ValidationError as error:
                    for key, found in error.update_error_dict({}).items():
                        path = [name, str(index)]
                        if key != NON_FIELD_ERRORS:
                            path.append(key)
                        errors[".".join(path)] = found
            if (
                not errors
                and by_key
                and model._meta.order_with_respect_to == relation.field
            ):
                order = [line._order for line in saved]
                if order != sorted(order):
                    set_order = f"set_{model.__name__.lower()}_order"
                    getattr(parent, set_order)([line.pk for line in saved])
        if errors:
            raise ValidationError(errors)

    def _line(self, key: str | None, current: dict[str, Any]) -> Any | None:
        if key is None:
            return None
        if key not in current:
            message = ModelChoiceField.default_error_messages["invalid_choice"]
            raise ValidationError(
                {"id": ValidationError(message, code="invalid_choice")}
            )
        return current.pop(key)  # a line can be given only once

    def _link(
        self,
        info: strawberry.Info,
        model: type[Model],
        node: type | None,
        data: dict[str, Any],
    ) -> dict[str, Any]:
        """Replace the ids of linked rows with the rows themselves."""
        types = _linked_types(node)
        linked: dict[str, Any] = {}
        errors: dict[str, ValidationError] = {}
        for name, value in data.items():
            related = model._meta.get_field(name).related_model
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


def back_columns(relation: Any) -> tuple[str, ...]:
    """The columns that say which row a line belongs to."""
    if isinstance(relation, ManyToOneRel):
        return (relation.field.name,)
    # A generic link stores the kind of row and its key.
    return relation.content_type_field_name, relation.object_id_field_name


def _linked_types(node: type | None) -> dict[str, Any]:
    """Return the type each field of ``node`` links to, by Django name."""
    if node is None:
        return {}
    return {
        getattr(field, "django_name", None) or field.python_name: getattr(
            field, "django_type", None
        )
        for field in get_object_definition(node, strict=True).fields
    }


def input_to_dict(value: Any) -> dict[str, Any]:
    """Turn an input into a dict, without the fields the client left out.

    Nested inputs become dicts too. Fields that input extensions added to the
    instance are included.
    """
    out: dict[str, Any] = {}
    fields = value.__strawberry_definition__.fields
    declared_names = {field.python_name for field in fields}
    for field in fields:
        v = getattr(value, field.python_name, UNSET)
        if v is not UNSET:
            out[field.python_name] = _reduce(v)
    for name, v in getattr(value, "__dict__", {}).items():
        if (
            name not in declared_names
            and not name.startswith("_")
            and v is not UNSET
        ):
            out[name] = _reduce(v)
    return out


def _reduce(value: Any) -> Any:
    if _is_input_instance(value):
        return input_to_dict(value)
    if isinstance(value, list):
        return [_reduce(item) for item in value]
    return value


def _is_input_instance(value: Any) -> bool:
    """Whether ``value`` is an input, not a scalar that is a dataclass."""
    definition = get_object_definition(type(value))
    return definition is not None and definition.is_input
