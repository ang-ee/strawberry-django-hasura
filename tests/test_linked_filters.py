"""Filters on a linked record, and on the totals of a group."""

from __future__ import annotations

import pytest
import strawberry
import strawberry_django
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
    InvoiceLineModel,
    InvoiceModel,
)


@strawberry_django.type(ChapterModel)
class LinkedChapter:
    title: auto


resource = hasura_resource(
    LinkedChapter,
    model=ChapterModel,
    name="linked_chapters",
    id_column="sqid",
    filterable=["book__sqid", "book__author__name"],
    sortable=["title"],
    aggregatable=["position"],
    groupable=["title"],
    get_queryset=lambda info: ChapterModel.objects.all(),
    write_backend=object(),
    insert=False,
    update=False,
    delete=False,
)
schema = strawberry.Schema(query=resource.query, config=hasura_config())


def run(query: str):
    result = schema.execute_sync(query)
    assert result.errors is None, result.errors
    return result.data


@pytest.fixture
def book(db):
    author = AuthorModel.objects.create(name="Ada")
    book = BookModel.objects.create(title="A", author=author)
    other = BookModel.objects.create(title="B", author=author)
    for title, position in (("one", 1), ("one", 2), ("two", 3)):
        ChapterModel.objects.create(book=book, title=title, position=position)
    ChapterModel.objects.create(book=other, title="three", position=9)
    return book


@pytest.mark.parametrize(
    ("where", "count"),
    [
        ('{book: {id: {_eq: "book-%s"}}}', 3),
        ('{book: {id: {_neq: "book-%s"}}}', 1),
        ('{book: {id: {_in: ["book-%s"]}}}', 3),
        ('{_not: {book: {id: {_eq: "book-%s"}}}}', 1),
        ('{book: {_or: [{id: {_eq: "book-%s"}}]}}', 3),
        ('{book: {author: {name: {_eq: "Ada"}}}}', 4),
        ('{book: {id: {_eq: "nonsense"}}}', 0),
        ('{book: {id: {_eq: "book-0"}}}', 0),
        ('{book: {id: {_neq: "nonsense"}}}', 4),
        ("{book: {}}", 4),
    ],
)
def test_filter_by_a_linked_record(book, where, count):
    where = where.replace("book-%s", book.sqid)
    data = run(
        f"{{ linked_chapters_aggregate(where: {where})"
        " { aggregate { count } } }"
    )
    assert data["linked_chapters_aggregate"]["aggregate"]["count"] == count


@pytest.mark.parametrize(
    ("having", "titles"),
    [
        ("{count: {_gt: 1}}", {"one"}),
        ("{sum: {position: {_gte: 3}}}", {"one", "two", "three"}),
        ("{sum: {position: {_gte: 3}}, count: {_eq: 1}}", {"two", "three"}),
        ("{max: {position: {_in: [2, 9]}}}", {"one", "three"}),
        ("{avg: {position: {_nin: [1.5]}}}", {"two", "three"}),
        ("{}", {"one", "two", "three"}),
    ],
)
def test_filter_groups_by_their_totals(book, having, titles):
    data = run(
        "{ linked_chapters_groups(group_by: [{field: TITLE}],"
        f" having: {having}) {{ key {{ title }} }}"
        "  linked_chapters_groups_count(group_by: [{field: TITLE}],"
        f" having: {having}) }}"
    )
    found = {group["key"]["title"] for group in data["linked_chapters_groups"]}
    assert found == titles
    assert data["linked_chapters_groups_count"] == len(titles)


@pytest.mark.parametrize(
    "having", ["{count: {_is_null: true}}", "{count: {_gt: null}}"]
)
def test_a_condition_that_cannot_apply_is_refused(book, having):
    result = schema.execute_sync(
        "{ linked_chapters_groups_count(group_by: [{field: TITLE}],"
        f" having: {having}) }}"
    )
    assert result.errors is not None
    assert result.errors[0].extensions == {"code": "BAD_USER_INPUT"}


def test_a_negative_limit_is_bad_input(book):
    result = schema.execute_sync("{ linked_chapters(limit: -1) { title } }")
    assert result.errors is not None
    assert result.errors[0].extensions == {"code": "BAD_USER_INPUT"}


def test_the_database_key_is_refused():
    with pytest.raises(Exception, match="book__sqid"):
        hasura_resource(
            LinkedChapter,
            model=ChapterModel,
            name="wrong_chapters",
            filterable=["book__id"],
            sortable=[],
            aggregatable=[],
            id_column="sqid",
        )


def test_generated_types_have_hasura_names():
    sdl = schema.as_str()
    for name in (
        "linked_chapters_aggregate_fields",
        "linked_chapters_sum_fields",
        "linked_chapters_group_key",
        "linked_chapters_group_by",
        "linked_chapters_group_order_by",
        "linked_chapters_groupable_field",
        "linked_chapters_having",
        "linked_chapters_sum_having",
    ):
        assert f" {name} {{" in sdl
    assert "linkedChapters" not in sdl.replace("linkedChapters_Query", "")


# What refine sends for each of its operators, for the value "ad".
@pytest.mark.parametrize(
    ("condition", "names"),
    [
        ('_iregex: "^ad"', {"Ada", "Adam"}),
        ('_iregex: "^(?!ad)"', {"Brad", "bob"}),
        ('_iregex: "ad$"', {"Brad"}),
        ('_iregex: "(?<!ad)$"', {"Ada", "Adam", "bob"}),
        ('_similar: "Ad%"', {"Ada", "Adam"}),
        ('_nsimilar: "Ad%"', {"Brad", "bob"}),
        ('_similar: "%ad"', {"Brad"}),
        ('_nsimilar: "%ad"', {"Ada", "Adam", "bob"}),
    ],
)
def test_starts_and_ends_with(book, condition, names):
    AuthorModel.objects.all().update(name="Ada")
    for name in ("Adam", "Brad", "bob"):
        author = AuthorModel.objects.create(name=name)
        other = BookModel.objects.create(title=name, author=author)
        ChapterModel.objects.create(book=other, title=name, position=1)
    ChapterModel.objects.filter(book__author__name="Ada").delete()
    ChapterModel.objects.create(book=book, title="Ada", position=1)
    data = run(
        "{ linked_chapters(where: {book: {author: {name: {"
        f"{condition}}}}}}}}}) {{ title }} }}"
    )
    assert {row["title"] for row in data["linked_chapters"]} == names


def test_group_by_a_linked_record(book):
    groups = hasura_resource(
        LinkedChapter,
        model=ChapterModel,
        name="grouped_chapters",
        filterable=["book__id"],
        sortable=["title"],
        aggregatable=[],
        groupable=["book__id"],
    )
    result = strawberry.Schema(
        query=groups.query, config=hasura_config()
    ).execute_sync(
        "{ grouped_chapters_groups(group_by: [{field: BOOK_ID}],"
        ' order_by: [{field: "book_id", direction: DESC}])'
        " { key { book_id } aggregate { count } } }"
    )
    assert result.errors is None, result.errors
    assert result.data["grouped_chapters_groups"] == [
        {"key": {"book_id": str(book.pk + 1)}, "aggregate": {"count": 1}},
        {"key": {"book_id": str(book.pk)}, "aggregate": {"count": 3}},
    ]


def test_two_groups_cannot_share_a_name():
    with pytest.raises(ValueError, match="book_id"):
        hasura_resource(
            LinkedChapter,
            model=ChapterModel,
            name="twice_chapters",
            filterable=[],
            sortable=[],
            aggregatable=[],
            groupable=["book", "book__id"],
        )


@pytest.mark.parametrize(
    "arguments",
    [
        'group_by: [{field: TITLE}], order_by: [{field: "nope"}]',
        "group_by: [{field: TITLE, granularity: MONTH}]",
    ],
)
def test_an_impossible_group_is_bad_input(book, arguments):
    result = schema.execute_sync(
        f"{{ linked_chapters_groups({arguments}) {{ key {{ title }} }} }}"
    )
    assert result.errors is not None
    assert result.errors[0].extensions == {"code": "BAD_USER_INPUT"}


def test_two_apps_can_add_the_same_column(book):
    extended = hasura_resource(
        LinkedChapter,
        model=ChapterModel,
        name="extended_chapters",
        filterable=["title"],
        sortable=["title"],
        aggregatable=[],
        groupable=["title"],
    )
    for _ in range(2):
        extended.extend(
            filterable=["position"],
            sortable=["position"],
            aggregatable=["position"],
            groupable=["position"],
            writable=["position"],
        )
    sdl = strawberry.Schema(
        query=extended.query, config=hasura_config()
    ).as_str()
    groupable = sdl.split("enum extended_chapters_groupable_field {")[1]
    assert groupable.split("}")[0].split() == ["TITLE", "POSITION"]


@pytest.mark.parametrize(
    ("path", "public"), [("pk", "'id'"), ("book__pk", "'book__sqid'")]
)
def test_the_database_key_is_refused_by_any_name(path, public):
    with pytest.raises(FilterablePathError, match=f"public id is {public}"):
        hasura_resource(
            LinkedChapter,
            model=ChapterModel,
            name="key_chapters",
            id_column="sqid",
            filterable=[path],
            sortable=[],
            aggregatable=[],
        )


@strawberry_django.type(InvoiceLineModel)
class LinkedLine:
    title: auto


@pytest.mark.parametrize(
    ("condition", "titles"),
    [
        ('_neq: "nonsense"', {"linked", "unlinked"}),
        ('_nin: ["nonsense", "x"]', {"linked", "unlinked"}),
        ('_eq: "nonsense"', set()),
        ('_in: ["nonsense"]', set()),
    ],
)
def test_an_unknown_id_excludes_nothing(db, condition, titles):
    author = AuthorModel.objects.create(name="Ada")
    invoice = InvoiceModel.objects.create(title="A")
    for title, linked in (("linked", author), ("unlinked", None)):
        InvoiceLineModel.objects.create(
            invoice=invoice, title=title, author=linked
        )
    lines = hasura_resource(
        LinkedLine,
        model=InvoiceLineModel,
        name="linked_lines",
        id_column="sqid",
        filterable=["author__sqid"],
        sortable=["title"],
        aggregatable=[],
        insert=False,
        update=False,
        delete=False,
    )
    result = strawberry.Schema(
        query=lines.query, config=hasura_config()
    ).execute_sync(
        f"{{ linked_lines(where: {{author: {{id: {{{condition}}}}}}})"
        " { title } }"
    )
    assert result.errors is None, result.errors
    assert {row["title"] for row in result.data["linked_lines"]} == titles
