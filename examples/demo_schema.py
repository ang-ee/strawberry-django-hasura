"""A small ``Note`` schema for ``server.py`` and the refine client.

Configure Django and call ``django.setup()`` before importing this module.
"""

from __future__ import annotations

import strawberry
import strawberry_django
from django.db import models
from django_sqids import SqidsField
from strawberry import auto

from strawberry_django_hasura import hasura_config, hasura_resource


class NoteModel(models.Model):
    sqid = SqidsField(real_field_name="id", prefix="sq")
    title = models.CharField(max_length=200)
    word_count = models.IntegerField(default=0)
    is_starred = models.BooleanField(default=False)
    status = models.CharField(max_length=20, default="draft")
    metadata = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "contenttypes"  # an installed app, so the toy registers


@strawberry_django.type(NoteModel)
class Note:
    id: strawberry.ID = strawberry_django.field(field_name="sqid")
    title: auto
    word_count: auto
    is_starred: auto
    status: auto
    metadata: auto
    updated_at: auto


notes = hasura_resource(
    Note,
    model=NoteModel,
    name="notes",
    id_column="sqid",
    filterable=["id", "title", "word_count", "is_starred", "status"],
    sortable=["title", "word_count", "updated_at"],
    aggregatable=["word_count"],
    writable=["title", "word_count", "is_starred", "status"],
)

schema = strawberry.Schema(
    query=notes.query, mutation=notes.mutation, config=hasura_config()
)


def create_table() -> None:
    from django.db import connection

    with connection.schema_editor() as editor:
        editor.create_model(NoteModel)


def seed() -> None:
    if NoteModel.objects.exists():
        return
    NoteModel.objects.create(
        title="Alpha", word_count=10, is_starred=True, status="published"
    )
    NoteModel.objects.create(
        title="Bravo", word_count=30, is_starred=False, status="draft"
    )
    NoteModel.objects.create(
        title="Cee", word_count=20, is_starred=True, status="published"
    )
