"""What a delete would take with it, from Django's own ``Collector``."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import Any

import strawberry
from django.db import router
from django.db.models import Model, ProtectedError, QuerySet, RestrictedError
from django.db.models.deletion import Collector


@strawberry.type(description="How many records of one model.")
class RecordCount:
    model: str = strawberry.field(
        description="The app and model, such as `books.Author`."
    )
    count: int


@strawberry.type(description="What a delete would do.")
class DeletePreview:
    deletes: list[RecordCount] = strawberry.field(
        description="The records it would delete. Empty when it is refused."
    )
    blocked: list[RecordCount] = strawberry.field(
        description="The records that still use one of these, so the delete "
        "would be refused."
    )


def delete_preview(rows: QuerySet[Any]) -> DeletePreview:
    """Collect what deleting ``rows`` would delete, and delete nothing."""
    collector = Collector(using=router.db_for_write(rows.model), origin=rows)
    try:
        collector.collect(rows)
    except ProtectedError as error:
        return DeletePreview(
            deletes=[], blocked=_count(error.protected_objects)
        )
    except RestrictedError as error:
        return DeletePreview(
            deletes=[], blocked=_count(error.restricted_objects)
        )
    counts: Counter[type[Model]] = Counter()
    for model, instances in collector.data.items():
        counts[model] += len(instances)
    for queryset in collector.fast_deletes:
        counts[queryset.model] += queryset.count()
    return DeletePreview(deletes=_records(counts), blocked=[])


def _count(rows: Iterable[Model]) -> list[RecordCount]:
    return _records(Counter(type(row) for row in rows))


def _records(counts: Counter[type[Model]]) -> list[RecordCount]:
    # The rows of a plain many-to-many field are links, not records.
    return sorted(
        (
            RecordCount(model=model._meta.label, count=count)
            for model, count in counts.items()
            if count and not model._meta.auto_created
        ),
        key=lambda record: record.model,
    )
