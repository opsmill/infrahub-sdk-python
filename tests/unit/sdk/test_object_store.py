import inspect
from dataclasses import dataclass

import httpx
import pytest
from pytest_httpx import HTTPXMock

from infrahub_sdk.exceptions import AuthenticationError
from infrahub_sdk.object_store import ObjectStore, ObjectStoreSync
from tests.unit.sdk.conftest import BothClients

async_methods = [method for method in dir(ObjectStore) if not method.startswith("_")]
sync_methods = [method for method in dir(ObjectStoreSync) if not method.startswith("_")]

client_types = ["standard", "sync"]

FILE_CONTENT_01 = """
    any content
    another content
    """


@pytest.fixture
async def mock_get_object_store_01(httpx_mock: HTTPXMock) -> HTTPXMock:
    httpx_mock.add_response(
        method="GET",
        text=FILE_CONTENT_01,
        match_headers={"X-Infrahub-Tracker": "object-store-get"},
    )
    return httpx_mock


@pytest.fixture
async def mock_upload_object_store_01(httpx_mock: HTTPXMock) -> HTTPXMock:
    payload = {"identifier": "xxxxxxxxxx", "checksum": "yyyyyyyyyyyyyy"}
    httpx_mock.add_response(
        method="POST",
        json=payload,
        match_headers={"X-Infrahub-Tracker": "object-store-upload"},
    )
    return httpx_mock


async def test_method_sanity() -> None:
    """Validate that there is at least one public method and that both clients look the same."""
    assert async_methods
    assert async_methods == sync_methods


@pytest.mark.parametrize("method", async_methods)
async def test_validate_method_signature(method: str) -> None:
    async_method = getattr(ObjectStore, method)
    sync_method = getattr(ObjectStoreSync, method)
    async_sig = inspect.signature(async_method)
    sync_sig = inspect.signature(sync_method)
    assert async_sig.parameters == sync_sig.parameters
    assert async_sig.return_annotation == sync_sig.return_annotation


@pytest.mark.parametrize("client_type", client_types)
async def test_object_store_get(client_type: str, clients: BothClients, mock_get_object_store_01: HTTPXMock) -> None:
    client = getattr(clients, client_type)

    if client_type == "standard":
        content = await client.object_store.get(identifier="aaaaaaaaa", tracker="object-store-get")
    else:
        content = client.object_store.get(identifier="aaaaaaaaa", tracker="object-store-get")

    assert content == FILE_CONTENT_01


@pytest.mark.parametrize("client_type", client_types)
async def test_object_store_upload(
    client_type: str, clients: BothClients, mock_upload_object_store_01: HTTPXMock
) -> None:
    client = getattr(clients, client_type)

    if client_type == "standard":
        response = await client.object_store.upload(content=FILE_CONTENT_01, tracker="object-store-upload")
    else:
        response = client.object_store.upload(content=FILE_CONTENT_01, tracker="object-store-upload")

    assert response == {"checksum": "yyyyyyyyyyyyyy", "identifier": "xxxxxxxxxx"}


@pytest.mark.parametrize("client_type", client_types)
async def test_object_store_get_raises_on_404(client_type: str, clients: BothClients, httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="GET",
        status_code=404,
        json={"data": None, "errors": [{"message": "Unable to find the node ...", "extensions": {"code": 404}}]},
    )
    client = getattr(clients, client_type)

    with pytest.raises(httpx.HTTPStatusError) as exc:
        if client_type == "standard":
            await client.object_store.get(identifier="nonexistent")
        else:
            client.object_store.get(identifier="nonexistent")
    assert exc.value.response.status_code == 404


@pytest.mark.parametrize("client_type", client_types)
@pytest.mark.parametrize("status_code", [401, 403])
async def test_object_store_get_raises_authentication_error(
    client_type: str, status_code: int, clients: BothClients, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        method="GET",
        status_code=status_code,
        json={"errors": [{"message": "forbidden"}, {"message": "and stay out"}]},
    )
    client = getattr(clients, client_type)

    with pytest.raises(AuthenticationError, match=r"forbidden \| and stay out") as exc_info:
        if client_type == "standard":
            await client.object_store.get(identifier="whatever")
        else:
            client.object_store.get(identifier="whatever")

    assert exc_info.value.http_status is None
    assert [error["message"] for error in exc_info.value.errors] == ["forbidden", "and stay out"]


@pytest.mark.parametrize("client_type", client_types)
@pytest.mark.parametrize("status_code", [401, 403])
async def test_object_store_upload_raises_authentication_error(
    client_type: str, status_code: int, clients: BothClients, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        method="POST",
        status_code=status_code,
        json={"errors": [{"message": "no write access", "extensions": {"code": "PERMISSION_DENIED"}}]},
    )
    client = getattr(clients, client_type)

    with pytest.raises(AuthenticationError, match="no write access") as exc_info:
        if client_type == "standard":
            await client.object_store.upload(content=FILE_CONTENT_01)
        else:
            client.object_store.upload(content=FILE_CONTENT_01)

    assert exc_info.value.code == "PERMISSION_DENIED"


@pytest.mark.parametrize("client_type", client_types)
@pytest.mark.parametrize("status_code", [401, 403])
async def test_object_store_get_file_raises_authentication_error(
    client_type: str, status_code: int, clients: BothClients, httpx_mock: HTTPXMock
) -> None:
    """The file lookups reach the same factory through their own request helper."""
    httpx_mock.add_response(
        method="GET",
        status_code=status_code,
        json={"errors": [{"message": "forbidden"}]},
    )
    client = getattr(clients, client_type)

    with pytest.raises(AuthenticationError, match="forbidden"):
        if client_type == "standard":
            await client.object_store.get_file_by_storage_id(storage_id="whatever")
        else:
            client.object_store.get_file_by_storage_id(storage_id="whatever")


@pytest.mark.parametrize("client_type", client_types)
async def test_object_store_upload_raises_on_500(client_type: str, clients: BothClients, httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="POST",
        status_code=500,
        json={"data": None, "errors": [{"message": "internal server error", "extensions": {"code": 500}}]},
    )
    client = getattr(clients, client_type)

    with pytest.raises(httpx.HTTPStatusError) as exc:
        if client_type == "standard":
            await client.object_store.upload(content="irrelevant")
        else:
            client.object_store.upload(content="irrelevant")
    assert exc.value.response.status_code == 500


@dataclass
class HFIDCase:
    name: str
    hfid: list[str]


HFID_CASES = [
    HFIDCase(name="ampersand", hfid=["a&b"]),
    HFIDCase(name="hash", hfid=["g#h"]),
    HFIDCase(name="plus", hfid=["p+q"]),
    HFIDCase(name="percent", hfid=["r%41"]),
    HFIDCase(name="equal", hfid=["a=b"]),
    HFIDCase(name="space", hfid=["p q"]),
    HFIDCase(name="slash", hfid=["Ethernet1/1"]),
    HFIDCase(name="accent", hfid=["Orléans"]),
    HFIDCase(name="several-values", hfid=["atl1-edge1", "R&D #1"]),
]


@pytest.mark.parametrize("client_type", client_types)
@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in HFID_CASES])
async def test_get_file_by_hfid_requests_the_given_hfid(
    client_type: str, case: HFIDCase, clients: BothClients, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(method="GET", text=FILE_CONTENT_01)

    if client_type == "standard":
        content = await clients.standard.object_store.get_file_by_hfid(kind="TestingFile", hfid=case.hfid)
    else:
        content = clients.sync.object_store.get_file_by_hfid(kind="TestingFile", hfid=case.hfid)

    assert content == FILE_CONTENT_01
    (request,) = httpx_mock.get_requests()
    assert request.url.path == "/api/storage/files/by-hfid/TestingFile"
    assert request.url.params.multi_items() == [("hfid", value) for value in case.hfid]


@dataclass
class IdentifierCase:
    name: str
    method: str
    argument: str
    path: str


IDENTIFIER_CASES = [
    IdentifierCase(name="object", method="get", argument="identifier", path="/api/storage/object"),
    IdentifierCase(
        name="storage-id",
        method="get_file_by_storage_id",
        argument="storage_id",
        path="/api/storage/files/by-storage-id",
    ),
    IdentifierCase(name="node-id", method="get_file_by_id", argument="node_id", path="/api/storage/files"),
]


@pytest.mark.parametrize("client_type", client_types)
@pytest.mark.parametrize("identifier", ["a#b", "a?b", "a%41", "a b"])
@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in IDENTIFIER_CASES])
async def test_object_store_requests_the_given_identifier(
    client_type: str, identifier: str, case: IdentifierCase, clients: BothClients, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(method="GET", text=FILE_CONTENT_01)
    method = getattr(getattr(clients, client_type).object_store, case.method)

    if client_type == "standard":
        await method(**{case.argument: identifier})
    else:
        method(**{case.argument: identifier})

    (request,) = httpx_mock.get_requests()
    assert request.url.path == f"{case.path}/{identifier}"
    assert not request.url.query


@pytest.mark.parametrize("client_type", client_types)
async def test_object_store_get_without_identifier_raises_http_error(
    client_type: str, clients: BothClients, httpx_mock: HTTPXMock
) -> None:
    """An artifact that Infrahub has not generated yet has no storage ID."""
    httpx_mock.add_response(method="GET", status_code=404)

    with pytest.raises(httpx.HTTPStatusError, match="404 Not Found"):
        if client_type == "standard":
            await clients.standard.object_store.get(identifier=None)  # type: ignore[arg-type]
        else:
            clients.sync.object_store.get(identifier=None)  # type: ignore[arg-type]
