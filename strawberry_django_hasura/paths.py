"""Follow a Django path such as ``folder__name`` on a model."""

from __future__ import annotations

from typing import Any

from django.db.models import Model
from django.db.models.constants import LOOKUP_SEP
from django.db.models.sql import Query


def path_column(model: type[Model], path: str) -> tuple[Any, bool]:
    """Return the column ``path`` ends at, and if it can reach several rows.

    A path that ends at a link gives the key the link stores. Django raises
    its ``FieldError`` when there is no such path.
    """
    steps, _, targets, _ = Query(model).names_to_path(
        path.split(LOOKUP_SEP), model._meta, fail_on_missing=True
    )
    return targets[0], any(step.m2m for step in steps)


def ends_at_link(model: type[Model], path: str) -> bool:
    """Whether ``path`` ends at a link instead of a column."""
    _, field, _, _ = Query(model).names_to_path(
        path.split(LOOKUP_SEP), model._meta, fail_on_missing=True
    )
    return bool(field.is_relation)
