"""Shared utilities for end-user CLI commands."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import typer

from infrahub_sdk.exceptions import NodeNotFoundError
from infrahub_sdk.schema import NodeSchemaAPI
from infrahub_sdk.utils import is_valid_uuid

if TYPE_CHECKING:
    from infrahub_sdk import InfrahubClient
    from infrahub_sdk.node import InfrahubNode
    from infrahub_sdk.schema import MainSchemaTypesAPI


async def resolve_node(
    client: InfrahubClient,
    kind: str,
    identifier: str,
    schema: MainSchemaTypesAPI | None = None,
    branch: str | None = None,
) -> InfrahubNode:
    """Resolve a node by identifier, trying multiple lookup strategies.

    Lookup order:
    1. UUID — if the identifier looks like a valid UUID.
    2. Default filter — if the schema defines a ``default_filter``
       (e.g., ``name__value``), use it as a keyword filter.
    3. HFID — if the schema defines a ``human_friendly_id``, treat
       the identifier as HFID components (split on ``/`` for
       multi-component HFIDs, or as a single component).

    Args:
        client: Initialised async Infrahub client.
        kind: Infrahub schema kind.
        identifier: UUID, display name, or HFID string.
        schema: Pre-fetched schema (fetched if not provided).
        branch: Optional target branch.

    Returns:
        The resolved InfrahubNode.

    Raises:
        NodeNotFoundError: If no lookup strategy finds the node.

    """
    if schema is None:
        schema = await client.schema.get(kind=kind, branch=branch)

    # 1. UUID
    if is_valid_uuid(identifier):
        return await client.get(kind=kind, id=identifier, branch=branch)

    # 2. Default filter
    if isinstance(schema, NodeSchemaAPI) and schema.default_filter:
        filters: dict[str, Any] = {schema.default_filter: identifier}
        node = await client.get(
            kind=kind,
            branch=branch,
            raise_when_missing=False,
            **filters,
        )
        if node is not None:
            return node

    # 3. HFID (single or multi-component separated by /)
    if isinstance(schema, NodeSchemaAPI) and schema.human_friendly_id:
        hfid_parts = identifier.split("/") if "/" in identifier else [identifier]
        node = await client.get(
            kind=kind,
            hfid=hfid_parts,
            branch=branch,
            raise_when_missing=False,
        )
        if node is not None:
            return node

    raise NodeNotFoundError(node_type=kind, identifier={"id": [identifier]}, branch_name=branch)


def prepare_relationship_data(data: dict[str, Any], schema: MainSchemaTypesAPI) -> dict[str, Any]:
    """Convert relationship values in a data dict to SDK-compatible format.

    Instead of resolving relationship values to UUIDs via round-trips,
    this converts them to a format the SDK natively understands:

    - UUID strings → passed through (SDK wraps as ``{"id": uuid}``)
    - Non-UUID strings → converted to HFID list (SDK wraps as ``{"hfid": [...]}``)
    - Lists → passed through (for cardinality-many HFID arrays)
    - Dicts → passed through
    - ``None`` → passed through for an optional cardinality-one relationship

    Attribute values are left unchanged.

    Args:
        data: Parsed data from ``--set`` arguments.
        schema: Schema for the kind being created/updated.

    Returns:
        A new dict with relationship values in SDK-compatible format.

    Raises:
        typer.BadParameter: If a mandatory or a cardinality-many relationship is ``None``.

    """
    rel_names = schema.relationship_names
    result: dict[str, Any] = {}
    for key, value in data.items():
        if key not in rel_names:
            result[key] = value
            continue
        if value is None:
            _raise_if_null_is_not_supported(key, schema)
        result[key] = _to_relationship_value(value)
    return result


def _raise_if_null_is_not_supported(name: str, schema: MainSchemaTypesAPI) -> None:
    """Refuse a null that the node would leave out of the mutation without an error."""
    rel_schema = schema.get_relationship(name)
    if rel_schema.cardinality_is_many:
        raise typer.BadParameter(f"'{name}' cannot be null, because it is a relationship of cardinality many.")
    if not rel_schema.optional:
        raise typer.BadParameter(f"'{name}' cannot be null, because it is a mandatory relationship.")


def raise_if_create_sets_relationship_to_null(data: dict[str, Any], schema: MainSchemaTypesAPI) -> None:
    """Refuse a null relationship, because the upsert leaves it out and keeps the peer of an existing node.

    Args:
        data: Data returned by :func:`prepare_relationship_data`.
        schema: Schema for the kind being created.

    Raises:
        typer.BadParameter: If a relationship is ``None``.

    """
    for name in schema.relationship_names:
        if name in data and data[name] is None:
            raise typer.BadParameter(
                f"'{name}' cannot be null when a node is created. Leave it out, or run infrahubctl object update "
                f"to remove the peer of an existing node."
            )


def _to_relationship_value(value: Any) -> Any:
    """Convert a user-provided value to SDK-compatible relationship format.

    Args:
        value: The raw value from the CLI (string, list, dict or None).

    Returns:
        A value suitable for passing to the SDK's node constructor.

    """
    if value is None or isinstance(value, (dict, list)):
        return value
    str_value = str(value)
    if is_valid_uuid(str_value):
        return str_value
    # Treat as HFID — split on / for multi-component HFIDs
    return str_value.split("/") if "/" in str_value else [str_value]
