from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import anyio
import pytest

from infrahub_sdk import InfrahubClient
from infrahub_sdk.recorder import CountingRecorder, JSONRecorder

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_httpx import HTTPXMock

    from infrahub_sdk import InfrahubClientSync
    from tests.unit.sdk.conftest import BothClients


@dataclass(frozen=True)
class ClientCase:
    name: Literal["standard", "sync"]


@dataclass(frozen=True)
class GraphQLCase:
    name: str
    branch: str | None
    path: str


@pytest.fixture(
    params=[pytest.param(case, id=case.name) for case in (ClientCase(name="standard"), ClientCase(name="sync"))]
)
def recorder_client(clients: BothClients, request: pytest.FixtureRequest) -> InfrahubClient | InfrahubClientSync:
    case: ClientCase = request.param
    return clients.standard if case.name == "standard" else clients.sync


async def execute_query(client: InfrahubClient | InfrahubClientSync, branch: str | None = None) -> None:
    query = "query { __typename }"
    if isinstance(client, InfrahubClient):
        await client.execute_graphql(query=query, branch_name=branch)
    else:
        client.execute_graphql(query=query, branch_name=branch)


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(case, id=case.name)
        for case in (
            GraphQLCase(name="unbranched", branch=None, path="/graphql"),
            GraphQLCase(name="branched", branch="branch1", path="/graphql/branch1"),
            GraphQLCase(name="branch-with-slash", branch="feature/x", path="/graphql/feature%2Fx"),
        )
    ],
)
async def test_count_graphql_requests(
    recorder_client: InfrahubClient | InfrahubClientSync,
    httpx_mock: HTTPXMock,
    monkeypatch: pytest.MonkeyPatch,
    case: GraphQLCase,
) -> None:
    recorder = CountingRecorder()
    recorder_client.config.custom_recorder = recorder
    if case.branch is None:
        monkeypatch.setattr(recorder_client, "default_branch", "")
    httpx_mock.add_response(method="POST", url=f"http://mock{case.path}", json={"data": {"__typename": "Query"}})

    await execute_query(recorder_client, branch=case.branch)

    assert (recorder.http_requests, recorder.graphql_requests) == (1, 1)


async def test_count_schema_request(
    recorder_client: InfrahubClient | InfrahubClientSync, mock_schema_query_01: HTTPXMock
) -> None:
    recorder = CountingRecorder()
    recorder_client.config.custom_recorder = recorder

    if isinstance(recorder_client, InfrahubClient):
        await recorder_client.schema.all(branch="main")
    else:
        recorder_client.schema.all(branch="main")

    assert len(mock_schema_query_01.get_requests()) == 1
    assert (recorder.http_requests, recorder.graphql_requests) == (1, 0)


async def test_count_requests_from_clone(
    recorder_client: InfrahubClient | InfrahubClientSync, httpx_mock: HTTPXMock
) -> None:
    recorder = CountingRecorder()
    recorder_client.config.custom_recorder = recorder
    httpx_mock.add_response(method="POST", json={"data": {"__typename": "Query"}}, is_reusable=True)

    await execute_query(recorder_client)
    await execute_query(recorder_client.clone())

    assert (recorder.http_requests, recorder.graphql_requests) == (2, 2)


async def test_reset_request_counts(
    recorder_client: InfrahubClient | InfrahubClientSync, httpx_mock: HTTPXMock
) -> None:
    recorder = CountingRecorder()
    recorder_client.config.custom_recorder = recorder
    httpx_mock.add_response(method="POST", json={"data": {"__typename": "Query"}})

    assert (recorder.http_requests, recorder.graphql_requests) == (0, 0)
    await execute_query(recorder_client)
    assert (recorder.http_requests, recorder.graphql_requests) == (1, 1)

    recorder.reset()

    assert (recorder.http_requests, recorder.graphql_requests) == (0, 0)


async def test_record_responses_with_json_recorder(
    recorder_client: InfrahubClient | InfrahubClientSync, httpx_mock: HTTPXMock, tmp_path: Path
) -> None:
    recorder = CountingRecorder(inner=JSONRecorder(directory=str(tmp_path), host="recorded/prefix"))
    recorder_client.config.custom_recorder = recorder
    httpx_mock.add_response(method="POST", json={"data": {"__typename": "Query"}}, is_reusable=True)
    recording_directory = anyio.Path(tmp_path)

    await execute_query(recorder_client)
    assert len([path async for path in recording_directory.glob("*.json")]) == 1
    await execute_query(recorder_client, branch="branch1")

    assert len([path async for path in recording_directory.glob("*.json")]) == 2
    assert (recorder.http_requests, recorder.graphql_requests) == (2, 2)
