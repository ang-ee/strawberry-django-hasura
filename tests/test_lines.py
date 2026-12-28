"""``lines=`` saves a row together with all its child rows."""

import pytest
import strawberry
import strawberry_django
from django.core.exceptions import ValidationError
from django.db.models.signals import post_save
from strawberry import auto

from strawberry_django_hasura import hasura_config, hasura_resource
from tests.models import AuthorModel, InvoiceLineModel, InvoiceModel


@strawberry_django.type(AuthorModel, name="LineAuthor")
class Author:
    name: auto

    @classmethod
    def get_queryset(cls, queryset, info):
        return queryset.exclude(name="hidden")


@strawberry_django.type(InvoiceLineModel, name="InvoiceLine")
class Line:
    id: auto
    title: auto
    price: auto
    author: Author | None

    @classmethod
    def get_queryset(cls, queryset, info):
        return queryset.exclude(title="hidden")


@strawberry_django.type(InvoiceModel, name="Invoice")
class Invoice:
    id: auto
    title: auto
    lines: list[Line]


def build(**extra):
    options = {
        "model": InvoiceModel,
        "name": "invoices",
        "filterable": ["id"],
        "sortable": ["title"],
        "aggregatable": [],
        "writable": ["title"],
        "lines": {"lines": ["title", "price", "author"]},
    }
    return hasura_resource(Invoice, **options | extra)


def make_schema(resource):
    return strawberry.Schema(
        resource.query, resource.mutation, config=hasura_config()
    )


schema = make_schema(build())
INSERT = """mutation($object: invoices_insert_input!) {
  insert_invoices_one(object: $object) { title lines { title price } } }"""
UPDATE = """mutation($id: String!, $set: invoices_set_input!) {
  update_invoices_by_pk(pk_columns: {id: $id}, _set: $set) {
    title lines { title price } } }"""


@pytest.fixture
def invoice(db):
    invoice = InvoiceModel.objects.create(title="A")
    for title in ("one", "two", "three"):
        InvoiceLineModel.objects.create(invoice=invoice, title=title, price=1)
    return invoice


def update(invoice, schema=schema, **values):
    return schema.execute_sync(
        UPDATE, variable_values={"id": str(invoice.pk), "set": values}
    )


def errors(result):
    error = result.errors[0].original_error
    assert isinstance(error, ValidationError)
    return error.message_dict


def lines(invoice):
    return list(invoice.lines.values_list("title", "price"))


def ids(invoice):
    return [str(pk) for pk in invoice.lines.values_list("pk", flat=True)]


def test_insert_with_lines(db):
    result = schema.execute_sync(
        INSERT,
        variable_values={
            "object": {
                "title": "B",
                "lines": {
                    "data": [{"title": "x", "price": 2}, {"title": "y"}]
                },
            }
        },
    )

    assert not result.errors
    assert result.data["insert_invoices_one"] == {
        "title": "B",
        "lines": [{"title": "x", "price": 2}, {"title": "y", "price": 0}],
    }


def test_the_list_says_what_happens_to_each_line(invoice):
    one, _, three = ids(invoice)
    data = [{"id": three}, {"title": "new"}, {"id": one, "price": 5}]

    result = update(invoice, lines={"data": data})

    assert not result.errors
    assert lines(invoice) == [("three", 1), ("new", 0), ("one", 5)]
    assert ids(invoice)[::2] == [three, one]
    assert result.data["update_invoices_by_pk"]["lines"] == [
        {"title": title, "price": price} for title, price in lines(invoice)
    ]


def test_keeps_what_clean_sets(invoice):
    assert not update(invoice, lines={"data": [{"title": "a"}]}).errors
    assert invoice.lines.get().note == "A"


@pytest.mark.parametrize("values", [{}, {"lines": None}])
def test_keeps_the_lines_when_they_are_not_sent(invoice, values):
    assert not update(invoice, title="B", **values).errors
    assert len(lines(invoice)) == 3


def test_an_empty_list_deletes_all_lines(invoice):
    assert not update(invoice, lines={"data": []}).errors
    assert lines(invoice) == []


def test_saves_only_the_lines_that_changed(invoice):
    one, two, three = ids(invoice)
    saved = []

    def receiver(instance, **kwargs):
        saved.append(instance.title)

    post_save.connect(receiver, sender=InvoiceLineModel)
    data = [{"id": one, "price": 1}, {"id": two, "price": 9}, {"id": three}]
    result = update(invoice, lines={"data": data})
    post_save.disconnect(receiver, sender=InvoiceLineModel)

    assert not result.errors
    assert saved == ["two"]


def test_reports_every_error_and_saves_nothing(invoice):
    one, two, _ = ids(invoice)
    data = [
        {"id": one, "price": -1},
        {"id": two, "price": 7},
        {"price": 1},
        {"title": "free", "price": 1},
    ]

    result = update(invoice, title="", lines={"data": data})

    assert set(errors(result)) == {
        "title",
        "lines.0.price",
        "lines.2.title",
        "lines.3",
    }
    assert lines(invoice) == [("one", 1), ("two", 1), ("three", 1)]


def test_refuses_a_line_of_another_row(invoice):
    other = InvoiceModel.objects.create(title="B")
    line = InvoiceLineModel.objects.create(invoice=other, title="theirs")

    result = update(invoice, lines={"data": [{"id": str(line.pk)}]})

    assert set(errors(result)) == {"lines.0.id"}
    assert lines(other) == [("theirs", 0)]
    assert len(lines(invoice)) == 3


def test_refuses_the_same_line_twice(invoice):
    one = ids(invoice)[0]

    result = update(invoice, lines={"data": [{"id": one}, {"id": one}]})

    assert set(errors(result)) == {"lines.1.id"}


def test_leaves_lines_the_reader_cannot_see(invoice):
    hidden = InvoiceLineModel.objects.create(invoice=invoice, title="hidden")

    assert not update(invoice, lines={"data": []}).errors
    assert ids(invoice) == [str(hidden.pk)]
    result = update(invoice, lines={"data": [{"id": str(hidden.pk)}]})
    assert set(errors(result)) == {"lines.0.id"}


def test_a_linked_row_must_be_visible(invoice):
    ann = AuthorModel.objects.create(name="Ann")
    hidden = AuthorModel.objects.create(name="hidden")
    data = [
        {"title": "a", "author": str(ann.pk)},
        {"title": "b", "author": str(hidden.pk)},
    ]

    assert set(errors(update(invoice, lines={"data": data}))) == {
        "lines.1.author"
    }
    assert not update(invoice, lines={"data": data[:1]}).errors
    assert invoice.lines.get().author == ann


def test_extend_adds_columns(invoice):
    resource = build()
    resource.extend(lines={"lines": ["note"]})

    result = update(
        invoice,
        schema=make_schema(resource),
        lines={"data": [{"title": "a", "note": "n"}]},
    )

    assert not result.errors
    assert invoice.lines.get().note == "n"


def test_the_columns_must_be_writable():
    with pytest.raises(TypeError, match="links back to the parent"):
        build(lines={"lines": ["invoice"]})
