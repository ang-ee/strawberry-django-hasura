"""Resource-local configuration composes native aggregate and filter owners."""

from __future__ import annotations

import pytest
import strawberry
import strawberry_django
from strawberry import auto

from strawberry_django_hasura import (
    hasura_config,
    hasura_resource,
)
from tests.demo_schema import Note, NoteWriteBackend
from tests.models import AuthorModel, NoteModel


def note_resource(name="json_notes", **kwargs):
    return hasura_resource(
        Note,
        model=NoteModel,
        name=name,
        filterable=["title", "status"],
        sortable=["title"],
        get_queryset=lambda info: NoteModel.objects.all(),
        write_backend=NoteWriteBackend(),
        insert=False,
        update=False,
        delete=False,
        **kwargs,
    )


@pytest.mark.django_db
def test_json_measures_groups_having_counts_and_configuration_snapshot():
    NoteModel.objects.bulk_create(
        [
            NoteModel(
                title="first", metadata={"region": "north", "amount": 5}
            ),
            NoteModel(
                title="second", metadata={"region": "north", "amount": 7}
            ),
            NoteModel(
                title="third", metadata={"region": "south", "amount": 3}
            ),
        ]
    )
    paths = {"metadata.region": "str", "metadata.amount": "int"}
    resource = note_resource(
        aggregatable=["metadata.amount"],
        groupable=["metadata.region"],
        json_paths=paths,
    )
    paths.clear()
    schema = strawberry.Schema(query=resource.query, config=hasura_config())
    result = schema.execute_sync("""
        query {
          total: json_notes_aggregate {
            aggregate { count sum { metadata__amount } }
          }
          groups: json_notes_groups(
            group_by: [{field: METADATA__REGION}]
            having: {sum: {metadata__amount: {_gt: 4}}}
          ) {
            key { metadata__region }
            aggregate { count sum { metadata__amount } }
          }
          count: json_notes_groups_count(
            group_by: [{field: METADATA__REGION}]
            having: {sum: {metadata__amount: {_gt: 4}}}
          )
        }
    """)
    assert result.errors is None, result.errors
    assert result.data["total"]["aggregate"]["count"] == 3
    assert (
        int(result.data["total"]["aggregate"]["sum"]["metadata__amount"]) == 15
    )
    assert result.data["count"] == 1
    group = result.data["groups"][0]
    assert group["key"] == {"metadata__region": "north"}
    assert int(group["aggregate"]["sum"]["metadata__amount"]) == 12


@pytest.mark.django_db
def test_a_pattern_filters_every_query():
    NoteModel.objects.create(title="Alpha", status="published")
    NoteModel.objects.create(title="Bravo", status="draft")
    extended = note_resource(
        "extended_notes",
        aggregatable=[],
        groupable=["status"],
    )
    schema = strawberry.Schema(query=extended.query, config=hasura_config())
    result = schema.execute_sync("""
        query {
          rows: extended_notes(where: {_and: [{_or: [
            {title: {_iregex: "^al"}},
            {_not: {title: {_iregex: ".*"}}}
          ]}]}) { title }
          aggregate: extended_notes_aggregate(
            where: {title: {_iregex: "^al"}}
          ) { aggregate { count } }
          groups: extended_notes_groups(
            group_by: [{field: STATUS}], where: {title: {_iregex: "^al"}}
          ) { aggregate { count } }
          count: extended_notes_groups_count(
            group_by: [{field: STATUS}], where: {title: {_iregex: "^al"}}
          )
        }
    """)
    assert result.errors is None, result.errors
    assert result.data == {
        "rows": [{"title": "Alpha"}],
        "aggregate": {"aggregate": {"count": 1}},
        "groups": [{"aggregate": {"count": 1}}],
        "count": 1,
    }


def test_ambiguous_json_alias_fails_at_construction():
    with pytest.raises(ValueError, match="share alias"):
        note_resource(
            aggregatable=["metadata__amount"],
            json_paths={"metadata.amount": "int"},
        )


@pytest.mark.django_db
def test_nullable_one_to_one_key_keeps_native_alias_and_null():
    from tests.models import AuthorProfileModel

    author = AuthorModel.objects.create(name="Alice")
    AuthorProfileModel.objects.create(author=author, label="profile")
    AuthorProfileModel.objects.create(author=None, label="unassigned")

    @strawberry_django.type(AuthorProfileModel)
    class Profile:
        label: auto

    resource = hasura_resource(
        Profile,
        model=AuthorProfileModel,
        name="profiles",
        filterable=["author"],
        sortable=["label"],
        aggregatable=["id"],
        groupable=["author"],
        get_queryset=lambda info: AuthorProfileModel.objects.all(),
        write_backend=NoteWriteBackend(),
        insert=False,
        update=False,
        delete=False,
    )
    result = strawberry.Schema(
        query=resource.query, config=hasura_config()
    ).execute_sync("""
        {
          profiles_groups(group_by: [{field: AUTHOR}]) {
            key {author} aggregate {count}
          }
        }
    """)
    assert result.errors is None, result.errors
    groups = result.data["profiles_groups"]
    assert {group["key"]["author"] for group in groups} == {
        None,
        str(author.pk),
    }
    assert [group["aggregate"]["count"] for group in groups] == [1, 1]
