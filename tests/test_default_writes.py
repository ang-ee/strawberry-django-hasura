"""Without a write_backend, strawberry-django validates and saves."""

import pytest
import strawberry
import strawberry_django
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from django.db.models import Count
from strawberry import auto
from strawberry.tools import merge_types
from strawberry_django.optimizer import DjangoOptimizerExtension

from strawberry_django_hasura import (
    NestedInsert,
    hasura_config,
    hasura_resource,
)
from tests.models import AuthorModel, BookModel, ChapterModel


@strawberry_django.type(AuthorModel, name="Author")
class Author:
    name: auto


@strawberry_django.type(BookModel, name="Book")
class Book:
    id: auto
    title: auto
    author: Author


def build(**extra):
    return hasura_resource(
        Book,
        model=BookModel,
        name="books",
        filterable=["id"],
        sortable=["title"],
        aggregatable=[],
        writable=["title", "author"],
        get_queryset=lambda info: BookModel.objects.exclude(title="hidden"),
        **extra,
    )


books = build()
schema = strawberry.Schema(
    query=books.query, mutation=books.mutation, config=hasura_config()
)

INSERT = """mutation($title: String!, $author: ID!) {
  insert_books_one(object: {title: $title, author: $author}) {
    title author { name } } }"""
UPDATE = """mutation($id: String!, $set: books_set_input!) {
  update_books_by_pk(pk_columns: {id: $id}, _set: $set) {
    title author { name } } }"""
DELETE = "mutation($id: String!) { delete_books_by_pk(id: $id) { id title } }"


def run(query, **variables):
    return schema.execute_sync(query, variable_values=variables)


@pytest.fixture
def ann(db):
    return AuthorModel.objects.create(name="Ann")


def test_insert_update_and_delete(ann):
    result = run(INSERT, title="One", author=str(ann.pk))
    assert result.errors is None
    assert result.data["insert_books_one"] == {
        "title": "One",
        "author": {"name": "Ann"},
    }
    bob = AuthorModel.objects.create(name="Bob")
    pk = str(BookModel.objects.get().pk)
    result = run(UPDATE, id=pk, set={"author": str(bob.pk)})
    assert result.errors is None
    assert result.data["update_books_by_pk"] == {
        "title": "One",
        "author": {"name": "Bob"},
    }
    result = run(DELETE, id=pk)
    assert result.errors is None
    assert result.data["delete_books_by_pk"] == {"id": pk, "title": "One"}
    assert not BookModel.objects.exists()


def test_values_are_validated(ann):
    result = run(INSERT, title="", author=str(ann.pk))
    assert isinstance(result.errors[0].original_error, ValidationError)
    assert not BookModel.objects.exists()


def test_rows_outside_the_queryset_cannot_be_written(ann):
    hidden = BookModel.objects.create(title="hidden", author=ann)
    result = run(UPDATE, id=str(hidden.pk), set={"title": "seen"})
    assert isinstance(result.errors[0].original_error, ObjectDoesNotExist)
    result = run(DELETE, id=str(hidden.pk))
    assert result.errors is None
    assert result.data["delete_books_by_pk"] is None
    hidden.refresh_from_db()
    assert hidden.title == "hidden"


@strawberry_django.type(AuthorModel, name="ScopedAuthor")
class ScopedAuthor:
    name: auto
    books: list["ScopedBook"] = strawberry_django.field(  # noqa: UP037
        field_name="bookmodel_set"
    )
    book_count: int = strawberry_django.field(annotate=Count("bookmodel"))

    @classmethod
    def get_queryset(cls, queryset, info, **kwargs):
        return queryset.exclude(name="hidden")


@strawberry_django.type(BookModel, name="ScopedBook")
class ScopedBook:
    title: auto
    author: ScopedAuthor | None

    @classmethod
    def get_queryset(cls, queryset, info, **kwargs):
        return queryset.exclude(title="hidden")


scoped_authors = hasura_resource(
    ScopedAuthor,
    model=AuthorModel,
    name="authors",
    filterable=["id"],
    sortable=["name"],
    aggregatable=[],
    writable=["name"],
)
scoped_books = hasura_resource(
    ScopedBook,
    model=BookModel,
    name="books",
    filterable=["id"],
    sortable=["title"],
    aggregatable=[],
    writable=["title", "author"],
)
scoped = strawberry.Schema(
    query=merge_types("Query", (scoped_authors.query, scoped_books.query)),
    mutation=merge_types(
        "Mutation", (scoped_authors.mutation, scoped_books.mutation)
    ),
    config=hasura_config(),
    extensions=[DjangoOptimizerExtension],
)


def test_the_type_scopes_lists_details_and_links(ann):
    BookModel.objects.create(title="One", author=ann)
    hidden = BookModel.objects.create(title="hidden", author=ann)
    result = scoped.execute_sync(
        """query($id: String!) {
          books { title } books_by_pk(id: $id) { title }
          books_aggregate { aggregate { count } }
          authors { books { title } } }""",
        variable_values={"id": str(hidden.pk)},
    )
    assert result.errors is None
    assert result.data == {
        "books": [{"title": "One"}],
        "books_by_pk": None,
        "books_aggregate": {"aggregate": {"count": 1}},
        "authors": [{"books": [{"title": "One"}]}],
    }


@pytest.mark.parametrize("exists", [True, False])
def test_a_link_must_be_visible(db, exists):
    pk = AuthorModel.objects.create(name="hidden").pk if exists else 0
    result = scoped.execute_sync(
        INSERT, variable_values={"title": "One", "author": str(pk)}
    )
    error = result.errors[0].original_error
    assert isinstance(error, ValidationError)
    assert list(error.message_dict) == ["author"]
    assert not BookModel.objects.exists()


def test_writes_return_annotated_fields(db):
    result = scoped.execute_sync(
        """mutation { insert_authors_one(object: {name: "Ann"}) {
          name book_count } }"""
    )
    assert result.errors is None
    assert result.data["insert_authors_one"] == {
        "name": "Ann",
        "book_count": 0,
    }
    pk = str(AuthorModel.objects.get().pk)
    for mutation in (
        'update_authors_by_pk(pk_columns: {id: "%s"}, _set: {name: "Bo"})',
        'delete_authors_by_pk(id: "%s")',
    ):
        result = scoped.execute_sync(
            "mutation { row: " + mutation % pk + " { name book_count } }"
        )
        assert result.errors is None
        assert result.data["row"] == {"name": "Bo", "book_count": 0}


def test_a_write_that_hides_the_row_returns_null(db):
    result = scoped.execute_sync(
        'mutation { insert_authors_one(object: {name: "hidden"}) { name } }'
    )
    assert result.errors is None
    assert result.data["insert_authors_one"] is None
    assert AuthorModel.objects.filter(name="hidden").exists()


def test_a_refused_write_leaves_the_others(db):
    result = scoped.execute_sync(
        """mutation {
          a: insert_authors_one(object: {name: "Ann"}) { name }
          b: insert_authors_one(object: {name: ""}) { name }
          c: insert_authors_one(object: {name: "Cy"}) { name } }"""
    )
    assert [error.path for error in result.errors] == [["b"]]
    assert result.data == {
        "a": {"name": "Ann"},
        "b": None,
        "c": {"name": "Cy"},
    }


@pytest.mark.parametrize(
    "extra",
    [
        {"nested": [NestedInsert(relation="chapters", model=ChapterModel)]},
        {"field_id_decode": {"author": int}},
        {"insert_arguments": {"creation_key": str}},
    ],
)
def test_features_the_default_cannot_save_need_a_backend(extra):
    with pytest.raises(TypeError, match="write_backend"):
        build(**extra)
