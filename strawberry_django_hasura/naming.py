"""Keep Python names as they are, as Hasura does.

Strawberry would turn ``order_by`` into ``orderBy``, which refine doesn't
send. Every schema with a resource needs this config::

    schema = strawberry.Schema(query=Query, config=hasura_config())
"""

from __future__ import annotations

from strawberry.schema.config import StrawberryConfig


def hasura_config() -> StrawberryConfig:
    """The config for a schema with resources."""
    return StrawberryConfig(auto_camel_case=False)
