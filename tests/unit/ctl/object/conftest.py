"""Fixtures for the ``infrahubctl object`` tests that run a command against mocked HTTP responses."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from pytest_httpx import HTTPXMock

DEVICE_ID = "18a5c4a1-0c5e-4f0c-8a55-2f2f7b8e1c01"

DEVICE_SCHEMA: dict[str, Any] = {
    "main": "a1b2c3",
    "nodes": [
        {
            "name": "Site",
            "namespace": "Demo",
            "human_friendly_id": ["name__value"],
            "attributes": [{"name": "name", "kind": "Text", "unique": True}],
        },
        {
            "name": "Device",
            "namespace": "Demo",
            "human_friendly_id": ["name__value"],
            "attributes": [
                {"name": "name", "kind": "Text", "unique": True},
                {"name": "serial", "kind": "Text", "optional": True},
            ],
            "relationships": [
                {"name": "site", "peer": "DemoSite", "cardinality": "one", "optional": False},
                {"name": "backup_site", "peer": "DemoSite", "cardinality": "one", "optional": True},
                {"name": "spare_site", "peer": "DemoSite", "cardinality": "one", "optional": True},
                {"name": "tags", "peer": "BuiltinTag", "cardinality": "many", "kind": "Attribute", "optional": True},
            ],
        },
    ],
}


def sent_mutations(httpx_mock: HTTPXMock) -> list[str]:
    """Return the mutations that the command sent, each on one line."""
    queries = [json.loads(request.content)["query"] for request in httpx_mock.get_requests(method="POST")]
    return [" ".join(query.split()) for query in queries if query.lstrip().startswith("mutation")]


def _peer(name: str, kind: str) -> dict[str, Any]:
    return {"node": {"id": f"id-{name}", "hfid": [name], "display_label": name, "__typename": kind}}


@pytest.fixture
def mock_device_schema(httpx_mock: HTTPXMock) -> HTTPXMock:
    httpx_mock.add_response(method="GET", url="http://mock/api/schema?branch=main", json=DEVICE_SCHEMA)
    return httpx_mock


@pytest.fixture
def mock_device(mock_device_schema: HTTPXMock) -> HTTPXMock:
    """A ``DemoDevice`` with a peer in every relationship except ``spare_site``."""
    device = {
        "id": DEVICE_ID,
        "hfid": ["device1"],
        "display_label": "device1",
        "__typename": "DemoDevice",
        "name": {"value": "device1"},
        "serial": {"value": "A1"},
        "site": _peer(name="site1", kind="DemoSite"),
        "backup_site": _peer(name="site2", kind="DemoSite"),
        "spare_site": {"node": None},
        "tags": {"count": 1, "edges": [_peer(name="red", kind="BuiltinTag")]},
    }
    mock_device_schema.add_response(
        method="POST",
        url="http://mock/graphql/main",
        json={"data": {"DemoDevice": {"count": 1, "edges": [{"node": device}]}}},
    )
    return mock_device_schema
