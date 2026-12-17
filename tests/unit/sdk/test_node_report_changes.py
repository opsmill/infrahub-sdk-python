from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pytest
import ujson

from infrahub_sdk.exceptions import InvalidResponseError, UndefinedError
from infrahub_sdk.exceptions.base import graphql_default_message
from infrahub_sdk.node import (
    AffectedNode,
    Attribute,
    DeleteResult,
    InfrahubNode,
    InfrahubNodeSync,
    NodeMutationAction,
    SaveResult,
)

if TYPE_CHECKING:
    from pytest_httpx import HTTPXMock

    from infrahub_sdk.schema import NodeSchemaAPI

    from .conftest import BothClients

pytestmark = pytest.mark.httpx_mock(can_send_already_matched_responses=True)

TAG_ID = "18736cbd-5bbd-4f21-9e1b-3f2a7f0f7a11"
GROUP_ID = "2b0f1a8c-0c4b-4a59-9d2a-0f7a5e3c1d22"
GRAPHQL_URL = "http://mock/graphql/main"
CLIENT_TYPES = ["standard", "sync"]

CREATE_DOCUMENT = """
mutation {
    BuiltinTagCreate(
        data: {
            name: {
                value: "red"
            }
        }
    ){
        ok
        object {
            id
        }
    }
}
"""

CREATE_REPORT_DOCUMENT = """
mutation {
    BuiltinTagCreate(
        data: {
            name: {
                value: "red"
            }
        }
    ){
        ok
        object {
            id
        }
        action
        affected_nodes {
            id
            kind
            action
            display_label
            hfid
        }
    }
}
"""

UPSERT_DOCUMENT = """
mutation {
    BuiltinTagUpsert(
        data: {
            name: {
                value: "red"
            }
        }
    ){
        ok
        object {
            id
        }
    }
}
"""

UPDATE_DOCUMENT = f"""
mutation {{
    BuiltinTagUpdate(
        data: {{
            name: {{
                value: "blue"
            }}
            id: "{TAG_ID}"
        }}
    ){{
        ok
        object {{
            id
        }}
    }}
}}
"""

UPDATE_REPORT_DOCUMENT = f"""
mutation {{
    BuiltinTagUpdate(
        data: {{
            name: {{
                value: "blue"
            }}
            id: "{TAG_ID}"
        }}
    ){{
        ok
        object {{
            id
        }}
        action
        affected_nodes {{
            id
            kind
            action
            display_label
            hfid
        }}
    }}
}}
"""

DELETE_DOCUMENT = f"""
mutation {{
    BuiltinTagDelete(
        data: {{
            id: "{TAG_ID}"
        }}
    ){{
        ok
    }}
}}
"""

DELETE_REPORT_DOCUMENT = f"""
mutation {{
    BuiltinTagDelete(
        data: {{
            id: "{TAG_ID}"
        }}
    ){{
        ok
        affected_nodes {{
            id
            kind
            action
            display_label
            hfid
        }}
    }}
}}
"""


def _affected_tag(action: str, display_label: str) -> dict[str, Any]:
    return {"id": TAG_ID, "kind": "BuiltinTag", "action": action, "display_label": display_label, "hfid": None}


def _affected_group(action: str) -> dict[str, Any]:
    return {
        "id": GROUP_ID,
        "kind": "CoreStandardGroup",
        "action": action,
        "display_label": "colors",
        "hfid": ["colors"],
    }


@dataclass
class MutationCase:
    name: str
    method: str
    existing: bool
    mutation_name: str
    document: str
    report_document: str
    response: dict[str, Any]
    report_response: dict[str, Any]
    expected_result: SaveResult | DeleteResult


MUTATION_CASES = [
    MutationCase(
        name="save-new-node",
        method="save",
        existing=False,
        mutation_name="BuiltinTagCreate",
        document=CREATE_DOCUMENT,
        report_document=CREATE_REPORT_DOCUMENT,
        response={"ok": True, "object": {"id": TAG_ID}},
        report_response={
            "ok": True,
            "object": {"id": TAG_ID},
            "action": "CREATED",
            "affected_nodes": [_affected_tag(action="CREATED", display_label="red"), _affected_group(action="UPDATED")],
        },
        expected_result=SaveResult(
            outcome=NodeMutationAction.CREATED,
            affected_nodes=[
                AffectedNode(
                    id=TAG_ID, kind="BuiltinTag", action=NodeMutationAction.CREATED, display_label="red", hfid=None
                ),
                AffectedNode(
                    id=GROUP_ID,
                    kind="CoreStandardGroup",
                    action=NodeMutationAction.UPDATED,
                    display_label="colors",
                    hfid=["colors"],
                ),
            ],
        ),
    ),
    MutationCase(
        name="create",
        method="create",
        existing=False,
        mutation_name="BuiltinTagCreate",
        document=CREATE_DOCUMENT,
        report_document=CREATE_REPORT_DOCUMENT,
        response={"ok": True, "object": {"id": TAG_ID}},
        report_response={
            "ok": True,
            "object": {"id": TAG_ID},
            "action": "CREATED",
            "affected_nodes": [_affected_tag(action="CREATED", display_label="red")],
        },
        expected_result=SaveResult(
            outcome=NodeMutationAction.CREATED,
            affected_nodes=[
                AffectedNode(
                    id=TAG_ID, kind="BuiltinTag", action=NodeMutationAction.CREATED, display_label="red", hfid=None
                )
            ],
        ),
    ),
    MutationCase(
        name="save-existing-node",
        method="save",
        existing=True,
        mutation_name="BuiltinTagUpdate",
        document=UPDATE_DOCUMENT,
        report_document=UPDATE_REPORT_DOCUMENT,
        response={"ok": True, "object": {"id": TAG_ID}},
        report_response={
            "ok": True,
            "object": {"id": TAG_ID},
            "action": "UPDATED",
            "affected_nodes": [_affected_tag(action="UPDATED", display_label="blue")],
        },
        expected_result=SaveResult(
            outcome=NodeMutationAction.UPDATED,
            affected_nodes=[
                AffectedNode(
                    id=TAG_ID, kind="BuiltinTag", action=NodeMutationAction.UPDATED, display_label="blue", hfid=None
                )
            ],
        ),
    ),
    MutationCase(
        name="update-unchanged",
        method="update",
        existing=True,
        mutation_name="BuiltinTagUpdate",
        document=UPDATE_DOCUMENT,
        report_document=UPDATE_REPORT_DOCUMENT,
        response={"ok": True, "object": {"id": TAG_ID}},
        report_response={"ok": True, "object": {"id": TAG_ID}, "action": "UNCHANGED", "affected_nodes": []},
        expected_result=SaveResult(outcome=NodeMutationAction.UNCHANGED, affected_nodes=[]),
    ),
    MutationCase(
        name="delete",
        method="delete",
        existing=True,
        mutation_name="BuiltinTagDelete",
        document=DELETE_DOCUMENT,
        report_document=DELETE_REPORT_DOCUMENT,
        response={"ok": True},
        report_response={
            "ok": True,
            "affected_nodes": [_affected_tag(action="DELETED", display_label="red"), _affected_group(action="UPDATED")],
        },
        expected_result=DeleteResult(
            affected_nodes=[
                AffectedNode(
                    id=TAG_ID, kind="BuiltinTag", action=NodeMutationAction.DELETED, display_label="red", hfid=None
                ),
                AffectedNode(
                    id=GROUP_ID,
                    kind="CoreStandardGroup",
                    action=NodeMutationAction.UPDATED,
                    display_label="colors",
                    hfid=["colors"],
                ),
            ]
        ),
    ),
]


def _build_node(
    clients: BothClients, client_type: str, schema: NodeSchemaAPI, existing: bool
) -> InfrahubNode | InfrahubNodeSync:
    data: dict[str, Any] = {"id": TAG_ID, "name": {"value": "red"}} if existing else {"name": "red"}
    node: InfrahubNode | InfrahubNodeSync
    if client_type == "standard":
        node = InfrahubNode(client=clients.standard, schema=schema, data=data)
    else:
        node = InfrahubNodeSync(client=clients.sync, schema=schema, data=data)
    if existing:
        name = node.name
        assert isinstance(name, Attribute)
        name.value = "blue"
    return node


async def _call(node: InfrahubNode | InfrahubNodeSync, method: str, **kwargs: bool) -> SaveResult | DeleteResult | None:
    if isinstance(node, InfrahubNode):
        return await getattr(node, method)(**kwargs)
    return getattr(node, method)(**kwargs)


def _sent_documents(httpx_mock: HTTPXMock) -> list[str]:
    return [ujson.loads(request.content)["query"] for request in httpx_mock.get_requests()]


@pytest.mark.parametrize("client_type", CLIENT_TYPES)
@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in MUTATION_CASES])
async def test_mutation_without_report_changes_sends_unchanged_document(
    httpx_mock: HTTPXMock, clients: BothClients, tag_schema: NodeSchemaAPI, client_type: str, case: MutationCase
) -> None:
    httpx_mock.add_response(method="POST", url=GRAPHQL_URL, json={"data": {case.mutation_name: case.response}})
    node = _build_node(clients=clients, client_type=client_type, schema=tag_schema, existing=case.existing)

    result = await _call(node, case.method)

    assert result is None
    assert _sent_documents(httpx_mock) == [case.document]


@pytest.mark.parametrize("client_type", CLIENT_TYPES)
@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in MUTATION_CASES])
async def test_mutation_with_report_changes_returns_result(
    httpx_mock: HTTPXMock, clients: BothClients, tag_schema: NodeSchemaAPI, client_type: str, case: MutationCase
) -> None:
    httpx_mock.add_response(method="POST", url=GRAPHQL_URL, json={"data": {case.mutation_name: case.report_response}})
    node = _build_node(clients=clients, client_type=client_type, schema=tag_schema, existing=case.existing)

    result = await _call(node, case.method, report_changes=True)

    assert _sent_documents(httpx_mock) == [case.report_document]
    assert result == case.expected_result


@pytest.mark.parametrize("client_type", CLIENT_TYPES)
async def test_save_with_report_changes_updates_group_context_and_store(
    httpx_mock: HTTPXMock, clients: BothClients, tag_schema: NodeSchemaAPI, client_type: str
) -> None:
    create_case = MUTATION_CASES[0]
    httpx_mock.add_response(
        method="POST", url=GRAPHQL_URL, json={"data": {create_case.mutation_name: create_case.report_response}}
    )
    client = clients.standard if client_type == "standard" else clients.sync
    node = _build_node(clients=clients, client_type=client_type, schema=tag_schema, existing=False)

    result = await _call(node, "save", update_group_context=True, report_changes=True)

    assert result == create_case.expected_result
    assert client.group_context.related_node_ids == [TAG_ID]
    assert client.store.get(key=TAG_ID, kind="BuiltinTag") is node


@pytest.mark.parametrize("client_type", CLIENT_TYPES)
async def test_upsert_without_report_changes_sends_unchanged_document(
    httpx_mock: HTTPXMock, clients: BothClients, tag_schema: NodeSchemaAPI, client_type: str
) -> None:
    httpx_mock.add_response(
        method="POST", url=GRAPHQL_URL, json={"data": {"BuiltinTagUpsert": {"ok": True, "object": {"id": TAG_ID}}}}
    )
    node = _build_node(clients=clients, client_type=client_type, schema=tag_schema, existing=False)

    result = await _call(node, "save", allow_upsert=True)

    assert result is None
    assert _sent_documents(httpx_mock) == [UPSERT_DOCUMENT]


@pytest.mark.parametrize("client_type", CLIENT_TYPES)
async def test_save_with_invalid_report_raises_invalid_response_error(
    httpx_mock: HTTPXMock, clients: BothClients, tag_schema: NodeSchemaAPI, client_type: str
) -> None:
    httpx_mock.add_response(
        method="POST",
        url=GRAPHQL_URL,
        json={
            "data": {
                "BuiltinTagCreate": {
                    "ok": True,
                    "object": {"id": TAG_ID},
                    "action": "CREATED",
                    "affected_nodes": [_affected_tag(action="RENAMED", display_label="red")],
                }
            }
        },
    )
    client = clients.standard if client_type == "standard" else clients.sync
    node = _build_node(clients=clients, client_type=client_type, schema=tag_schema, existing=False)

    with pytest.raises(
        InvalidResponseError,
        match=r"^The mutation was applied on the server, but the report of what it changed is not valid, "
        r"so the node was not added to the client store: ",
    ):
        await _call(node, "save", update_group_context=True, report_changes=True)

    assert node.id == TAG_ID
    assert client.group_context.related_node_ids == []
    assert client.store.get(key=TAG_ID, kind="BuiltinTag", raise_when_missing=False) is None


def _validation_error(field: str, mutation_name: str, column: int) -> dict[str, Any]:
    return {
        "message": f"Cannot query field '{field}' on type '{mutation_name}'.",
        "locations": [{"line": 1, "column": column}],
        "extensions": {"code": "UNDEFINED_ERROR", "http_status": 500, "data": {}},
    }


@pytest.mark.parametrize("client_type", CLIENT_TYPES)
@pytest.mark.parametrize(
    "case", [pytest.param(tc, id=tc.name) for tc in MUTATION_CASES if tc.method in {"save", "delete"}]
)
async def test_report_changes_validation_error_raises_graphql_error(
    httpx_mock: HTTPXMock, clients: BothClients, tag_schema: NodeSchemaAPI, client_type: str, case: MutationCase
) -> None:
    if case.method == "delete":
        errors = [_validation_error(field="affected_nodes", mutation_name=case.mutation_name, column=86)]
    else:
        errors = [
            _validation_error(field="action", mutation_name=case.mutation_name, column=76),
            _validation_error(field="affected_nodes", mutation_name=case.mutation_name, column=83),
        ]
    httpx_mock.add_response(method="POST", url=GRAPHQL_URL, json={"data": None, "errors": errors})
    node = _build_node(clients=clients, client_type=client_type, schema=tag_schema, existing=case.existing)

    with pytest.raises(UndefinedError, match=r"Cannot query field") as exc_info:
        await _call(node, case.method, report_changes=True)

    assert exc_info.value.errors == errors
    assert exc_info.value.message == graphql_default_message(query=case.report_document, errors=errors)
    assert _sent_documents(httpx_mock) == [case.report_document]
