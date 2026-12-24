from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal
from enum import Enum, IntEnum
from typing import TYPE_CHECKING, Any

import pytest

from infrahub_sdk.context import ContextAccount, RequestContext
from infrahub_sdk.exceptions import ValidationError
from infrahub_sdk.node import InfrahubNode, InfrahubNodeSync
from tests.helpers.only_data import resolve

if TYPE_CHECKING:
    from httpx import Request
    from pytest_httpx import HTTPXMock

    from infrahub_sdk.schema import NodeSchemaAPI
    from tests.unit.sdk.conftest import BothClients

pytestmark = pytest.mark.httpx_mock(can_send_already_matched_responses=True)

client_types = ["standard", "sync"]

LOCATION_ID = "17d9bd8d-8fc2-70b0-278a-179f425e25cb"
TAG_IDS = ["aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa", "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"]
ACCOUNT_ID = "cccccccc-cccc-cccc-cccc-cccccccccccc"
UNSAFE_NAME = 'JFK "1" \\ ${name}'


def _mutation(name: str, variables: str, arguments: list[str], fields: list[str]) -> str:
    lines = [f"mutation ({variables}) {{", f"    {name}("]
    lines.extend(f"        {argument}: ${argument}" for argument in arguments)
    lines.append("    ){")
    lines.extend(f"        {field}" for field in fields)
    lines.extend(["    }", "}"])
    return "\n" + "\n".join(lines) + "\n"


OBJECT_ID_FIELDS = ["ok", "object {", "    id", "}"]


def _payload(request: Request) -> dict[str, Any]:
    return json.loads(request.content)


def _new_node(
    clients: BothClients, schema: NodeSchemaAPI, client_type: str, data: dict[str, Any]
) -> InfrahubNode | InfrahubNodeSync:
    if client_type == "standard":
        return InfrahubNode(client=clients.standard, schema=schema, data=data)
    return InfrahubNodeSync(client=clients.sync, schema=schema, data=data)


@pytest.mark.parametrize("client_type", client_types)
async def test_create_sends_data_as_a_variable(
    httpx_mock: HTTPXMock, clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    httpx_mock.add_response(
        method="POST",
        json={"data": {"BuiltinLocationCreate": {"ok": True, "object": {"id": LOCATION_ID}}}},
        match_headers={"X-Infrahub-Tracker": "mutation-builtinlocation-create"},
    )
    location = _new_node(
        clients=clients,
        schema=location_schema,
        client_type=client_type,
        data={
            "name": {"value": UNSAFE_NAME, "is_protected": True},
            "description": {"value": "JFK Airport"},
            "type": {"value": "SITE"},
            "primary_tag": {"hfid": ["$red"]},
            "tags": TAG_IDS,
        },
    )

    await resolve(location.create())

    payload = _payload(httpx_mock.get_requests()[0])
    assert payload["query"] == _mutation(
        name="BuiltinLocationCreate",
        variables="$data: BuiltinLocationCreateInput!",
        arguments=["data"],
        fields=OBJECT_ID_FIELDS,
    )
    assert payload["variables"] == {
        "data": {
            "name": {"value": UNSAFE_NAME, "is_protected": True},
            "description": {"value": "JFK Airport"},
            "type": {"value": "SITE"},
            "primary_tag": {"hfid": ["$red"]},
            "tags": [{"id": TAG_IDS[0]}, {"id": TAG_IDS[1]}],
        }
    }
    assert location.id == LOCATION_ID


@pytest.mark.parametrize("client_type", client_types)
async def test_create_sends_the_same_mutation_text_for_every_node_of_a_kind(
    httpx_mock: HTTPXMock, clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    httpx_mock.add_response(
        method="POST",
        json={"data": {"BuiltinLocationCreate": {"ok": True, "object": {"id": LOCATION_ID}}}},
        match_headers={"X-Infrahub-Tracker": "mutation-builtinlocation-create"},
        is_reusable=True,
    )

    for name, tags in (("JFK1", []), (UNSAFE_NAME, TAG_IDS[:1]), ("$name", TAG_IDS)):
        location = _new_node(
            clients=clients,
            schema=location_schema,
            client_type=client_type,
            data={"name": {"value": name}, "type": {"value": "SITE"}, "tags": tags},
        )
        await resolve(location.create())

    payloads = [_payload(request) for request in httpx_mock.get_requests()]
    assert len({payload["query"] for payload in payloads}) == 1
    assert [payload["variables"]["data"]["name"] for payload in payloads] == [
        {"value": "JFK1"},
        {"value": UNSAFE_NAME},
        {"value": "$name"},
    ]


@pytest.mark.parametrize("client_type", client_types)
async def test_upsert_sends_data_as_a_variable(
    httpx_mock: HTTPXMock, clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    httpx_mock.add_response(
        method="POST",
        json={"data": {"BuiltinLocationUpsert": {"ok": True, "object": {"id": LOCATION_ID}}}},
        match_headers={"X-Infrahub-Tracker": "mutation-builtinlocation-upsert"},
    )
    location = _new_node(
        clients=clients,
        schema=location_schema,
        client_type=client_type,
        data={"name": {"value": "JFK1"}, "type": {"value": "SITE"}},
    )

    await resolve(location.create(allow_upsert=True))

    payload = _payload(httpx_mock.get_requests()[0])
    assert payload["query"] == _mutation(
        name="BuiltinLocationUpsert",
        variables="$data: BuiltinLocationUpsertInput!",
        arguments=["data"],
        fields=OBJECT_ID_FIELDS,
    )
    assert payload["variables"] == {"data": {"name": {"value": "JFK1"}, "type": {"value": "SITE"}}}


@pytest.mark.parametrize("client_type", client_types)
async def test_update_sends_data_as_a_variable(
    httpx_mock: HTTPXMock, clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    httpx_mock.add_response(
        method="POST",
        json={"data": {"BuiltinLocationUpdate": {"ok": True, "object": {"id": LOCATION_ID}}}},
        match_headers={"X-Infrahub-Tracker": "mutation-builtinlocation-update"},
    )
    location = _new_node(
        clients=clients,
        schema=location_schema,
        client_type=client_type,
        data={
            "id": LOCATION_ID,
            "name": {"value": "JFK1"},
            "description": {"value": "JFK Airport"},
            "type": {"value": "SITE"},
        },
    )
    location._get_attribute("name").value = UNSAFE_NAME

    await resolve(location.update())

    payload = _payload(httpx_mock.get_requests()[0])
    assert payload["query"] == _mutation(
        name="BuiltinLocationUpdate",
        variables="$data: BuiltinLocationUpdateInput!",
        arguments=["data"],
        fields=OBJECT_ID_FIELDS,
    )
    assert payload["variables"] == {"data": {"id": LOCATION_ID, "name": {"value": UNSAFE_NAME}}}


@pytest.mark.parametrize("client_type", client_types)
async def test_delete_sends_data_as_a_variable(
    httpx_mock: HTTPXMock, clients: BothClients, location_schema: NodeSchemaAPI, client_type: str
) -> None:
    httpx_mock.add_response(
        method="POST",
        json={"data": {"BuiltinLocationDelete": {"ok": True}}},
        match_headers={"X-Infrahub-Tracker": "mutation-builtinlocation-delete"},
    )
    location = _new_node(
        clients=clients,
        schema=location_schema,
        client_type=client_type,
        data={"id": LOCATION_ID, "name": {"value": "JFK1"}, "type": {"value": "SITE"}},
    )

    await resolve(location.delete())

    payload = _payload(httpx_mock.get_requests()[0])
    assert payload["query"] == _mutation(
        name="BuiltinLocationDelete", variables="$data: DeleteInput!", arguments=["data"], fields=["ok"]
    )
    assert payload["variables"] == {"data": {"id": LOCATION_ID}}


@dataclass
class ContextCase:
    name: str
    method_name: str
    mutation_name: str
    input_type: str
    node_data: dict[str, Any]
    expected_data: dict[str, Any]
    fields: list[str]
    kwargs: dict[str, Any] = field(default_factory=dict)


CONTEXT_CASES = [
    ContextCase(
        name="create",
        method_name="create",
        mutation_name="BuiltinLocationCreate",
        input_type="BuiltinLocationCreateInput!",
        node_data={"name": {"value": "JFK1"}, "type": {"value": "SITE"}},
        expected_data={"name": {"value": "JFK1"}, "type": {"value": "SITE"}},
        fields=OBJECT_ID_FIELDS,
    ),
    ContextCase(
        name="update",
        method_name="update",
        mutation_name="BuiltinLocationUpdate",
        input_type="BuiltinLocationUpdateInput!",
        node_data={"id": LOCATION_ID, "name": {"value": "JFK1"}, "type": {"value": "SITE"}},
        expected_data={"id": LOCATION_ID, "name": {"value": "JFK1"}, "type": {"value": "SITE"}},
        fields=OBJECT_ID_FIELDS,
        kwargs={"do_full_update": True},
    ),
    ContextCase(
        name="delete",
        method_name="delete",
        mutation_name="BuiltinLocationDelete",
        input_type="DeleteInput!",
        node_data={"id": LOCATION_ID, "name": {"value": "JFK1"}, "type": {"value": "SITE"}},
        expected_data={"id": LOCATION_ID},
        fields=["ok"],
    ),
]


@pytest.mark.parametrize("client_type", client_types)
@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in CONTEXT_CASES])
async def test_request_context_is_sent_as_a_variable(
    httpx_mock: HTTPXMock, clients: BothClients, location_schema: NodeSchemaAPI, client_type: str, case: ContextCase
) -> None:
    httpx_mock.add_response(
        method="POST", json={"data": {case.mutation_name: {"ok": True, "object": {"id": LOCATION_ID}}}}
    )
    location = _new_node(clients=clients, schema=location_schema, client_type=client_type, data=case.node_data)
    request_context = RequestContext(account=ContextAccount(id=ACCOUNT_ID))

    await resolve(getattr(location, case.method_name)(request_context=request_context, **case.kwargs))

    payload = _payload(httpx_mock.get_requests()[0])
    assert payload["query"] == _mutation(
        name=case.mutation_name,
        variables=f"$data: {case.input_type}, $context: ContextInput",
        arguments=["data", "context"],
        fields=case.fields,
    )
    assert payload["variables"] == {"data": case.expected_data, "context": {"account": {"id": ACCOUNT_ID}}}


@dataclass
class RelationshipCase:
    name: str
    method_name: str
    mutation_name: str
    tracker: str


RELATIONSHIP_CASES = [
    RelationshipCase(
        name="add",
        method_name="add_relationships",
        mutation_name="RelationshipAdd",
        tracker="mutation-builtinlocation-relationshipadd-tags",
    ),
    RelationshipCase(
        name="remove",
        method_name="remove_relationships",
        mutation_name="RelationshipRemove",
        tracker="mutation-builtinlocation-relationshipremove-tags",
    ),
]


@pytest.mark.parametrize("client_type", client_types)
@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in RELATIONSHIP_CASES])
async def test_relationship_mutation_sends_data_as_a_variable(
    httpx_mock: HTTPXMock,
    clients: BothClients,
    location_schema: NodeSchemaAPI,
    client_type: str,
    case: RelationshipCase,
) -> None:
    httpx_mock.add_response(
        method="POST",
        json={"data": {case.mutation_name: {"ok": True}}},
        match_headers={"X-Infrahub-Tracker": case.tracker},
    )
    location = _new_node(
        clients=clients,
        schema=location_schema,
        client_type=client_type,
        data={"id": LOCATION_ID, "name": {"value": "JFK1"}, "type": {"value": "SITE"}},
    )

    await resolve(getattr(location, case.method_name)(relation_to_update="tags", related_nodes=TAG_IDS))

    payload = _payload(httpx_mock.get_requests()[0])
    assert payload["query"] == _mutation(
        name=case.mutation_name, variables="$data: RelationshipNodesInput!", arguments=["data"], fields=["ok"]
    )
    assert payload["variables"] == {
        "data": {"id": LOCATION_ID, "name": "tags", "nodes": [{"id": TAG_IDS[0]}, {"id": TAG_IDS[1]}]}
    }


@pytest.mark.parametrize("client_type", client_types)
async def test_create_with_file_sends_data_as_a_variable(
    httpx_mock: HTTPXMock, clients: BothClients, file_object_schema: NodeSchemaAPI, client_type: str
) -> None:
    httpx_mock.add_response(
        method="POST",
        json={"data": {"NetworkCircuitContractCreate": {"ok": True, "object": {"id": LOCATION_ID}}}},
        match_headers={"X-Infrahub-Tracker": "mutation-networkcircuitcontract-create"},
    )
    contract = _new_node(
        clients=clients,
        schema=file_object_schema,
        client_type=client_type,
        data={"contract_start": "2026-01-01T00:00:00Z", "contract_end": "2027-01-01T00:00:00+00:00"},
    )
    contract.upload_from_bytes(content=b"file content", name="contract.pdf")

    await resolve(contract.create())

    body = httpx_mock.get_requests()[0].content.decode()
    operations = json.loads(body.split('name="operations"\r\n\r\n', maxsplit=1)[1].split("\r\n", maxsplit=1)[0])
    assert operations["query"] == _mutation(
        name="NetworkCircuitContractCreate",
        variables="$data: NetworkCircuitContractCreateInput!, $file: Upload!",
        arguments=["data", "file"],
        fields=OBJECT_ID_FIELDS,
    )
    assert operations["variables"] == {
        "data": {
            "contract_start": {"value": "2026-01-01T00:00:00Z"},
            "contract_end": {"value": "2027-01-01T00:00:00+00:00"},
        },
        "file": None,
    }


class Status(str, Enum):
    ACTIVE = "active"
    IN_PROGRESS = "in progress (50%)"


class VlanId(IntEnum):
    MANAGEMENT = 100


@pytest.mark.parametrize("client_type", client_types)
@pytest.mark.parametrize("status", [pytest.param(status, id=status.name) for status in Status])
async def test_enum_member_is_sent_as_its_value(
    httpx_mock: HTTPXMock, clients: BothClients, vlan_schema: NodeSchemaAPI, client_type: str, status: Status
) -> None:
    httpx_mock.add_response(
        method="POST", json={"data": {"InfraVLANCreate": {"ok": True, "object": {"id": LOCATION_ID}}}}
    )
    vlan = _new_node(
        clients=clients,
        schema=vlan_schema,
        client_type=client_type,
        data={"name": "red", "vlan_id": 100, "status": status},
    )

    await resolve(vlan.create())

    assert _payload(httpx_mock.get_requests()[0])["variables"] == {
        "data": {"name": {"value": "red"}, "vlan_id": {"value": 100}, "status": {"value": status.value}}
    }


@pytest.mark.parametrize("client_type", client_types)
async def test_value_of_an_unsupported_type_is_refused_before_the_request(
    httpx_mock: HTTPXMock, clients: BothClients, vlan_schema: NodeSchemaAPI, client_type: str
) -> None:
    vlan = _new_node(
        clients=clients, schema=vlan_schema, client_type=client_type, data={"name": b"red", "vlan_id": 100}
    )

    with pytest.raises(TypeError, match="A value of type 'bytes' cannot be sent to Infrahub"):
        await resolve(vlan.create())

    assert httpx_mock.get_requests() == []


@dataclass
class IntegerCase:
    name: str
    value: object
    sent: int | None = None


ACCEPTED_INTEGER_CASES = [
    IntegerCase(name="int", value=100, sent=100),
    IntegerCase(name="int-beyond-32-bits", value=4200000000, sent=4200000000),
    IntegerCase(name="whole-decimal", value=Decimal(100), sent=100),
    IntegerCase(name="int-enum", value=VlanId.MANAGEMENT, sent=100),
]

REFUSED_INTEGER_CASES = [
    IntegerCase(name="fractional-float", value=1.5),
    IntegerCase(name="whole-float", value=100.0),
    IntegerCase(name="string", value="100"),
    IntegerCase(name="bool", value=True),
    IntegerCase(name="fractional-decimal", value=Decimal("1.5")),
    IntegerCase(name="str-enum", value=Status.ACTIVE),
]


@pytest.mark.parametrize("client_type", client_types)
@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in ACCEPTED_INTEGER_CASES])
async def test_number_attribute_sends_an_integer(
    httpx_mock: HTTPXMock, clients: BothClients, vlan_schema: NodeSchemaAPI, client_type: str, case: IntegerCase
) -> None:
    httpx_mock.add_response(
        method="POST", json={"data": {"InfraVLANCreate": {"ok": True, "object": {"id": LOCATION_ID}}}}
    )
    vlan = _new_node(
        clients=clients, schema=vlan_schema, client_type=client_type, data={"name": "red", "vlan_id": case.value}
    )

    await resolve(vlan.create())

    assert _payload(httpx_mock.get_requests()[0])["variables"]["data"]["vlan_id"] == {"value": case.sent}


@pytest.mark.parametrize("client_type", client_types)
@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in REFUSED_INTEGER_CASES])
async def test_number_attribute_refuses_a_value_that_is_not_an_integer(
    httpx_mock: HTTPXMock, clients: BothClients, vlan_schema: NodeSchemaAPI, client_type: str, case: IntegerCase
) -> None:
    vlan = _new_node(
        clients=clients, schema=vlan_schema, client_type=client_type, data={"name": "red", "vlan_id": case.value}
    )

    with pytest.raises(ValidationError, match=r"vlan_id: .* is not an integer, which a Number attribute requires"):
        await resolve(vlan.create())

    assert httpx_mock.get_requests() == []
