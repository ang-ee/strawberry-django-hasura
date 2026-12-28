"""Keep Python names as they are, as Hasura does.

Strawberry would turn ``order_by`` into ``orderBy``, which refine doesn't
send. Every schema with a resource needs this config::

    schema = strawberry.Schema(query=Query, config=hasura_config())
"""

from __future__ import annotations

from typing import Any

from strawberry.schema.config import StrawberryConfig
from strawberry.schema.name_converter import NameConverter


class SnakeNameConverter(NameConverter):
    """Use the Python name, unless a field has a ``name`` of its own."""

    def get_graphql_name(self, obj: Any) -> str:
        graphql_name = getattr(obj, "graphql_name", None)
        if graphql_name:
            return str(graphql_name)
        return str(obj.python_name)


def hasura_config() -> StrawberryConfig:
    """The config for a schema with resources."""
    return StrawberryConfig(name_converter=SnakeNameConverter())
