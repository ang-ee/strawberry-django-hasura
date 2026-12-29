"""Filters through links to many rows, and lines on a generic relation."""

from __future__ import annotations

import pytest
import strawberry
import strawberry_django
from django.core.exceptions import ValidationError
from strawberry import auto

from strawberry_django_hasura import (
    FilterablePathError,
    hasura_config,
    hasura_resource,
)
from tests.models import (
    AuthorModel,
    BookModel,
    ChapterModel,
    InvoiceModel,
    LabelModel,
    TagModel,
)


@strawberry_django.type(TagModel, name="ManyTag")
class Tag:
    name: auto


@strawberry_django.type(LabelModel, name="ManyLabel")
class Label:
    id: auto
    tag: Tag


@strawberry_django.type(InvoiceModel, name="ManyInvoice")
class Invoice:
    title: auto
    labels: list[Label]


@strawberry_django.type(ChapterModel, name="ManyChapter")
class Chapter:
    title: auto


@strawberry_django.type(AuthorModel, name="ManyAuthor")
class Author:
    name: auto


def build(node, model, name, **options):
    lists = {"sortable": [], "aggregatable": [], "writable": []}
    return hasura_resource(node, model=model, name=name, **lists | options)


invoices = build(
    Invoice,
    InvoiceModel,
    "invoices",
    filterable=["title", "labels__tag__name"],
    sortable=["title"],
    groupable=["title"],
    writable=["title"],
    lines={"labels": ["tag"]},
)
chapters = build(
    Chapter,
    ChapterModel,
    "chapters",
    filterable=["book__tags__name"],
    sortable=["title"],
    insert=False,
    update=False,
)
authors = build(
    Author,
    AuthorModel,
    "authors",
    filterable=["bookmodel__title", "bookmodel__tags__name"],
    sortable=["name"],
    insert=False,
    update=False,
)


@strawberry.type
class Query(invoices.query, chapters.query, authors.query):
    pass


schema = strawberry.Schema(Query, invoices.mutation, config=hasura_config())
INSERT = """mutation($object: invoices_insert_input!) {
  insert_invoices_one(object: $object) { title labels { tag { name } } } }"""
UPDATE = """mutation(
  $id: String!, $labels: invoices_labels_arr_rel_insert_input
) {
  update_invoices_by_pk(pk_columns: {id: $id}, _set: {labels: $labels}) {
    labels { tag { name } } } }"""


def run(query, **variables):
    result = schema.execute_sync(query, variable_values=variables)
    assert result.errors is None, result.errors
    return result.data


@pytest.fixture
def tags(db):
    return {
        name: TagModel.objects.create(name=name)
        for name in ("red", "blue", "green")
    }


@pytest.fixture
def labelled(tags):
    for title, names in (
        ("both", ["red", "blue"]),
        ("one", ["red"]),
        ("none", []),
    ):
        invoice = InvoiceModel.objects.create(title=title)
        for name in names:
            invoice.labels.create(tag=tags[name])


@pytest.mark.parametrize(
    ("where", "titles"),
    [
        ('{labels: {tag: {name: {_eq: "red"}}}}', ["both", "one"]),
        ('{labels: {tag: {name: {_in: ["red", "blue"]}}}}', ["both", "one"]),
        ('{labels: {tag: {name: {_neq: "red"}}}}', ["both"]),
        ('{_not: {labels: {tag: {name: {_eq: "blue"}}}}}', ["none", "one"]),
        ("{labels: {}}", ["both", "one"]),
        ("{_not: {labels: {}}}", ["none"]),
        (
            '{_and: [{labels: {tag: {name: {_eq: "red"}}}},'
            ' {labels: {tag: {name: {_eq: "blue"}}}}]}',
            ["both"],
        ),
        (
            '{labels: {tag: {name: {_eq: "red", _neq: "blue"}}},'
            ' title: {_neq: "one"}}',
            ["both"],
        ),
    ],
)
def test_filter_asks_if_there_is_such_a_row(labelled, where, titles):
    data = run(
        f"{{ invoices(where: {where}, order_by: [{{title: asc}}]) {{ title }}"
        f" invoices_aggregate(where: {where}) {{ aggregate {{ count }} }}"
        f" invoices_groups_count(group_by: [{{field: TITLE}}], where: {where})"
        " }"
    )
    assert [row["title"] for row in data["invoices"]] == titles
    count = len(titles)
    assert data["invoices_aggregate"]["aggregate"]["count"] == count
    assert data["invoices_groups_count"] == count


def test_filter_does_not_find_a_row_by_one_its_manager_hides(
    tags, monkeypatch
):
    author = AuthorModel.objects.create(name="Ada")
    book = BookModel.objects.create(title="A", author=author)
    book.tags.add(tags["red"], tags["blue"])
    visible = TagModel._base_manager.exclude(name="red")
    monkeypatch.setattr(TagModel.objects, "get_queryset", visible.all)

    query = """query($name: String!) {
      authors(where: {bookmodel: {tags: {name: {_eq: $name}}}}) { name } }"""
    assert run(query, name="blue") == {"authors": [{"name": "Ada"}]}
    assert run(query, name="red") == {"authors": []}


def test_filter_through_a_link_to_the_many_links_of_another(tags):
    author = AuthorModel.objects.create(name="Ada")
    for title, names in (("A", ["red", "blue"]), ("B", ["green"])):
        book = BookModel.objects.create(title=title, author=author)
        book.tags.add(*(tags[name] for name in names))
        ChapterModel.objects.create(book=book, title=f"{title}1", position=1)
    AuthorModel.objects.create(name="Bob")

    query = """query($names: [String!]) {
      chapters(where: {book: {tags: {name: {_in: $names}}}}) { title }
      authors(where: {bookmodel: {tags: {name: {_in: $names}}}}) { name } }"""
    data = run(query, names=["red", "blue"])
    assert data == {
        "chapters": [{"title": "A1"}],
        "authors": [{"name": "Ada"}],
    }

    # The title and the tag of one book, not of two.
    query = """{ authors(where: {bookmodel: {
      title: {_eq: "A"}, tags: {name: {_eq: "green"}}}}) { name } }"""
    assert run(query) == {"authors": []}


def test_save_with_generic_lines(tags):
    labels = {
        "data": [{"tag": str(tags[name].pk)} for name in ("red", "blue")]
    }
    InvoiceModel.objects.create(title="other").labels.create(tag=tags["red"])

    data = run(INSERT, object={"title": "A", "labels": labels})
    names = [
        label["tag"]["name"] for label in data["insert_invoices_one"]["labels"]
    ]
    assert names == ["red", "blue"]

    invoice = InvoiceModel.objects.get(title="A")
    kept = invoice.labels.get(tag=tags["red"])
    run(
        UPDATE,
        id=str(invoice.pk),
        labels={
            "data": [{"id": str(kept.pk)}, {"tag": str(tags["green"].pk)}]
        },
    )
    assert set(invoice.labels.values_list("tag__name", flat=True)) == {
        "red",
        "green",
    }
    assert invoice.labels.get(tag=tags["red"]).pk == kept.pk
    assert LabelModel.objects.count() == 3


def test_generic_lines_are_validated(tags):
    red = {"tag": str(tags["red"].pk)}
    values = {"title": "A", "labels": {"data": [red, red]}}
    result = schema.execute_sync(INSERT, variable_values={"object": values})
    assert isinstance(result.errors[0].original_error, ValidationError)
    assert "labels.1" in result.errors[0].original_error.message_dict
    assert not InvoiceModel.objects.exists()


def test_the_columns_of_a_generic_link_are_set_for_each_line():
    with pytest.raises(TypeError, match="'object_id' links back"):
        build(
            Invoice,
            InvoiceModel,
            "invoices",
            filterable=[],
            lines={"labels": ["tag", "object_id"]},
        )


@pytest.mark.parametrize("path", ["tags", "author"])
def test_a_plain_link_is_refused_when_ids_are_public(path):
    with pytest.raises(FilterablePathError, match=f"'{path}__sqid'"):
        build(Tag, BookModel, "books", filterable=[path], id_column="sqid")
