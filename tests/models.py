"""The toy ``Note`` model for the test suite.

Django auto-imports ``<app>.models`` at setup, registering ``NoteModel`` so
pytest-django's ``db`` fixture builds its table via run-syncdb. The Hasura-
shaped schema is built in ``tests.demo_schema`` (imported by the fixtures
*after* ``django.setup``) — ``AggregateBuilder`` introspects the model's
relation tree, which is only ready once the app registry is fully populated,
so schema construction cannot run during ``models`` import. This split also
mirrors a real consumer: the model lives in ``app/models.py``, the schema
imports it.
"""

from __future__ import annotations

from typing import Any

from django.contrib.contenttypes.fields import (
    GenericForeignKey,
    GenericRelation,
)
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.lookups import In
from django_choices_field import IntegerChoicesField, TextChoicesField
from django_sqids import SqidsField


@SqidsField.register_lookup
class KnownIds(In):
    """The lookup the README recommends for Django 6.1."""

    def get_prep_lookup(self) -> Any:
        ids = super().get_prep_lookup()
        if not self.rhs_is_direct_value():
            return ids
        return [id for id in ids if id is not None]


class NoteModel(models.Model):
    sqid = SqidsField(real_field_name="id", prefix="sq")
    title = models.CharField(max_length=200)
    word_count = models.IntegerField(default=0)
    is_starred = models.BooleanField(default=False)
    status = models.CharField(max_length=20, default="draft")
    metadata = models.JSONField(default=dict, blank=True)
    # An exact fixed-point column (money/quantity shape) so the suite exercises
    # the Decimal comparison + Decimal aggregate wire — the operand and the
    # sum/min/max stay exact strings, never a lossy Float.
    price = models.DecimalField(max_digits=18, decimal_places=6, default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "tests"


class TaskModel(models.Model):
    """Choices columns whose enum names differ from the stored values."""

    class Status(models.TextChoices):
        TO_DO = "todo", "To do"
        IN_PROGRESS = "wip", "In progress"
        DONE = "done", "Done"

    class Priority(models.IntegerChoices):
        LOW = 1, "Low"
        HIGH = 2, "High"

    title = models.CharField(max_length=40)
    status = TextChoicesField(choices_enum=Status, default=Status.TO_DO)
    priority = IntegerChoicesField(choices_enum=Priority, null=True)

    class Meta:
        app_label = "tests"


class AuthorModel(models.Model):
    sqid = SqidsField(real_field_name="id", prefix="author-")
    name = models.CharField(max_length=200)

    class Meta:
        app_label = "tests"


class TagModel(models.Model):
    name = models.CharField(max_length=200)

    class Meta:
        app_label = "tests"


class BookModel(models.Model):
    sqid = SqidsField(real_field_name="id", prefix="book-")
    title = models.CharField(max_length=200)
    author = models.ForeignKey(AuthorModel, on_delete=models.CASCADE)
    tags = models.ManyToManyField(TagModel, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        app_label = "tests"


class ChapterModel(models.Model):
    """Belongs to a book, which can be saved with its chapters."""

    book = models.ForeignKey(
        BookModel, on_delete=models.CASCADE, related_name="chapters"
    )
    title = models.CharField(max_length=20)
    position = models.IntegerField(default=0)

    class Meta:
        app_label = "tests"


class LabelModel(models.Model):
    """A tag on a row of any model."""

    tag = models.ForeignKey(TagModel, on_delete=models.CASCADE)
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveBigIntegerField()
    target = GenericForeignKey()

    class Meta:
        app_label = "tests"
        constraints = [
            models.UniqueConstraint(
                fields=["tag", "content_type", "object_id"], name="label_once"
            )
        ]


class InvoiceModel(models.Model):
    title = models.CharField(max_length=20)
    labels = GenericRelation(LabelModel)

    class Meta:
        app_label = "tests"


class InvoiceLineModel(models.Model):
    invoice = models.ForeignKey(
        InvoiceModel, on_delete=models.CASCADE, related_name="lines"
    )
    title = models.CharField(max_length=20)
    price = models.PositiveIntegerField(default=0)
    author = models.ForeignKey(
        AuthorModel, on_delete=models.CASCADE, null=True, blank=True
    )
    note = models.CharField(max_length=20, blank=True)

    class Meta:
        app_label = "tests"
        order_with_respect_to = "invoice"

    def clean(self) -> None:
        self.note = self.note or self.title.upper()
        if self.title == "free" and self.price:
            raise ValidationError("A free line has no price.")


__all__ = [
    "AuthorModel",
    "BookModel",
    "ChapterModel",
    "InvoiceLineModel",
    "InvoiceModel",
    "LabelModel",
    "NoteModel",
    "TagModel",
    "TaskModel",
]


class AuthorProfileModel(models.Model):
    """A nullable one-to-one axis uses the native unsuffixed group alias."""

    author = models.OneToOneField(
        AuthorModel, on_delete=models.CASCADE, null=True
    )
    label = models.CharField(max_length=100)

    class Meta:
        app_label = "tests"


class ReadBoundaryModel(models.Model):
    """A custom PK and to-many filter exercise the read composition seam."""

    code = models.CharField(max_length=20, primary_key=True)
    score = models.IntegerField(default=0)
    status = models.CharField(max_length=20, default="public")
    optional_title = models.CharField(max_length=100, null=True)
    tags = models.ManyToManyField(TagModel, blank=True)

    class Meta:
        app_label = "tests"


class WriteBoundaryTargetModel(models.Model):
    """A natural-key target for writable one-to-one scalar coverage."""

    code = models.CharField(max_length=40, primary_key=True)

    class Meta:
        app_label = "tests"


class WriteBoundaryModel(models.Model):
    """Model-owned write exclusions and input scalar/default metadata."""

    title = models.CharField(max_length=40)
    protected_tags = models.ManyToManyField(
        TagModel, editable=False, related_name="protected_write_boundaries"
    )
    allowed_tags = models.ManyToManyField(
        TagModel, blank=True, related_name="allowed_write_boundaries"
    )
    owner = models.OneToOneField(
        WriteBoundaryTargetModel, on_delete=models.CASCADE, null=True
    )
    document = models.FileField(blank=True)
    revision = models.IntegerField(db_default=7)

    class Meta:
        app_label = "tests"
