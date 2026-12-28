"""The built resource exposes the roles it already knows."""

from __future__ import annotations

from dataclasses import fields

from strawberry.types import get_object_definition

from strawberry_django_hasura import HasuraResource
from tests.demo_schema import Note, resource


def _graphql_name(strawberry_type: type) -> str:
    definition = get_object_definition(strawberry_type)
    assert definition is not None
    return definition.name


def test_model_resource_exposes_role_named_types_and_roots():
    assert resource.node_type is Note
    assert _graphql_name(resource.filter_type) == "notes_bool_exp"
    assert _graphql_name(resource.order_by_type) == "notes_order_by"
    assert _graphql_name(resource.insert_input_type) == "notes_insert_input"
    assert _graphql_name(resource.set_input_type) == "notes_set_input"
    assert _graphql_name(resource.pk_columns_input_type) == (
        "notes_pk_columns_input"
    )
    assert _graphql_name(resource.aggregate_container_type) == (
        "notes_aggregate"
    )
    assert _graphql_name(resource.aggregate_type) == "NoteAggregate"
    assert _graphql_name(resource.group_type) == "notes_group"
    assert _graphql_name(resource.group_key_type) == "NoteGroupKey"
    assert _graphql_name(resource.group_by_spec_type) == "NoteGroupBySpec"
    assert _graphql_name(resource.group_order_type) == "NoteGroupOrder"
    assert _graphql_name(resource.having_type) == "NoteHaving"

    assert resource.list_root == "notes"
    assert resource.aggregate_root == "notes_aggregate"
    assert resource.detail_root == "notes_by_pk"
    assert resource.groups_root == "notes_groups"
    assert resource.groups_count_root == "notes_groups_count"
    assert resource.insert_one_root == "insert_notes_one"
    assert resource.update_by_pk_root == "update_notes_by_pk"
    assert resource.delete_by_pk_root == "delete_notes_by_pk"


def test_model_resource_exposes_builder_decided_write_facts():
    assert resource.enabled_operations == ("insert", "update", "delete")
    assert resource.insertable_fields == (
        "title",
        "word_count",
        "is_starred",
        "status",
        "metadata",
        "price",
    )
    assert resource.updatable_fields == (
        "title",
        "word_count",
        "is_starred",
        "status",
        "metadata",
        "price",
    )


def test_group_count_metadata_is_appended_for_positional_compatibility():
    names = [field.name for field in fields(HasuraResource)]

    # 0.12 appends argument metadata after the 0.11 positional prefix, and
    # 0.14 appends the row-source resource's row model after that.
    assert names[30:] == [
        "groups_count_root",
        "insert_argument_names",
        "update_argument_names",
        "row_model",
        "row_by_id",
        "options",
        "delete_preview_root",
    ]
