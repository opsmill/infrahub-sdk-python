from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass, field
from io import BytesIO
from typing import TYPE_CHECKING, Any

import pytest

from infrahub_sdk.exceptions import GraphQLError
from infrahub_sdk.node import InfrahubNode, InfrahubNodeSync
from infrahub_sdk.schema import NodeSchema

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
    expected_trackers: list[str]
    expected_in_query: str
    expected_not_in_query: str


SAVE_CASES = [
    SaveCase(
        name="attributes-only",
        data=LOCATION,
        expected_trackers=["mutation-builtinlocation-create"],
        expected_in_query='value: "JFK1"',
        expected_not_in_query="peer",
    ),
    SaveCase(
        name="peer-to-a-server-that-takes-lists",
        data={**LOCATION, "primary_tag": {"id": "p1"}},
        expected_trackers=["query-relationship-input", "mutation-builtinlocation-create"],
        expected_in_query='primary_tag: {\n                id: "p1"',
        expected_not_in_query="peer",
    ),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in SAVE_CASES])
@pytest.mark.parametrize("client_type", client_types)
async def test_save_sends_the_current_input_first(
    httpx_mock: HTTPXMock, clients: BothClients, location_schema: NodeSchemaAPI, client_type: str, case: SaveCase
) -> None:
    if "query-relationship-input" in case.expected_trackers:
        httpx_mock.add_response(method="POST", json=_server_answer(takes_objects=False), match_headers=QUESTION_TRACKER)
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
    assert [request.headers["X-Infrahub-Tracker"] for request in requests] == case.expected_trackers
    mutation = json.loads(requests[-1].content)["query"]
    assert case.expected_in_query in mutation
    assert case.expected_not_in_query not in mutation


CREATE_TRACKER = {"X-Infrahub-Tracker": "mutation-builtinlocation-create"}
QUESTION_TRACKER = {"X-Infrahub-Tracker": "query-relationship-input"}
CREATED = {"data": {"BuiltinLocationCreate": {"ok": True, "object": {"id": "llllllll"}}}}
# A server refuses a document when it validates it, before it runs it, so these errors have no path.
DOCUMENT_REFUSED = {"errors": [{"message": "Field 'id' is not defined by type 'RelationshipOneInput'."}]}


def _server_answer(takes_objects: bool) -> dict[str, Any]:
    members_kind = "INPUT_OBJECT" if takes_objects else "LIST"
    return {"data": {"relationship_input": {"inputFields": [{"name": "members", "type": {"kind": members_kind}}]}}}


@pytest.mark.parametrize("client_type", client_types)
async def test_first_save_asks_the_server_before_it_sends_a_relationship(
    httpx_mock: HTTPXMock, clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    httpx_mock.add_response(method="POST", json=_server_answer(takes_objects=True), match_headers=QUESTION_TRACKER)
    httpx_mock.add_response(method="POST", json=CREATED, match_headers=CREATE_TRACKER)
    httpx_mock.add_response(method="POST", json=CREATED, match_headers=CREATE_TRACKER)

    for _ in range(2):
        node = _build_location(clients, client_type, location_schema, {**LOCATION, "primary_tag": {"id": "p1"}})
        if isinstance(node, InfrahubNode):
            await node.save()
        else:
            node.save()

    requests = httpx_mock.get_requests()
    # The client keeps the answer, so the second node sends no question.
    assert [request.headers["X-Infrahub-Tracker"] for request in requests] == [
        "query-relationship-input",
        "mutation-builtinlocation-create",
        "mutation-builtinlocation-create",
    ]
    for request in requests[1:]:
        assert (
            'primary_tag: {\n                peer: {\n                    id: "p1"'
            in json.loads(request.content)["query"]
        )


@dataclass
class ClearedPeerCase:
    name: str
    takes_objects: bool
    expected_input: str


CLEARED_PEER_CASES = [
    ClearedPeerCase(
        name="server-takes-objects", takes_objects=True, expected_input="primary_tag: {\n                peer: null"
    ),
    ClearedPeerCase(name="server-takes-lists", takes_objects=False, expected_input="primary_tag: null"),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in CLEARED_PEER_CASES])
@pytest.mark.parametrize("client_type", client_types)
async def test_save_of_a_cleared_peer_asks_the_server_first(
    httpx_mock: HTTPXMock,
    clients: BothClients,
    location_schema: NodeSchemaAPI,
    client_type: str,
    case: ClearedPeerCase,
) -> None:
    httpx_mock.add_response(
        method="POST", json=_server_answer(takes_objects=case.takes_objects), match_headers=QUESTION_TRACKER
    )
    httpx_mock.add_response(
        method="POST",
        json={"data": {"BuiltinLocationUpdate": {"ok": True, "object": {"id": "llllllll"}}}},
        match_headers={"X-Infrahub-Tracker": "mutation-builtinlocation-update"},
    )
    node = _build_location(
        clients,
        client_type,
        location_schema,
        {"id": "llllllll", **LOCATION, "primary_tag": {"node": {"id": "p1", "__typename": "BuiltinTag"}}},
    )
    node.primary_tag = None
    if isinstance(node, InfrahubNode):
        await node.save()
    else:
        node.save()

    requests = httpx_mock.get_requests()
    # A server that takes objects refuses a null relationship only when it runs the mutation, so the client asks first.
    assert [request.headers["X-Infrahub-Tracker"] for request in requests] == [
        "query-relationship-input",
        "mutation-builtinlocation-update",
    ]
    assert case.expected_input in json.loads(requests[1].content)["query"]


@dataclass
class RefusedSaveCase:
    name: str
    server_answer: dict[str, Any]
    error: dict[str, Any] | None
    expected_trackers: list[str]


REFUSED_SAVE_CASES = [
    RefusedSaveCase(
        name="error-while-the-mutation-runs",
        server_answer=_server_answer(takes_objects=False),
        error={"errors": [{"message": "An object already exist with this value", "path": ["BuiltinLocationCreate"]}]},
        expected_trackers=["query-relationship-input", "mutation-builtinlocation-create"],
    ),
    RefusedSaveCase(
        name="document-refused-by-a-server-that-takes-lists",
        server_answer=_server_answer(takes_objects=False),
        error=DOCUMENT_REFUSED,
        expected_trackers=["query-relationship-input", "mutation-builtinlocation-create"],
    ),
    RefusedSaveCase(
        name="document-refused-after-the-client-sent-objects",
        server_answer=_server_answer(takes_objects=True),
        error=DOCUMENT_REFUSED,
        expected_trackers=["query-relationship-input", "mutation-builtinlocation-create"],
    ),
    RefusedSaveCase(
        name="question-refused",
        server_answer={"errors": [{"message": "Introspection is not allowed"}]},
        error=None,
        expected_trackers=["query-relationship-input"],
    ),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in REFUSED_SAVE_CASES])
@pytest.mark.parametrize("client_type", client_types)
async def test_save_raises_an_unrelated_graphql_error(
    httpx_mock: HTTPXMock,
    clients: BothClients,
    location_schema: NodeSchemaAPI,
    client_type: str,
    case: RefusedSaveCase,
) -> None:
    httpx_mock.add_response(method="POST", json=case.server_answer, match_headers=QUESTION_TRACKER)
    if case.error is not None:
        httpx_mock.add_response(method="POST", json=case.error, match_headers=CREATE_TRACKER)

    node = _build_location(clients, client_type, location_schema, {**LOCATION, "primary_tag": {"id": "p1"}})
    with pytest.raises(GraphQLError) as exc_info:
        if isinstance(node, InfrahubNode):
            await node.save()
        else:
            node.save()

    assert exc_info.value.errors == (case.error or case.server_answer)["errors"]
    assert [request.headers["X-Infrahub-Tracker"] for request in httpx_mock.get_requests()] == case.expected_trackers


class _Pipe(BytesIO):
    """A stream that cannot go back to its start, like a pipe."""

    def seekable(self) -> bool:
        return False


FILE_CONTENT = b"Test file content"
FILE_SCHEMA: dict[str, Any] = {
    "name": "CircuitContract",
    "namespace": "Network",
    "inherit_from": ["CoreFileObject"],
    "attributes": [{"name": "file_name", "kind": "Text", "read_only": True, "optional": False}],
    "relationships": [{"name": "primary_tag", "peer": "BuiltinTag", "optional": True, "cardinality": "one"}],
}


@pytest.mark.parametrize("client_type", client_types)
async def test_save_of_a_stream_asks_the_server_first(
    httpx_mock: HTTPXMock, clients: BothClients, client_type: str
) -> None:
    httpx_mock.add_response(method="POST", json=_server_answer(takes_objects=True), match_headers=QUESTION_TRACKER)
    httpx_mock.add_response(
        method="POST",
        json={"data": {"NetworkCircuitContractCreate": {"ok": True, "object": {"id": "ffffffff"}}}},
        match_headers={"X-Infrahub-Tracker": "mutation-networkcircuitcontract-create"},
    )
    schema = NodeSchema(**FILE_SCHEMA).convert_api()
    data = {"primary_tag": {"id": "p1"}}

    if client_type == "standard":
        node = InfrahubNode(client=clients.standard, schema=schema, branch="main", data=data)
        node.upload_from_bytes(content=_Pipe(FILE_CONTENT), name="contract.pdf")
        await node.save()
    else:
        node_sync = InfrahubNodeSync(client=clients.sync, schema=schema, branch="main", data=data)
        node_sync.upload_from_bytes(content=_Pipe(FILE_CONTENT), name="contract.pdf")
        node_sync.save()

    requests = httpx_mock.get_requests()
    # The client cannot send the stream twice, so it asks before the mutation and sends the mutation once.
    assert [request.headers["X-Infrahub-Tracker"] for request in requests] == [
        "query-relationship-input",
        "mutation-networkcircuitcontract-create",
    ]
    assert b"peer: {" in requests[1].content
    assert FILE_CONTENT in requests[1].content
