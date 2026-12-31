from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pytest

from infrahub_sdk.exceptions import FeatureNotSupportedError
from infrahub_sdk.node import InfrahubNode, InfrahubNodeSync, MetadataNode, Ownership, RelationshipManagerBase
from infrahub_sdk.node.ownership import metadata_node_input

if TYPE_CHECKING:
    from pytest_httpx import HTTPXMock

    from infrahub_sdk.schema import NodeSchemaAPI
    from tests.unit.sdk.conftest import BothClients

client_types = ["standard", "sync"]

LOCATION = {"name": {"value": "JFK1"}, "type": {"value": "SITE"}}
GROUP = {"id": "g1"}
GROUP_BY_HFID = {"hfid": ["dc-emea"], "kind": "CoreAccountGroup"}
SOURCE = {"id": "s1"}
METADATA_NODE_QUERY = {"id": None, "hfid": None, "kind": None, "display_label": None, "is_deleted": None}
OWNERS_QUERY = {
    "ownership": {
        "state": None,
        "origin": None,
        "origin_node": METADATA_NODE_QUERY,
        "owners": METADATA_NODE_QUERY,
    },
    "sources": METADATA_NODE_QUERY,
}

CREATE_TRACKER = {"X-Infrahub-Tracker": "mutation-builtinlocation-create"}
UPSERT_TRACKER = {"X-Infrahub-Tracker": "mutation-builtinlocation-upsert"}
UPDATE_TRACKER = {"X-Infrahub-Tracker": "mutation-builtinlocation-update"}
QUESTION_TRACKER = {"X-Infrahub-Tracker": "query-relationship-input"}
TAKES_OBJECTS = {
    "data": {"relationship_input": {"inputFields": [{"name": "members", "type": {"kind": "INPUT_OBJECT"}}]}}
}


def _saved(mutation: str) -> dict[str, Any]:
    return {"data": {f"BuiltinLocation{mutation}": {"ok": True, "object": {"id": "llllllll"}}}}


def _build_location(
    clients: BothClients, client_type: str, schema: NodeSchemaAPI, data: dict[str, Any] | None
) -> InfrahubNode | InfrahubNodeSync:
    if client_type == "standard":
        return InfrahubNode(client=clients.standard, schema=schema, data=data)
    return InfrahubNodeSync(client=clients.sync, schema=schema, data=data)


def _existing_location() -> dict[str, Any]:
    return {
        "id": "llllllll",
        "__typename": "BuiltinLocation",
        "name": {"value": "JFK1"},
        "description": {"value": "Spare"},
        "type": {"value": "SITE"},
        "primary_tag": {"node": {"id": "p1", "__typename": "BuiltinTag"}},
        "tags": {"edges": [{"node": {"id": "t1", "__typename": "BuiltinTag"}}]},
    }


@dataclass
class CreateInputCase:
    name: str
    data: dict[str, Any]
    expected_list_input: dict[str, Any]
    expected_object_input: dict[str, Any]


CREATE_INPUT_CASES = [
    CreateInputCase(
        name="no-owners-given",
        data={**LOCATION, "tags": [{"id": "t1"}]},
        expected_list_input={**LOCATION, "tags": [{"id": "t1"}]},
        expected_object_input={**LOCATION, "tags": {"peers": [{"id": "t1"}]}},
    ),
    CreateInputCase(
        name="node-owners-and-sources",
        data={**LOCATION, "node_metadata": {"owners": ["g1", GROUP_BY_HFID], "sources": ["s1"]}},
        expected_list_input={**LOCATION, "node_metadata": {"owners": [GROUP, GROUP_BY_HFID], "sources": [SOURCE]}},
        expected_object_input={**LOCATION, "node_metadata": {"owners": [GROUP, GROUP_BY_HFID], "sources": [SOURCE]}},
    ),
    CreateInputCase(
        name="node-inherits",
        data={**LOCATION, "node_metadata": {"owners": None}},
        expected_list_input={**LOCATION, "node_metadata": {"owners": None}},
        expected_object_input={**LOCATION, "node_metadata": {"owners": None}},
    ),
    CreateInputCase(
        name="node-gives-owners-to-its-nodes",
        data={**LOCATION, "node_metadata": {"target_owners": ["g1"], "target_sources": None}},
        expected_list_input={**LOCATION, "node_metadata": {"target_owners": [GROUP], "target_sources": None}},
        expected_object_input={**LOCATION, "node_metadata": {"target_owners": [GROUP], "target_sources": None}},
    ),
    CreateInputCase(
        name="node-gives-owners-and-sources-to-fields-of-its-nodes",
        data={
            **LOCATION,
            "node_metadata": {
                "target_owners": ["g1"],
                "target_field_owners": [
                    {"field": "description", "owners": [GROUP_BY_HFID]},
                    {"field": "tags", "owners": None},
                ],
                "target_field_sources": [{"field": "description", "sources": ["s1"]}],
            },
        },
        expected_list_input={
            **LOCATION,
            "node_metadata": {
                "target_owners": [GROUP],
                "target_field_owners": [
                    {"field": "description", "owners": [GROUP_BY_HFID]},
                    {"field": "tags", "owners": None},
                ],
                "target_field_sources": [{"field": "description", "sources": [SOURCE]}],
            },
        },
        expected_object_input={
            **LOCATION,
            "node_metadata": {
                "target_owners": [GROUP],
                "target_field_owners": [
                    {"field": "description", "owners": [GROUP_BY_HFID]},
                    {"field": "tags", "owners": None},
                ],
                "target_field_sources": [{"field": "description", "sources": [SOURCE]}],
            },
        },
    ),
    CreateInputCase(
        name="attribute-owners-and-sources",
        data={**LOCATION, "description": {"value": "Spare", "owners": ["g1"], "sources": ["s1"]}},
        expected_list_input={**LOCATION, "description": {"value": "Spare", "owners": [GROUP], "sources": [SOURCE]}},
        expected_object_input={**LOCATION, "description": {"value": "Spare", "owners": [GROUP], "sources": [SOURCE]}},
    ),
    CreateInputCase(
        name="attribute-no-owner",
        data={**LOCATION, "description": {"value": "Spare", "owners": []}},
        expected_list_input={**LOCATION, "description": {"value": "Spare", "owners": []}},
        expected_object_input={**LOCATION, "description": {"value": "Spare", "owners": []}},
    ),
    CreateInputCase(
        name="attribute-inherits",
        data={**LOCATION, "description": {"value": "Spare", "owners": None}},
        expected_list_input={**LOCATION, "description": {"value": "Spare", "owners": None}},
        expected_object_input={**LOCATION, "description": {"value": "Spare", "owners": None}},
    ),
    CreateInputCase(
        name="cardinality-one-owners",
        data={**LOCATION, "primary_tag": {"peer": {"id": "p1"}, "owners": ["g1"]}},
        expected_list_input={
            **LOCATION,
            "primary_tag": {"id": "p1"},
        },
        expected_object_input={**LOCATION, "primary_tag": {"peer": {"id": "p1"}, "owners": [GROUP]}},
    ),
    CreateInputCase(
        name="cardinality-one-peer-given-as-id",
        data={**LOCATION, "primary_tag": {"peer": "p1", "owners": [], "sources": ["s1"]}},
        expected_list_input={
            **LOCATION,
            "primary_tag": {"id": "p1"},
        },
        expected_object_input={**LOCATION, "primary_tag": {"peer": {"id": "p1"}, "owners": [], "sources": [SOURCE]}},
    ),
    CreateInputCase(
        name="cardinality-one-owners-next-to-the-id-and-a-property",
        data={**LOCATION, "primary_tag": {"id": "p1", "is_protected": True, "owners": ["g1"]}},
        expected_list_input={**LOCATION, "primary_tag": {"id": "p1", "_relation__is_protected": True}},
        expected_object_input={
            **LOCATION,
            "primary_tag": {"peer": {"id": "p1", "_relation__is_protected": True}, "owners": [GROUP]},
        },
    ),
    CreateInputCase(
        name="cardinality-one-owners-without-peer",
        data={**LOCATION, "primary_tag": {"owners": None}},
        expected_list_input=LOCATION,
        expected_object_input={**LOCATION, "primary_tag": {"owners": None}},
    ),
    CreateInputCase(
        name="cardinality-many-owners-and-sources",
        data={**LOCATION, "tags": {"peers": [{"id": "t1"}, "t2"], "owners": [GROUP_BY_HFID], "sources": []}},
        expected_list_input={
            **LOCATION,
            "tags": [{"id": "t1"}, {"id": "t2"}],
        },
        expected_object_input={
            **LOCATION,
            "tags": {"peers": [{"id": "t1"}, {"id": "t2"}], "owners": [GROUP_BY_HFID], "sources": []},
        },
    ),
    CreateInputCase(
        name="cardinality-many-peers-only",
        data={**LOCATION, "tags": {"peers": [{"id": "t1"}]}},
        expected_list_input={**LOCATION, "tags": [{"id": "t1"}]},
        expected_object_input={**LOCATION, "tags": {"peers": [{"id": "t1"}]}},
    ),
    CreateInputCase(
        name="cardinality-many-owners-without-peers",
        data={**LOCATION, "tags": {"owners": []}},
        expected_list_input=LOCATION,
        expected_object_input={**LOCATION, "tags": {"owners": []}},
    ),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in CREATE_INPUT_CASES])
@pytest.mark.parametrize("client_type", client_types)
async def test_create_input_from_data(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str, case: CreateInputCase
) -> None:
    node = _build_location(clients, client_type, location_schema, deepcopy(case.data))

    data = node._generate_input_data()["data"]["data"]
    assert data == case.expected_list_input

    node._use_relationship_input_objects(data)
    assert data == case.expected_object_input


@pytest.mark.parametrize("client_type", client_types)
async def test_update_without_assignment_sends_no_owners(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    node = _build_location(clients, client_type, location_schema, _existing_location())
    node.description = "In use"

    data = node._generate_input_data(exclude_unmodified=True)["data"]["data"]
    node._use_relationship_input_objects(data)

    assert data == {"id": "llllllll", "description": {"value": "In use"}}


@dataclass
class UpdateInputCase:
    name: str
    field: str
    owners: list[Any] | None
    expected_object_input: dict[str, Any]


UPDATE_INPUT_CASES = [
    UpdateInputCase(
        name="attribute-owners", field="description", owners=["g1"], expected_object_input={"owners": [GROUP]}
    ),
    UpdateInputCase(name="attribute-no-owner", field="description", owners=[], expected_object_input={"owners": []}),
    UpdateInputCase(
        name="attribute-inherits", field="description", owners=None, expected_object_input={"owners": None}
    ),
    UpdateInputCase(
        name="cardinality-one-owners", field="primary_tag", owners=["g1"], expected_object_input={"owners": [GROUP]}
    ),
    UpdateInputCase(
        name="cardinality-one-no-owner", field="primary_tag", owners=[], expected_object_input={"owners": []}
    ),
    UpdateInputCase(
        name="cardinality-one-inherits", field="primary_tag", owners=None, expected_object_input={"owners": None}
    ),
    UpdateInputCase(
        name="cardinality-many-owners",
        field="tags",
        owners=[GROUP_BY_HFID],
        expected_object_input={"owners": [GROUP_BY_HFID]},
    ),
    UpdateInputCase(name="cardinality-many-no-owner", field="tags", owners=[], expected_object_input={"owners": []}),
    UpdateInputCase(
        name="cardinality-many-inherits", field="tags", owners=None, expected_object_input={"owners": None}
    ),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in UPDATE_INPUT_CASES])
@pytest.mark.parametrize("client_type", client_types)
async def test_update_sends_only_the_assigned_owners(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str, case: UpdateInputCase
) -> None:
    node = _build_location(clients, client_type, location_schema, _existing_location())
    getattr(node, case.field).set_owners(case.owners)

    data = node._generate_input_data(exclude_unmodified=True)["data"]["data"]
    node._use_relationship_input_objects(data)

    assert data == {"id": "llllllll", case.field: case.expected_object_input}


@pytest.mark.parametrize("client_type", client_types)
async def test_update_sends_assigned_sources(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    node = _build_location(clients, client_type, location_schema, _existing_location())
    node.description.set_sources(["s1"])
    node.primary_tag.set_sources([])
    node.tags.set_sources([{"id": "s1"}])

    data = node._generate_input_data(exclude_unmodified=True)["data"]["data"]
    node._use_relationship_input_objects(data)

    assert data == {
        "id": "llllllll",
        "description": {"sources": [SOURCE]},
        "primary_tag": {"sources": []},
        "tags": {"sources": [SOURCE]},
    }


@pytest.mark.parametrize("client_type", client_types)
async def test_set_owners_and_sources_of_the_node(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    node = _build_location(clients, client_type, location_schema, _existing_location())
    node.set_owners(["g1"])
    node.set_sources([])

    data = node._generate_input_data(exclude_unmodified=True)["data"]["data"]

    assert data == {"id": "llllllll", "node_metadata": {"owners": [GROUP], "sources": []}}

    node.set_owners(None)
    data = node._generate_input_data(exclude_unmodified=True)["data"]["data"]

    assert data == {"id": "llllllll", "node_metadata": {"owners": None, "sources": []}}


@pytest.mark.parametrize("client_type", client_types)
async def test_new_peer_keeps_the_assigned_owners(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    node = _build_location(clients, client_type, location_schema, _existing_location())
    node.primary_tag.set_owners(["g1"])
    node.primary_tag = "p2"

    data = node._generate_input_data(exclude_unmodified=True)["data"]["data"]
    node._use_relationship_input_objects(data)

    assert data == {"id": "llllllll", "primary_tag": {"peer": {"id": "p2"}, "owners": [GROUP]}}


@dataclass
class AssignedRelationshipCase:
    name: str
    value: dict[str, Any]
    expected_object_input: dict[str, Any]


ASSIGNED_RELATIONSHIP_CASES = [
    AssignedRelationshipCase(
        name="owners-without-peer-keep-the-peer",
        value={"owners": ["g1"]},
        expected_object_input={"owners": [GROUP]},
    ),
    AssignedRelationshipCase(
        name="sources-without-peer-keep-the-peer",
        value={"sources": ["s1"]},
        expected_object_input={"sources": [SOURCE]},
    ),
    AssignedRelationshipCase(
        name="null-peer-removes-the-peer",
        value={"peer": None, "owners": ["g1"]},
        expected_object_input={"peer": None, "owners": [GROUP]},
    ),
    AssignedRelationshipCase(
        name="new-peer-with-owners",
        value={"peer": "p2", "owners": ["g1"]},
        expected_object_input={"peer": {"id": "p2"}, "owners": [GROUP]},
    ),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in ASSIGNED_RELATIONSHIP_CASES])
@pytest.mark.parametrize("client_type", client_types)
async def test_relationship_object_assigned_to_a_cardinality_one_relationship(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str, case: AssignedRelationshipCase
) -> None:
    node = _build_location(clients, client_type, location_schema, _existing_location())
    node.primary_tag = deepcopy(case.value)

    data = node._generate_input_data(exclude_unmodified=True)["data"]["data"]
    node._use_relationship_input_objects(data)

    assert data == {"id": "llllllll", "primary_tag": case.expected_object_input}
    if "peer" not in case.value:
        assert node._relationship_cardinality_one_data["primary_tag"].id == "p1"


@pytest.mark.parametrize("client_type", client_types)
async def test_assigned_value_that_cannot_be_sent_is_refused(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    node = _build_location(clients, client_type, location_schema, _existing_location())

    with pytest.raises(ValueError, match="sources must be a list: use an empty list to give no source"):
        node.description.set_sources(None)  # type: ignore[ty:invalid-argument-type]  # the refused value
    with pytest.raises(TypeError, match="owners must be a list or None, not str"):
        node.tags.set_owners("g1")
    with pytest.raises(ValueError, match="A peer has no owners"):
        node._get_relationship_many(name="tags").peers[0].set_owners(["g1"])


@pytest.mark.parametrize(
    ("data", "message"),
    [
        pytest.param(
            {"primary_tag": {"peers": ["p1"], "owners": []}},
            "Use 'peer' instead of 'peers' to give this relationship its peer",
            id="peers-on-cardinality-one",
        ),
        pytest.param(
            {"tags": {"peer": "t1", "owners": []}},
            "Use 'peers' instead of 'peer' to give this relationship its peers",
            id="peer-on-cardinality-many",
        ),
        pytest.param(
            {"primary_tag": {"peer": "p1", "is_protected": True}},
            "Only owners and sources go next to 'peer', not is_protected",
            id="property-next-to-the-peer",
        ),
        pytest.param(
            {"tags": [{"id": "t1", "owners": ["g1"]}]},
            "A peer has no owners: give the owners to the relationship, next to its peers",
            id="owners-on-a-peer-of-cardinality-many",
        ),
    ],
)
@pytest.mark.parametrize("client_type", client_types)
async def test_relationship_data_that_would_lose_a_value_is_refused(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str, data: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _build_location(clients, client_type, location_schema, {**LOCATION, **data})


@dataclass
class MetadataNodeInputCase:
    name: str
    item: Any
    expected: dict[str, Any]


METADATA_NODE_INPUT_CASES = [
    MetadataNodeInputCase(name="id", item="g1", expected={"id": "g1"}),
    MetadataNodeInputCase(name="dict-with-id", item={"id": "g1", "display_label": "EMEA"}, expected={"id": "g1"}),
    MetadataNodeInputCase(name="dict-with-hfid", item=GROUP_BY_HFID, expected=GROUP_BY_HFID),
    MetadataNodeInputCase(
        name="dict-with-hfid-as-text",
        item={"hfid": "dc-emea", "kind": "CoreAccountGroup"},
        expected=GROUP_BY_HFID,
    ),
    MetadataNodeInputCase(
        name="owner-read-from-the-server",
        item=MetadataNode({"id": "g1", "hfid": ["dc-emea"], "kind": "CoreAccountGroup"}),
        expected={"id": "g1"},
    ),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in METADATA_NODE_INPUT_CASES])
def test_metadata_node_input(case: MetadataNodeInputCase) -> None:
    assert metadata_node_input(case.item) == case.expected


@pytest.mark.parametrize("item", [pytest.param("", id="empty-id"), pytest.param({"hfid": ["dc-emea"]}, id="no-kind")])
def test_metadata_node_input_refuses_a_reference_without_id_or_kind(item: str | dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="cannot be an owner or a source"):
        metadata_node_input(item)


@pytest.mark.parametrize("client_type", client_types)
async def test_node_as_owner(clients: BothClients, location_schema: NodeSchemaAPI, client_type: str) -> None:
    saved_owner = _build_location(clients, client_type, location_schema, _existing_location())
    new_owner = _build_location(clients, client_type, location_schema, deepcopy(LOCATION))
    node = _build_location(clients, client_type, location_schema, deepcopy(LOCATION))
    node.description.set_owners([saved_owner])

    data = node._generate_input_data()["data"]["data"]

    assert data["description"] == {"owners": [{"id": "llllllll"}]}
    with pytest.raises(ValueError, match="cannot be an owner or a source"):
        node.description.set_owners([new_owner])


@dataclass
class SaveCase:
    name: str
    allow_upsert: bool
    tracker: dict[str, str]
    mutation: str


SAVE_CASES = [
    SaveCase(name="create", allow_upsert=False, tracker=CREATE_TRACKER, mutation="Create"),
    SaveCase(name="upsert", allow_upsert=True, tracker=UPSERT_TRACKER, mutation="Upsert"),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in SAVE_CASES])
@pytest.mark.parametrize("client_type", client_types)
async def test_save_sends_the_owners_once(
    httpx_mock: HTTPXMock, clients: BothClients, location_schema: NodeSchemaAPI, client_type: str, case: SaveCase
) -> None:
    httpx_mock.add_response(method="POST", json=TAKES_OBJECTS, match_headers=QUESTION_TRACKER)
    httpx_mock.add_response(method="POST", json=_saved(case.mutation), match_headers=case.tracker)
    httpx_mock.add_response(method="POST", json=_saved("Update"), match_headers=UPDATE_TRACKER)
    node = _build_location(
        clients,
        client_type,
        location_schema,
        {
            **LOCATION,
            "description": {"value": "Spare", "owners": ["g1"]},
            "primary_tag": {"peer": "p1", "owners": []},
            "tags": {"peers": ["t1"], "owners": None, "sources": ["s1"]},
            "node_metadata": {"owners": ["g1"]},
        },
    )

    if isinstance(node, InfrahubNode):
        await node.save(allow_upsert=case.allow_upsert)
    else:
        node.save(allow_upsert=case.allow_upsert)

    mutation = json.loads(httpx_mock.get_requests(match_headers=case.tracker)[0].content)["query"]
    compact = "".join(mutation.split())
    assert 'description:{value:"Spare"owners:[{id:"g1"},]}' in compact
    assert 'primary_tag:{peer:{id:"p1"}owners:[]}' in compact
    assert 'tags:{peers:[{id:"t1"},]owners:nullsources:[{id:"s1"},]}' in compact
    assert 'node_metadata:{owners:[{id:"g1"},]}' in compact

    node.description = "In use"
    if isinstance(node, InfrahubNode):
        await node.save()
    else:
        node.save()

    update = json.loads(httpx_mock.get_requests(match_headers=UPDATE_TRACKER)[0].content)["query"]
    assert "owners" not in update
    assert "sources" not in update
    assert "node_metadata" not in update


@pytest.mark.parametrize("client_type", client_types)
@pytest.mark.parametrize(
    "given", [pytest.param({"owners": []}, id="owners"), pytest.param({"sources": []}, id="sources")]
)
async def test_owners_of_a_relationship_need_a_server_that_takes_relationship_objects(
    httpx_mock: HTTPXMock, clients: BothClients, location_schema: NodeSchemaAPI, client_type: str, given: dict[str, Any]
) -> None:
    takes_lists = {"data": {"relationship_input": {"inputFields": [{"name": "members", "type": {"kind": "LIST"}}]}}}
    httpx_mock.add_response(method="POST", json=takes_lists, match_headers=QUESTION_TRACKER)
    node = _build_location(clients, client_type, location_schema, {**LOCATION, "tags": deepcopy(given)})

    with pytest.raises(
        FeatureNotSupportedError,
        match="takes no owners and no sources on a relationship, so those of 'tags' of BuiltinLocation cannot be set",
    ):
        if isinstance(node, InfrahubNode):
            await node.save()
        else:
            node.save()


@pytest.mark.parametrize("client_type", client_types)
async def test_query_data_without_include_owners(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    node = _build_location(clients, client_type, location_schema, None)
    if isinstance(node, InfrahubNode):
        data = await node.generate_query_data(property=True, include_metadata=True)
    else:
        data = node.generate_query_data(property=True, include_metadata=True)

    assert "ownership" not in json.dumps(data)
    assert "sources" not in json.dumps(data)


@pytest.mark.parametrize("client_type", client_types)
async def test_query_data_with_include_owners(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    node = _build_location(clients, client_type, location_schema, None)
    if isinstance(node, InfrahubNode):
        data = await node.generate_query_data(include_owners=True)
    else:
        data = node.generate_query_data(include_owners=True)

    edges = data["BuiltinLocation"]["edges"]
    assert edges["node_metadata"] == OWNERS_QUERY
    assert edges["node"]["name"] == {"value": None, **OWNERS_QUERY}
    assert edges["node"]["primary_tag"] == {
        "node": {"id": None, "hfid": None, "display_label": None, "__typename": None},
        **OWNERS_QUERY,
    }
    # A cardinality-many relationship is in the query only when `include` names it.
    assert RelationshipManagerBase._generate_query_data(include_owners=True) == {
        "edges": {"node": {"id": None, "hfid": None, "display_label": None, "__typename": None}},
        **OWNERS_QUERY,
    }


@pytest.mark.parametrize("client_type", client_types)
async def test_query_data_with_include_owners_and_metadata(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    node = _build_location(clients, client_type, location_schema, None)
    if isinstance(node, InfrahubNode):
        data = await node.generate_query_data(include_owners=True, include_metadata=True)
    else:
        data = node.generate_query_data(include_owners=True, include_metadata=True)

    node_metadata = data["BuiltinLocation"]["edges"]["node_metadata"]
    assert set(node_metadata) == {"created_at", "created_by", "updated_at", "updated_by", "ownership", "sources"}


def _metadata_node(node_id: str, label: str, kind: str = "CoreAccountGroup") -> dict[str, Any]:
    return {"id": node_id, "hfid": [label], "kind": kind, "display_label": label, "is_deleted": False}


@pytest.mark.parametrize("client_type", client_types)
async def test_node_reads_owners_and_sources_from_a_response(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    emea = _metadata_node("g1", "dc-emea")
    pipeline = _metadata_node("s1", "pipeline", kind="CoreAccount")
    inherited = {
        "state": "INHERIT",
        "origin": "OBJECT",
        "origin_node": _metadata_node("llllllll", "JFK1", kind="BuiltinLocation"),
        "owners": [emea],
    }
    response = {
        "node_metadata": {
            "ownership": {"state": "OWNERS", "origin": "SELF", "origin_node": None, "owners": [emea]},
            "sources": [pipeline],
        },
        "node": {
            **_existing_location(),
            "description": {"value": "Spare", "ownership": inherited, "sources": []},
            "primary_tag": {
                "node": {"id": "p1", "__typename": "BuiltinTag"},
                "ownership": {"state": "NO_OWNER", "origin": None, "origin_node": None, "owners": []},
                "sources": [pipeline],
            },
            "tags": {
                "count": 1,
                "edges": [{"node": {"id": "t1", "__typename": "BuiltinTag"}}],
                "ownership": inherited,
                "sources": [],
            },
        },
    }
    node = _build_location(clients, client_type, location_schema, response)

    metadata = node.get_node_metadata()
    assert metadata is not None
    assert isinstance(metadata.ownership, Ownership)
    assert (metadata.ownership.state, metadata.ownership.origin) == ("OWNERS", "SELF")
    assert [owner.id for owner in metadata.ownership.owners] == ["g1"]
    assert metadata.sources is not None
    assert [(source.id, source.kind, source.is_deleted) for source in metadata.sources] == [
        ("s1", "CoreAccount", False)
    ]

    description = node.description.ownership
    assert description is not None
    assert (description.state, description.origin) == ("INHERIT", "OBJECT")
    assert description.origin_node is not None
    assert description.origin_node.id == "llllllll"
    assert [owner.display_label for owner in description.owners] == ["dc-emea"]
    assert node.description.sources == ()

    assert node.primary_tag.ownership is not None
    assert (node.primary_tag.ownership.state, node.primary_tag.ownership.owners) == ("NO_OWNER", ())
    assert [source.id for source in node.primary_tag.sources or ()] == ["s1"]
    assert node._get_relationship_one(name="primary_tag").id == "p1"

    assert node.tags.ownership is not None
    assert node.tags.ownership.state == "INHERIT"
    assert [owner.hfid for owner in node.tags.ownership.owners] == [["dc-emea"]]
    assert node.tags.sources == ()
    assert node._get_relationship_many(name="tags").peer_ids == ["t1"]

    # Owners and sources that were read are not sent back.
    data = node._generate_input_data(exclude_unmodified=True)["data"]["data"]
    node._use_relationship_input_objects(data)
    assert data == {"id": "llllllll"}

    # The owners belong to the relationship, so another peer does not remove them.
    node.primary_tag = {"peer": "p2", "sources": []}
    ownership = node.primary_tag.ownership
    assert ownership is not None
    assert (ownership.state, ownership.owners) == ("NO_OWNER", ())
    assert node.primary_tag.sources == ()


def _location_with_owners(state: str, owners: list[dict[str, Any]]) -> dict[str, Any]:
    owned = {"ownership": {"state": state, "origin": "SELF", "origin_node": None, "owners": owners}, "sources": []}
    location = _existing_location()
    return {
        "node_metadata": owned,
        "node": {**location, **{name: {**location[name], **owned} for name in ("description", "primary_tag", "tags")}},
    }


@dataclass
class GivenBackOwnersCase:
    name: str
    state: str
    owners: list[dict[str, Any]]
    expected: list[dict[str, Any]] | None


GIVEN_BACK_OWNERS_CASES = [
    GivenBackOwnersCase(name="own", state="OWNERS", owners=[_metadata_node("g1", "dc-emea")], expected=[GROUP]),
    GivenBackOwnersCase(name="no-owner", state="NO_OWNER", owners=[], expected=[]),
    GivenBackOwnersCase(name="inherited", state="INHERIT", owners=[_metadata_node("g1", "dc-emea")], expected=None),
    GivenBackOwnersCase(name="inherited-but-none-applies", state="INHERIT", owners=[], expected=None),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in GIVEN_BACK_OWNERS_CASES])
@pytest.mark.parametrize("client_type", client_types)
async def test_owners_given_back_as_they_were_read_keep_the_owner_state(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str, case: GivenBackOwnersCase
) -> None:
    node = _build_location(clients, client_type, location_schema, _location_with_owners(case.state, case.owners))
    metadata = node.get_node_metadata()
    assert metadata is not None
    assert metadata.ownership is not None

    node.set_owners(metadata.ownership.owners)
    for field in (node.description, node.primary_tag, node.tags):
        assert field.ownership is not None
        field.set_owners(field.ownership.owners)

    data = node._generate_input_data(exclude_unmodified=True)["data"]["data"]
    node._use_relationship_input_objects(data)
    assert data == {
        "id": "llllllll",
        "node_metadata": {"owners": case.expected},
        "description": {"owners": case.expected},
        "primary_tag": {"owners": case.expected},
        "tags": {"owners": case.expected},
    }


@pytest.mark.parametrize("client_type", client_types)
async def test_inherited_owner_becomes_an_own_owner_only_by_its_id(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    response = _location_with_owners("INHERIT", [_metadata_node("g1", "dc-emea")])
    node = _build_location(clients, client_type, location_schema, response)
    assert node.description.ownership is not None
    inherited = node.description.ownership.owners

    with pytest.raises(ValueError, match="is an inherited owner: give its ID to make it an own owner"):
        node.description.set_owners([*inherited, "g2"])
    with pytest.raises(ValueError, match="is an inherited owner: give its ID to make it an own owner"):
        node.set_owners(list(inherited))
    node.description.set_owners([*(owner.id for owner in inherited), "g2"])

    data = node._generate_input_data(exclude_unmodified=True)["data"]["data"]
    assert data == {"id": "llllllll", "description": {"owners": [GROUP, {"id": "g2"}]}}


@pytest.mark.parametrize("client_type", client_types)
async def test_values_read_after_a_set(clients: BothClients, location_schema: NodeSchemaAPI, client_type: str) -> None:
    response = _location_with_owners("OWNERS", [_metadata_node("g1", "dc-emea")])
    node = _build_location(clients, client_type, location_schema, response)
    metadata = node.get_node_metadata()
    assert metadata is not None

    # The server alone knows which owners apply next, so the old ones must not stay readable.
    for item, read in (
        (node, metadata),
        *((field, field) for field in (node.description, node.primary_tag, node.tags)),
    ):
        item.set_owners(["g2"])
        item.set_sources(["s1"])
        assert read.ownership is None
        assert [source.id for source in read.sources or ()] == ["s1"]


@pytest.mark.parametrize("client_type", client_types)
async def test_owners_and_sources_cannot_be_assigned(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    node = _build_location(clients, client_type, location_schema, _existing_location())

    for field in (node.description, node.primary_tag, node.tags):
        with pytest.raises(AttributeError, match=r"call 'set_owners\(\)' to set the owners"):
            field.owners = ["g1"]
        with pytest.raises(AttributeError, match=r"read 'ownership\.owners'"):
            _ = field.owners
        with pytest.raises(AttributeError, match="sources"):
            field.sources = ["s1"]  # type: ignore[ty:invalid-assignment]  # the refused assignment


@pytest.mark.parametrize("client_type", client_types)
async def test_response_without_ownership_sends_no_sources_back(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    pipeline = {"id": "s1", "hfid": ["pipeline"], "kind": "CoreAccount", "display_label": "pipeline"}
    response = {
        "node_metadata": {"ownership": None, "sources": [pipeline]},
        "node": {
            **_existing_location(),
            "description": {"value": "Spare", "ownership": None, "sources": [pipeline]},
            "primary_tag": {"node": {"id": "p1", "__typename": "BuiltinTag"}, "ownership": None, "sources": [pipeline]},
            "tags": {"count": 0, "edges": [], "ownership": None, "sources": [pipeline]},
        },
    }
    node = _build_location(clients, client_type, location_schema, response)

    metadata = node.get_node_metadata()
    assert metadata is not None
    assert metadata.ownership is None
    assert metadata.sources is not None
    for item in (node.description, node.primary_tag, node.tags):
        assert item.ownership is None
    for sources in (metadata.sources, node.description.sources, node.primary_tag.sources, node.tags.sources):
        assert [source.id for source in sources or ()] == ["s1"]

    data = node._generate_input_data(exclude_unmodified=True)["data"]["data"]
    assert data == {"id": "llllllll"}


@pytest.mark.parametrize("client_type", client_types)
async def test_sources_that_a_query_reads_alone_are_not_sent_back(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    sources = [{"display_label": "pipeline"}]
    response = {
        "node_metadata": {"sources": sources},
        "node": {
            **_existing_location(),
            "description": {"value": "Spare", "sources": sources},
            "primary_tag": {"node": {"id": "p1", "__typename": "BuiltinTag"}, "sources": sources},
            "tags": {"edges": [], "sources": sources},
        },
    }
    node: InfrahubNode | InfrahubNodeSync
    if client_type == "standard":
        node = await InfrahubNode.from_graphql(clients.standard, branch="main", data=response, schema=location_schema)
    else:
        node = InfrahubNodeSync.from_graphql(clients.sync, branch="main", data=response, schema=location_schema)

    metadata = node.get_node_metadata()
    assert metadata is not None
    assert metadata.sources is not None
    for read in (metadata.sources, node.description.sources, node.primary_tag.sources, node.tags.sources):
        assert [source.display_label for source in read or ()] == ["pipeline"]
    data = node._generate_input_data(exclude_unmodified=True)["data"]["data"]
    node._use_relationship_input_objects(data)
    assert data == {"id": "llllllll"}


@pytest.mark.parametrize("client_type", client_types)
async def test_ownership_next_to_owners_is_refused(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    data = {**LOCATION, "description": {"value": "Spare", "owners": ["g1"], "ownership": {"state": "OWNERS"}}}

    with pytest.raises(ValueError, match="Give 'owners' to set the owners"):
        _build_location(clients, client_type, location_schema, data)


@dataclass
class RefusedNodeMetadataCase:
    name: str
    node_metadata: dict[str, Any]
    error: type[Exception]
    match: str


REFUSED_NODE_METADATA_CASES = [
    RefusedNodeMetadataCase(
        name="owners-next-to-a-response-key",
        node_metadata={"owners": ["g1"], "created_at": "2026-12-30"},
        error=ValueError,
        match="node_metadata takes only owners, sources, target_field_owners, .*, not created_at",
    ),
    RefusedNodeMetadataCase(
        name="unknown-key-alone",
        node_metadata={"target_owner": ["g1"]},
        error=ValueError,
        match="node_metadata takes only .*, not target_owner$",
    ),
    RefusedNodeMetadataCase(
        name="field-owners-as-a-dict",
        node_metadata={"target_field_owners": {"description": ["g1"]}},
        error=TypeError,
        match="target_field_owners must be a list, not dict",
    ),
    RefusedNodeMetadataCase(
        name="field-entry-without-owners",
        node_metadata={"target_field_owners": [{"field": "description"}]},
        error=ValueError,
        match="Each entry of target_field_owners must be a dict with 'field' and 'owners'",
    ),
    RefusedNodeMetadataCase(
        name="field-entry-with-owners-in-place-of-sources",
        node_metadata={"target_field_sources": [{"field": "description", "owners": ["g1"]}]},
        error=ValueError,
        match="Each entry of target_field_sources must be a dict with 'field' and 'sources'",
    ),
]


@pytest.mark.parametrize("client_type", client_types)
@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in REFUSED_NODE_METADATA_CASES])
async def test_wrong_node_metadata_is_refused(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str, case: RefusedNodeMetadataCase
) -> None:
    data = {**LOCATION, "node_metadata": case.node_metadata}

    with pytest.raises(case.error, match=case.match):
        _build_location(clients, client_type, location_schema, data)


@pytest.mark.parametrize("client_type", client_types)
async def test_given_sources_that_a_query_reads_alone_are_not_sent_back(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    response = {
        "node_metadata": {
            "target_sources": [{"id": "s1"}],
            "target_field_sources": [{"field": "description", "sources": [{"id": "s1"}]}],
        },
        "node": _existing_location(),
    }
    node: InfrahubNode | InfrahubNodeSync
    if client_type == "standard":
        node = await InfrahubNode.from_graphql(clients.standard, branch="main", data=response, schema=location_schema)
    else:
        node = InfrahubNodeSync.from_graphql(clients.sync, branch="main", data=response, schema=location_schema)

    data = node._generate_input_data(exclude_unmodified=True)["data"]["data"]
    assert data == {"id": "llllllll"}


@pytest.mark.parametrize("client_type", client_types)
async def test_node_without_fetched_owners(
    clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    node = _build_location(clients, client_type, location_schema, _existing_location())

    assert node.get_node_metadata() is None
    assert node.description.ownership is None
    assert node.description.sources is None
    assert node.primary_tag.ownership is None
    assert node.tags.sources is None
