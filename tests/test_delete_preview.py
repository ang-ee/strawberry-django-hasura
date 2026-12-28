"""``<res>_delete_preview`` says what a delete would do."""

import pytest
import strawberry
from django.db.models import PROTECT, RESTRICT
from strawberry.tools import merge_types

from strawberry_django_hasura import hasura_config, hasura_resource
from tests.models import AuthorModel, BookModel, ChapterModel, TagModel
from tests.test_default_writes import Author, build

books = build()
authors = hasura_resource(
    Author,
    model=AuthorModel,
    name="authors",
    filterable=["name"],
    sortable=["name"],
    aggregatable=[],
    writable=["name"],
)
schema = strawberry.Schema(
    merge_types("Query", (books.query, authors.query)), config=hasura_config()
)


@pytest.fixture
def book(db):
    author = AuthorModel.objects.create(name="Ann")
    book = BookModel.objects.create(title="a", author=author)
    book.tags.add(TagModel.objects.create(name="t"))
    ChapterModel.objects.create(book=book, title="1")
    ChapterModel.objects.create(book=book, title="2")
    return book


def run(root, where):
    result = schema.execute_sync(
        f"{{ {root}_delete_preview(where: {where}) "
        "{ deletes { model count } blocked { model count } } }"
    )
    assert not result.errors
    preview = result.data[f"{root}_delete_preview"]
    return {
        side: {row["model"]: row["count"] for row in rows}
        for side, rows in preview.items()
    }


def test_counts_what_goes_with_the_records(book):
    assert run("authors", '{name: {_eq: "Ann"}}') == {
        "deletes": {
            "tests.AuthorModel": 1,
            "tests.BookModel": 1,
            "tests.ChapterModel": 2,
        },
        "blocked": {},
    }
    assert AuthorModel.objects.exists()
    assert ChapterModel.objects.count() == 2


@pytest.mark.parametrize("on_delete", [PROTECT, RESTRICT])
def test_counts_what_blocks_the_delete(book, monkeypatch, on_delete):
    link = ChapterModel._meta.get_field("book").remote_field
    monkeypatch.setattr(link, "on_delete", on_delete)

    assert run("books", f'{{id: {{_eq: "{book.pk}"}}}}') == {
        "deletes": {},
        "blocked": {"tests.ChapterModel": 2},
    }


def test_nothing_matches(db):
    assert run("authors", "{}") == {"deletes": {}, "blocked": {}}


def test_counts_only_rows_in_scope(book):
    BookModel.objects.filter(pk=book.pk).update(title="hidden")

    assert run("books", "{}") == {"deletes": {}, "blocked": {}}


def test_needs_the_delete_operation():
    sdl = strawberry.Schema(
        query=build(delete=False).query, config=hasura_config()
    ).as_str()
    assert "delete_preview" not in sdl
