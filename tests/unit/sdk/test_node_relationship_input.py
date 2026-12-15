from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import pytest

from infrahub_sdk.node import InfrahubNode, InfrahubNodeSync

if TYPE_CHECKING:
    from pytest_httpx import HTTPXMock

    from infrahub_sdk.schema import NodeSchemaAPI
    from tests.unit.sdk.conftest import BothClients

client_types = ["standard", "sync"]

OWNER = {"hfid": ["dc-emea"], "kind": "CoreAccountGroup"}
LOCATION = {"name": {"value": "JFK1"}, "type": {"value": "SITE"}}


def _build_location(
    clients: BothClients, client_type: str, schema: NodeSchemaAPI, data: dict[str, Any]
) -> InfrahubNode | InfrahubNodeSync:
    if client_type == "standard":
        return InfrahubNode(client=clients.standard, schema=schema, data=data)
    return InfrahubNodeSync(client=clients.sync, schema=schema, data=data)


@dataclass
class RelationshipInputCase:
    name: str
    data: dict[str, Any]
    expected_list_input: dict[str, Any]
    expected_object_input: dict[str, Any]
    field_owners: dict[str, Any] = field(default_factory=dict)
    node_metadata: dict[str, Any] | None = None


RELATIONSHIP_INPUT_CASES = [
    RelationshipInputCase(
        name="peers-and-peer",
        data={**LOCATION, "tags": [{"id": "t1"}, {"id": "t2"}], "primary_tag": {"id": "p1"}},
        expected_list_input={**LOCATION, "tags": [{"id": "t1"}, {"id": "t2"}], "primary_tag": {"id": "p1"}},
        expected_object_input={
            **LOCATION,
            "tags": {"peers": [{"id": "t1"}, {"id": "t2"}]},
            "primary_tag": {"peer": {"id": "p1"}},
        },
    ),
    RelationshipInputCase(
        name="no-peers",
        data={**LOCATION, "tags": []},
        expected_list_input={**LOCATION, "tags": []},
        expected_object_input={**LOCATION, "tags": {"peers": []}},
    ),
    RelationshipInputCase(
        name="field-owners",
        data=LOCATION,
        field_owners={"description": [OWNER], "tags": [OWNER]},
        expected_list_input={
            **LOCATION,
            "description": {"owners": [OWNER]},
            "node_metadata": {"field_owners": [{"field": "tags", "owners": [OWNER]}]},
        },
        expected_object_input={**LOCATION, "description": {"owners": [OWNER]}, "tags": {"owners": [OWNER]}},
    ),
    RelationshipInputCase(
        name="field-owners-next-to-node-owners",
        data=LOCATION,
        field_owners={"tags": None},
        node_metadata={"owners": [OWNER]},
        expected_list_input={
            **LOCATION,
            "node_metadata": {"owners": [OWNER], "field_owners": [{"field": "tags", "owners": None}]},
        },
        expected_object_input={**LOCATION, "node_metadata": {"owners": [OWNER]}, "tags": {"owners": None}},
    ),
    RelationshipInputCase(
        name="attribute-owners-next-to-value",
        data={**LOCATION, "description": {"value": "Spare"}},
        field_owners={"description": []},
        expected_list_input={**LOCATION, "description": {"value": "Spare", "owners": []}},
        expected_object_input={**LOCATION, "description": {"value": "Spare", "owners": []}},
    ),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in RELATIONSHIP_INPUT_CASES])
@pytest.mark.parametrize("client_type", client_types)
async def test_relationship_input_shapes(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str, case: RelationshipInputCase
) -> None:
    node = _build_location(clients, client_type, location_schema, deepcopy(case.data))
    node._field_owners_input = deepcopy(case.field_owners)
    node._node_metadata_input = deepcopy(case.node_metadata)

    data = node._generate_input_data()["data"]["data"]
    assert data == case.expected_list_input

    node._use_relationship_input_objects(data)
    assert data == case.expected_object_input
    # The next mutation of the node must start from the same input.
    assert node._node_metadata_input == case.node_metadata


@pytest.mark.parametrize("client_type", client_types)
async def test_cleared_peer_becomes_null_peer(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    node = _build_location(
        clients,
        client_type,
        location_schema,
        {"id": "llllllll", **LOCATION, "primary_tag": {"node": {"id": "p1", "__typename": "BuiltinTag"}}},
    )
    node.primary_tag = None

    data = node._generate_input_data(exclude_unmodified=True)["data"]["data"]
    node._use_relationship_input_objects(data)

    assert data == {"id": "llllllll", "primary_tag": {"peer": None}}


@dataclass
class SaveCase:
    name: str
    data: dict[str, Any]
    server_takes_objects: bool | None
    expected_in_query: str
    expected_not_in_query: str


SAVE_CASES = [
    SaveCase(
        name="attributes-only",
        data=LOCATION,
        server_takes_objects=None,
        expected_in_query='value: "JFK1"',
        expected_not_in_query="peer",
    ),
    SaveCase(
        name="peer-to-a-server-that-takes-lists",
        data={**LOCATION, "primary_tag": {"id": "p1"}},
        server_takes_objects=False,
        expected_in_query='primary_tag: {\n                id: "p1"',
        expected_not_in_query="peer",
    ),
    SaveCase(
        name="peer-to-a-server-that-takes-objects",
        data={**LOCATION, "primary_tag": {"id": "p1"}},
        server_takes_objects=True,
        expected_in_query='primary_tag: {\n                peer: {\n                    id: "p1"',
        expected_not_in_query="field_owners",
    ),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in SAVE_CASES])
@pytest.mark.parametrize("client_type", client_types)
async def test_save_asks_the_server_only_for_relationships(
    httpx_mock: HTTPXMock, clients: BothClients, location_schema: NodeSchemaAPI, client_type: str, case: SaveCase
) -> None:
    if case.server_takes_objects is not None:
        members_kind = "INPUT_OBJECT" if case.server_takes_objects else "LIST"
        httpx_mock.add_response(
            method="POST",
            json={
                "data": {"relationship_input": {"inputFields": [{"name": "members", "type": {"kind": members_kind}}]}}
            },
            match_headers={"X-Infrahub-Tracker": "query-relationship-input"},
        )
    httpx_mock.add_response(
        method="POST",
        json={"data": {"BuiltinLocationCreate": {"ok": True, "object": {"id": "llllllll"}}}},
        match_headers={"X-Infrahub-Tracker": "mutation-builtinlocation-create"},
    )

    node = _build_location(clients, client_type, location_schema, deepcopy(case.data))
    if isinstance(node, InfrahubNode):
        await node.save()
    else:
        node.save()

    requests = httpx_mock.get_requests()
    assert len(requests) == (1 if case.server_takes_objects is None else 2)
    mutation = json.loads(requests[-1].content)["query"]
    assert case.expected_in_query in mutation
    assert case.expected_not_in_query not in mutation
