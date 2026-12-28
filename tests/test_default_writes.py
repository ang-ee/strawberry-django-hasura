"""Without a write_backend, strawberry-django validates and saves."""

import pytest
import strawberry
import strawberry_django
from django.core.exceptions import ObjectDoesNotExist, ValidationError
from strawberry import auto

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
