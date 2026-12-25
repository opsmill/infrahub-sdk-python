from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from infrahub_sdk import Config, InfrahubClient
from infrahub_sdk.checks import InfrahubCheck

if TYPE_CHECKING:
    from pytest_httpx import HTTPXMock

pytestmark = pytest.mark.httpx_mock(can_send_already_matched_responses=True)


async def test_class_init(tmp_path: Path) -> None:
    class IFCheckNoQuery(InfrahubCheck):
        def validate(self, data: dict) -> None:
            pass

    class IFCheckWithName(InfrahubCheck):
        name = "my_check"
        query = "my_query"

        def validate(self, data: dict) -> None:
            pass

    class IFCheckNoName(InfrahubCheck):
        query = "my_query"

        def validate(self, data: dict) -> None:
            pass

    with pytest.raises(ValueError, match="A query must be provided"):
        check = IFCheckNoQuery()

    check = IFCheckWithName()
    assert check.name == "my_check"
    assert check.root_directory is not None

    check = IFCheckNoName()
    assert check.name == "IFCheckNoName"

    check = IFCheckWithName(root_directory=str(tmp_path))
    assert check.name == "my_check"
    assert check.root_directory == str(tmp_path)


async def test_async_init(client: InfrahubClient) -> None:
    class IFCheck(InfrahubCheck):
        query = "my_query"

    check = await IFCheck.init()
    assert isinstance(check.client, InfrahubClient)


async def test_validate_sync_async(mock_gql_query_my_query: HTTPXMock) -> None:
    class IFCheckAsync(InfrahubCheck):
        query = "my_query"

        async def validate(self, data: dict) -> None:
            self.log_error("Not valid")

    class IFCheckSync(InfrahubCheck):
        query = "my_query"

        def validate(self, data: dict) -> None:
            self.log_error("Not valid")

    check = await IFCheckAsync.init(branch="main")
    await check.run()

    assert check.passed is False

    check = await IFCheckSync.init(branch="main")
    await check.run()

    assert check.passed is False


async def test_branch_name_falls_back_to_configured_default_branch() -> None:
    """Without an explicit branch, the configured default branch wins over the local Git branch."""

    class IFCheck(InfrahubCheck):
        query = "my_query"

        def validate(self, data: dict) -> None: ...

    client = InfrahubClient(config=Config(address="http://mock", default_branch="test"))

    assert IFCheck(client=client).branch_name == "test"
    assert IFCheck(client=client, branch="explicit").branch_name == "explicit"


async def test_branch_name_falls_back_to_git_branch_without_a_client(monkeypatch: pytest.MonkeyPatch) -> None:
    class IFCheck(InfrahubCheck):
        query = "my_query"

        def validate(self, data: dict) -> None: ...

    monkeypatch.setattr("infrahub_sdk.checks.get_branch", lambda **_: "my-git-branch")
    assert IFCheck().branch_name == "my-git-branch"


async def test_git_branch_is_read_from_the_root_directory(monkeypatch: pytest.MonkeyPatch) -> None:
    """With `default_branch_from_git`, the Git branch comes from the check's own repository."""

    class IFCheck(InfrahubCheck):
        query = "my_query"

        def validate(self, data: dict) -> None: ...

    # The stub encodes the directory it was asked about, so the assertion pins which repository
    # the branch was resolved from.
    monkeypatch.setattr(
        "infrahub_sdk.config.get_branch",
        lambda branch=None, directory=".": branch or f"git:{directory}",
    )
    client = InfrahubClient(config=Config(address="http://mock", default_branch="test", default_branch_from_git=True))

    check = IFCheck(client=client, root_directory="/some/repository")

    assert check.branch_name == "git:/some/repository"


@dataclass
class CollectDataRequestCase:
    name: str
    check_instance: str | None
    expected_params: list[tuple[str, str]]


COLLECT_DATA_REQUEST_CASES = [
    CollectDataRequestCase(
        name="check_instance_set_registers_subscriber",
        check_instance="check-instance-id",
        expected_params=[("branch", "main"), ("update_group", "true"), ("subscribers", "check-instance-id")],
    ),
    CollectDataRequestCase(
        name="check_instance_unset_keeps_request_unchanged",
        check_instance=None,
        expected_params=[("branch", "main"), ("update_group", "false")],
    ),
]


@pytest.mark.parametrize("case", [pytest.param(case, id=case.name) for case in COLLECT_DATA_REQUEST_CASES])
async def test_collect_data_query_parameters(httpx_mock: HTTPXMock, case: CollectDataRequestCase) -> None:
    class IFCheck(InfrahubCheck):
        query = "my_query"

        def validate(self, data: dict) -> None: ...

    httpx_mock.add_response(method="POST", json={"data": {"mock": []}})
    client = InfrahubClient(config=Config(address="http://mock"))

    check = IFCheck(client=client, branch="main")
    check.check_instance = case.check_instance
    await check.collect_data()

    request = httpx_mock.get_requests()[0]
    assert request.url.path == "/api/query/my_query"
    assert request.url.params.multi_items() == case.expected_params


async def test_collect_data_registers_subscriber_for_check_with_fixed_init(httpx_mock: HTTPXMock) -> None:
    """A check whose `__init__` takes its own fixed parameters still accepts the check instance as an attribute."""

    class IFCheckFixedInit(InfrahubCheck):
        query = "my_query"

        def __init__(self, client: InfrahubClient) -> None:
            super().__init__(branch="main", client=client)

        def validate(self, data: dict) -> None: ...

    httpx_mock.add_response(method="POST", json={"data": {"mock": []}})
    client = InfrahubClient(config=Config(address="http://mock"))

    check = IFCheckFixedInit(client=client)
    check.check_instance = "check-instance-id"
    await check.collect_data()

    request = httpx_mock.get_requests()[0]
    assert request.url.params.multi_items() == [
        ("branch", "main"),
        ("update_group", "true"),
        ("subscribers", "check-instance-id"),
    ]
