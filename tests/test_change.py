"""``HasuraResource.change`` is the body of a handwritten mutation."""

import pytest
import strawberry
from django.core.exceptions import ObjectDoesNotExist
from strawberry import Info

from strawberry_django_hasura import HasuraResource, hasura_config
from tests.models import AuthorModel, BookModel
from tests.test_default_writes import Book, build

books = build()


def shout(book):
    book.title = book.title.upper()


def hide(book):
    book.title = "hidden"


def fail(book):
    book.author.delete()
    raise ValueError("refused")


@strawberry.type
class Mutation:
    @strawberry.mutation
    def shout(
        self, info: Info, id: strawberry.ID, title: str | None = None
    ) -> Book | None:
        values = {} if title is None else {"title": title}
        return books.change(info, id, shout, **values)

    @strawberry.mutation
    def hide(self, info: Info, id: strawberry.ID) -> Book | None:
        return books.change(info, id, hide)

    @strawberry.mutation
    def fail(self, info: Info, id: strawberry.ID) -> Book | None:
        return books.change(info, id, fail)


schema = strawberry.Schema(books.query, Mutation, config=hasura_config())


@pytest.fixture
def book(db):
    author = AuthorModel.objects.create(name="Ann")
    return BookModel.objects.create(title="a", author=author)


def run(name, book, extra=""):
    return schema.execute_sync(
        f'mutation {{ {name}(id: "{book.pk}"{extra}) '
        "{ title author { name } } }"
    )


def test_calls_the_method_saves_and_returns_the_row(book):
    result = run("shout", book)

    assert not result.errors
    assert result.data == {"shout": {"title": "A", "author": {"name": "Ann"}}}
    book.refresh_from_db()
    assert book.title == "A"


def test_sets_values_before_calling_the_method(book):
    assert run("shout", book, ', title: "b"').data["shout"]["title"] == "B"


def test_returns_null_when_the_row_is_no_longer_visible(book):
    result = run("hide", book)

    assert not result.errors
    assert result.data == {"hide": None}


def test_refuses_a_row_outside_the_scope(book):
    BookModel.objects.filter(pk=book.pk).update(title="hidden")

    result = run("shout", book)

    assert isinstance(result.errors[0].original_error, ObjectDoesNotExist)


def test_undoes_everything_when_the_method_fails(book):
    assert run("fail", book).errors
    assert AuthorModel.objects.exists()
    assert BookModel.objects.exists()


def test_needs_a_model_resource():
    rows = HasuraResource(query=Book, mutation=Book, types=[], name="rows")

    with pytest.raises(TypeError, match="rows was not made by"):
        rows.change(None, "1", shout)
