"""An app adds columns to a resource that another app made."""

import pytest
import strawberry
import strawberry_django
from strawberry import auto

from strawberry_django_hasura import hasura_config, hasura_resource
from tests.models import TaskModel

strawberry.enum(TaskModel.Status, name="TaskStatus")


@strawberry_django.type(TaskModel, name="ExtendedTask")
class Task:
    title: auto
    priority: auto


def make(**options):
    return hasura_resource(
        Task,
        model=TaskModel,
        name="extended_tasks",
        filterable=["title"],
        sortable=["title"],
        aggregatable=[],
        **options,
    )


@pytest.fixture
def schema():
    tasks = make(groupable=["title"], writable=["title"])

    @strawberry.type
    class Query(tasks.query):
        pass

    @strawberry.type
    class Mutation(tasks.mutation):
        pass

    tasks.extend(
        filterable=["status"],
        sortable=["priority"],
        groupable=["status"],
        writable=["priority"],
    )
    return strawberry.Schema(Query, Mutation, config=hasura_config())


def run(schema, query):
    result = schema.execute_sync(query)
    assert not result.errors, result.errors
    return result.data


@pytest.mark.django_db
def test_added_columns_filter_sort_group_and_write(schema):
    created = run(
        schema,
        'mutation { insert_extended_tasks_one(object: {title: "a", '
        "priority: HIGH}) { title priority } }",
    )
    assert created == {
        "insert_extended_tasks_one": {"title": "a", "priority": "HIGH"}
    }
    TaskModel.objects.create(title="b", status="done", priority=1)

    assert run(
        schema, "{ extended_tasks(where: {status: {_eq: DONE}}) { title } }"
    ) == {"extended_tasks": [{"title": "b"}]}
    assert run(
        schema, "{ extended_tasks(order_by: [{priority: asc}]) { title } }"
    ) == {"extended_tasks": [{"title": "b"}, {"title": "a"}]}
    groups = run(
        schema,
        "{ extended_tasks_groups(group_by: [{field: STATUS}]) "
        "{ key { status } aggregate { count } } }",
    )["extended_tasks_groups"]
    assert len(groups) == 2


def test_the_owners_columns_stay(schema):
    sdl = str(schema)
    start = sdl.index("input extended_tasks_bool_exp")
    assert "title: String_comparison_exp" in sdl[start : start + 200]


def test_extending_groups_needs_a_groups_root():
    with pytest.raises(TypeError, match="no groups root"):
        make().extend(groupable=["status"])
