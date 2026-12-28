"""A choices column reads, filters and writes with one GraphQL enum."""

import pytest
import strawberry
import strawberry_django
from strawberry import auto

from strawberry_django_hasura import hasura_config, hasura_resource
from tests.models import TaskModel

# A project names the enum when "Status" alone would be ambiguous.
strawberry.enum(TaskModel.Status, name="TaskStatus")


@strawberry_django.type(TaskModel, name="Task")
class Task:
    title: auto
    status: auto
    priority: auto


class TaskWriteBackend:
    def create(self, info, data):
        return TaskModel.objects.create(**data)

    def update(self, info, pk, data):
        TaskModel.objects.filter(pk=pk).update(**data)
        return TaskModel.objects.get(pk=pk)

    def delete(self, info, pk):
        raise NotImplementedError


def build(name):
    return hasura_resource(
        Task,
        model=TaskModel,
        name=name,
        filterable=["id", "title", "status", "priority"],
        sortable=["title"],
        aggregatable=[],
        groupable=["status"],
        get_queryset=lambda info: TaskModel.objects.all(),
        write_backend=TaskWriteBackend(),
    )


tasks, archived = build("tasks"), build("archived_tasks")


@strawberry.type
class Query(tasks.query, archived.query):
    pass


@strawberry.type
class Mutation(tasks.mutation):
    pass


schema = strawberry.Schema(
    query=Query, mutation=Mutation, config=hasura_config()
)


def run(query, **variables):
    result = schema.execute_sync(query, variable_values=variables)
    assert result.errors is None, result.errors
    return result.data


@pytest.fixture
def seeded(db):
    for title, status, priority in (
        ("a", "todo", 1),
        ("b", "wip", 2),
        ("c", "done", None),
    ):
        TaskModel.objects.create(title=title, status=status, priority=priority)


@pytest.mark.parametrize(
    ("where", "titles"),
    [
        ({"status": {"_eq": "IN_PROGRESS"}}, "b"),
        ({"status": {"_neq": "IN_PROGRESS"}}, "ac"),
        ({"status": {"_in": ["TO_DO", "DONE"]}}, "ac"),
        ({"status": {"_nin": ["TO_DO", "DONE"]}}, "b"),
        ({"priority": {"_eq": "HIGH"}}, "b"),
        ({"priority": {"_is_null": True}}, "c"),
        ({"_not": {"status": {"_eq": "DONE"}}}, "ab"),
    ],
)
def test_filter_takes_enum_names(seeded, where, titles):
    data = run(
        "query($where: tasks_bool_exp) {"
        " tasks(where: $where, order_by: [{title: asc}]) { title }"
        " tasks_aggregate(where: $where) { aggregate { count } } }",
        where=where,
    )
    assert "".join(row["title"] for row in data["tasks"]) == titles
    assert data["tasks_aggregate"]["aggregate"]["count"] == len(titles)


def test_every_name_read_can_be_filtered(seeded):
    """The value from a row or a group key goes straight into a filter."""
    data = run(
        "{ tasks { status }"
        " tasks_groups(group_by: [{field: STATUS}]) { key { status } } }"
    )
    names = {row["status"] for row in data["tasks"]}
    assert names == {row["key"]["status"] for row in data["tasks_groups"]}
    for name in names:
        rows = run(
            "query($status: TaskStatus!) {"
            " tasks(where: {status: {_eq: $status}}) { status } }",
            status=name,
        )
        assert rows["tasks"] == [{"status": name}]


@pytest.mark.django_db
def test_writes_take_enum_names():
    data = run(
        "mutation { insert_tasks_one(object:"
        ' {title: "a", status: IN_PROGRESS}) { status } }'
    )
    assert data["insert_tasks_one"] == {"status": "IN_PROGRESS"}
    task = TaskModel.objects.get()
    assert task.status is TaskModel.Status.IN_PROGRESS
    data = run(
        "mutation($id: String!) { update_tasks_by_pk("
        " pk_columns: {id: $id}, _set: {status: DONE}) { status } }",
        id=str(task.pk),
    )
    assert data["update_tasks_by_pk"] == {"status": "DONE"}


def test_stored_value_and_text_operators_are_refused():
    for operand in ('_eq: "wip"', "_eq: wip", '_ilike: "%w%"'):
        result = schema.execute_sync(
            f"{{ tasks(where: {{status: {{{operand}}}}}) {{ title }} }}"
        )
        assert result.errors


def test_two_resources_share_one_comparison_type():
    sdl = schema.as_str()
    assert sdl.count("input TaskStatus_comparison_exp {") == 1
    assert "input Status_comparison_exp {" not in sdl
