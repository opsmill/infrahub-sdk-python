from __future__ import annotations

import inspect
import json
import pickle  # noqa: S403 - round-tripping our own exception, no untrusted data involved
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from infrahub_sdk import query_groups
from infrahub_sdk.exceptions import (
    BranchNotFoundError,
    GraphQLError,
    MergeInProgressError,
    NodeNotFoundError,
    RateLimitError,
    SchemaNotFoundError,
    ServerNotReachableError,
    ServerNotResponsiveError,
    TrackingGroupCleanupError,
    URLNotFoundError,
    graphql_error_from_response,
)
from infrahub_sdk.query_groups import (
    InfrahubGroupContext,
    InfrahubGroupContextBase,
    InfrahubGroupContextSync,
    ReapResult,
)
from tests.helpers.fixtures import read_fixture
from tests.helpers.schemas import mandatory, node_schema, node_schemas

if TYPE_CHECKING:
    from pytest_httpx import HTTPXMock

    from infrahub_sdk.schema import NodeSchemaAPI
    from tests.unit.sdk.conftest import BothClients

async_methods = [method for method in dir(InfrahubGroupContext) if not method.startswith("_")]
sync_methods = [method for method in dir(InfrahubGroupContextSync) if not method.startswith("_")]

client_types = ["standard", "sync"]

GROUP_ID = "gggggggg-gggg-gggg-gggg-gggggggggggg"
TAG_ID = "tttttttt-tttt-tttt-tttt-tttttttttttt"
SECOND_TAG_ID = "uuuuuuuu-uuuu-uuuu-uuuu-uuuuuuuuuuuu"
THIRD_TAG_ID = "vvvvvvvv-vvvv-vvvv-vvvv-vvvvvvvvvvvv"
IDENTIFIER = "unit-tracking"

MANDATORY_RELATIONSHIP_ERROR = (
    "Cannot delete TestingPerson 'pppp'. It is linked to mandatory relationship owner on node TestingCat 'cccc'"
)
MISSING_NODE_ERROR = "Unable to find the node BuiltinTag/tttt in the database."
DELETE_QUERY = 'mutation BuiltinTagDelete { BuiltinTagDelete(data: {id: "tttt"}) { ok } }'


async def test_method_sanity() -> None:
    """Validate that there is at least one public method and that both clients look the same."""
    assert async_methods
    assert async_methods == sync_methods


@pytest.mark.parametrize("method", async_methods)
async def test_validate_method_signature(
    method: str,
    replace_sync_return_annotation: Callable[[str], str],
    replace_async_return_annotation: Callable[[str], str],
) -> None:
    async_method = getattr(InfrahubGroupContext, method)
    sync_method = getattr(InfrahubGroupContextSync, method)
    async_sig = inspect.signature(async_method)
    sync_sig = inspect.signature(sync_method)
    assert async_sig.parameters == sync_sig.parameters
    assert async_sig.return_annotation == replace_sync_return_annotation(sync_sig.return_annotation)
    assert replace_async_return_annotation(async_sig.return_annotation) == sync_sig.return_annotation


def test_set_properties() -> None:
    context = InfrahubGroupContextBase()
    context.set_properties(identifier="MYID")
    assert context.identifier == "MYID"

    context = InfrahubGroupContextBase()
    context.set_properties(identifier="MYID", params={"one": 1, "two": "two"}, delete_unused_nodes=True)
    assert context.identifier == "MYID"
    assert context.params == {"one": 1, "two": "two"}
    assert context.delete_unused_nodes is True


def test_get_params_as_str() -> None:
    context = InfrahubGroupContextBase()
    context.set_properties(identifier="MYID", params={"one": 1, "two": "two"})
    assert context._get_params_as_str() == "one: 1, two: two"

    context = InfrahubGroupContextBase()
    context.set_properties(identifier="MYID")
    assert not context._get_params_as_str()


def test_generate_group_name() -> None:
    context = InfrahubGroupContextBase()
    context.set_properties(identifier="MYID")
    assert context._generate_group_name() == "MYID"

    context = InfrahubGroupContextBase()
    context.set_properties(identifier="MYID", params={"one": 1, "two": "two"})
    assert context._generate_group_name() == "MYID-11aaec5206c3dca37cbbcaaabf121550"

    context = InfrahubGroupContextBase()
    context.set_properties(identifier="MYID", params={"one": 1, "two": "two"})
    assert context._generate_group_name(suffix="xxx") == "MYID-xxx-11aaec5206c3dca37cbbcaaabf121550"


def test_generate_group_description(std_group_schema: NodeSchemaAPI) -> None:
    context = InfrahubGroupContextBase()
    context.set_properties(identifier="MYID")
    assert not context._generate_group_description(schema=std_group_schema)

    context = InfrahubGroupContextBase()
    context.set_properties(identifier="MYID", params={"one": 1, "two": "two"})
    assert context._generate_group_description(schema=std_group_schema) == "one: 1, two: two"

    assert std_group_schema.attributes[1].name == "description"
    std_group_schema.attributes[1].max_length = 20
    context = InfrahubGroupContextBase()
    context.set_properties(identifier="MYID", params={"one": "xxxxxxxxxxx", "two": "yyyyyyyyyyy"})
    assert context._generate_group_description(schema=std_group_schema) == "one: xxxxxxxxxx..."


def test_get_members_combines_groups_and_nodes() -> None:
    context = InfrahubGroupContextBase()
    context.related_group_ids = ["group1"]
    context.related_node_ids = ["node1", "node2"]
    assert context._get_members() == ["group1", "node1", "node2"]


def test_set_unused_member_ids_diffs_against_the_previous_run() -> None:
    context = InfrahubGroupContextBase()
    context._set_unused_member_ids(previous_member_ids=["kept", "dropped"], members=["kept", "added"])
    assert context.unused_member_ids == ["dropped"]

    context._set_unused_member_ids(previous_member_ids=["gone1", "gone2"], members=[])
    assert sorted(context.unused_member_ids or []) == ["gone1", "gone2"]


def catalogue_error(code: str) -> GraphQLError:
    """The exception the GraphQL path raises for a catalogue code's recorded server response."""
    envelope = json.loads(read_fixture(file_name=f"{code}.json", fixture_subdir="error_catalogue/codes"))
    return graphql_error_from_response(errors=envelope["errors"], query=DELETE_QUERY)


def uncoded_error(message: str) -> GraphQLError:
    """What a server older than the error catalogue reports: a message and no extensions."""
    return graphql_error_from_response(errors=[{"message": message}], query=DELETE_QUERY)


def test_a_coded_missing_node_is_raised_as_node_not_found() -> None:
    """The reap's `except NodeNotFoundError` clause is what tolerates a cascade-deleted member."""
    assert isinstance(catalogue_error("node_not_found"), NodeNotFoundError)


@dataclass
class ReapFailureCase:
    name: str
    build: Callable[[], GraphQLError]
    about_the_member: bool


REAP_FAILURE_CASES = [
    ReapFailureCase(
        name="uncoded-refusal", build=lambda: uncoded_error(MANDATORY_RELATIONSHIP_ERROR), about_the_member=True
    ),
    ReapFailureCase(name="undefined-error", build=lambda: catalogue_error("undefined_error"), about_the_member=True),
    ReapFailureCase(
        name="permission-denied", build=lambda: catalogue_error("permission_denied"), about_the_member=True
    ),
    ReapFailureCase(
        name="schema-gone-for-the-members-kind",
        build=lambda: SchemaNotFoundError(identifier="TestingCat"),
        about_the_member=True,
    ),
    ReapFailureCase(name="token-expired", build=lambda: catalogue_error("token_expired"), about_the_member=False),
    ReapFailureCase(
        name="authentication-required", build=lambda: catalogue_error("authentication_required"), about_the_member=False
    ),
    ReapFailureCase(
        name="merge-in-progress", build=lambda: catalogue_error("merge_in_progress"), about_the_member=False
    ),
    ReapFailureCase(
        name="branch-not-found-on-server", build=lambda: catalogue_error("branch_not_found"), about_the_member=False
    ),
    ReapFailureCase(
        name="branch-not-found-in-the-sdk", build=lambda: BranchNotFoundError(identifier="gone"), about_the_member=False
    ),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in REAP_FAILURE_CASES])
def test_about_the_member(case: ReapFailureCase) -> None:
    """Only a failure about the member is recorded against it; one about the request stops the reap.

    The GraphQL path raises an expired token as a plain `GraphQLError`, so the class alone would file
    it as a refusal of every member in turn.
    """
    assert query_groups._about_the_member(case.build()) is case.about_the_member


@dataclass
class AlreadyDeletedCase:
    name: str
    build: Callable[[], GraphQLError]
    expected: bool


ALREADY_DELETED_CASES = [
    AlreadyDeletedCase(name="legacy-missing-node", build=lambda: uncoded_error(MISSING_NODE_ERROR), expected=True),
    AlreadyDeletedCase(
        name="legacy-refusal", build=lambda: uncoded_error(MANDATORY_RELATIONSHIP_ERROR), expected=False
    ),
    AlreadyDeletedCase(
        name="coded-failure-with-the-same-wording",
        build=lambda: graphql_error_from_response(
            errors=[{"message": MISSING_NODE_ERROR, "extensions": {"code": "UNDEFINED_ERROR"}}], query=DELETE_QUERY
        ),
        expected=False,
    ),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in ALREADY_DELETED_CASES])
def test_node_already_deleted(case: AlreadyDeletedCase) -> None:
    """The wording only stands in for the code on a server that predates the catalogue."""
    assert query_groups._node_already_deleted(case.build()) is case.expected


def test_failure_reason_of_a_described_code_names_it_without_the_query() -> None:
    reason = query_groups._failure_reason(catalogue_error("uniqueness_violation"))

    assert reason.startswith("UNIQUENESS_VIOLATION: ")
    assert DELETE_QUERY not in reason


def test_failure_reason_of_an_undescribed_failure_is_the_server_message_alone() -> None:
    assert query_groups._failure_reason(uncoded_error(MANDATORY_RELATIONSHIP_ERROR)) == MANDATORY_RELATIONSHIP_ERROR


def test_tracking_group_cleanup_error_survives_serialization() -> None:
    """The exception crosses a task-orchestrator boundary, which serializes failed runs."""
    failures = {TAG_ID: MANDATORY_RELATIONSHIP_ERROR}

    restored = pickle.loads(pickle.dumps(TrackingGroupCleanupError(failures=failures)))  # noqa: S301

    assert restored.failures == failures
    assert str(restored) == str(TrackingGroupCleanupError(failures=failures))


def _group_query_response(member_ids: list[str]) -> dict[str, Any]:
    return {
        "data": {
            "CoreStandardGroup": {
                "count": 1,
                "edges": [
                    {
                        "node": {
                            "id": GROUP_ID,
                            "display_label": IDENTIFIER,
                            "__typename": "CoreStandardGroup",
                            "name": {"value": IDENTIFIER, "is_default": False, "is_from_profile": False},
                            "description": {"value": None, "is_default": True, "is_from_profile": False},
                            "members": {
                                "count": len(member_ids),
                                "edges": [
                                    {"node": {"id": member_id, "display_label": member_id, "__typename": "BuiltinTag"}}
                                    for member_id in member_ids
                                ],
                            },
                        }
                    }
                ],
            }
        }
    }


NO_GROUP_RESPONSE: dict[str, Any] = {"data": {"CoreStandardGroup": {"count": 0, "edges": []}}}


async def _track_nothing(clients: BothClients, client_type: str, schema: dict) -> None:
    """Run a tracking block that saves no node, on whichever client is under test."""
    # The answer that the client keeps after it asks the server, so the upsert of the group comes without a question.
    clients.standard._relationship_input_object = False
    clients.sync._relationship_input_object = False
    if client_type == "standard":
        clients.standard.schema.set_cache(schema=schema, branch="main")
        async with clients.standard.start_tracking(identifier=IDENTIFIER, delete_unused_nodes=True):
            pass
        return

    clients.sync.schema.set_cache(schema=schema, branch="main")
    with clients.sync.start_tracking(identifier=IDENTIFIER, delete_unused_nodes=True):
        pass


@pytest.mark.parametrize("client_type", client_types)
async def test_zero_member_run_without_group_issues_no_mutation(
    clients: BothClients, client_type: str, schema_query_05_data: dict, httpx_mock: HTTPXMock
) -> None:
    """A run that tracked nothing and finds no group must not create an empty one."""
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=NO_GROUP_RESPONSE)

    await _track_nothing(clients=clients, client_type=client_type, schema=schema_query_05_data)

    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("client_type", client_types)
async def test_zero_member_run_with_empty_group_issues_no_mutation(
    clients: BothClients, client_type: str, schema_query_05_data: dict, httpx_mock: HTTPXMock
) -> None:
    """Repeated zero-member runs settle on the lookup alone once the group is empty."""
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=_group_query_response(member_ids=[]))

    await _track_nothing(clients=clients, client_type=client_type, schema=schema_query_05_data)

    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("client_type", client_types)
async def test_failed_reap_still_records_the_membership(
    clients: BothClients, client_type: str, schema_query_05_data: dict, httpx_mock: HTTPXMock
) -> None:
    """A transport failure mid-reap must not skip the upsert that keeps the unreached members."""
    httpx_mock.add_response(
        method="POST", url="http://mock/graphql/main", json=_group_query_response(member_ids=[TAG_ID, SECOND_TAG_ID])
    )
    httpx_mock.add_exception(httpx.ReadTimeout("read timed out"), method="POST", url="http://mock/graphql/main")
    httpx_mock.add_response(
        method="POST",
        url="http://mock/graphql/main",
        json={"data": {"CoreStandardGroupUpsert": {"ok": True, "object": {"id": GROUP_ID}}}},
    )

    # The failure is reported as itself, not blamed on the member it interrupted.
    with pytest.raises(ServerNotResponsiveError, match="Unable to read from"):
        await _track_nothing(clients=clients, client_type=client_type, schema=schema_query_05_data)

    requests = httpx_mock.get_requests()
    assert len(requests) == 3
    upsert = requests[-1].read().decode()
    # The member never reached stays in the group so a later run retries it.
    assert SECOND_TAG_ID in upsert
    # Without an answer the interrupted delete may have gone through; naming a node that no
    # longer exists would make the server reject the whole write.
    assert TAG_ID not in upsert


@pytest.mark.parametrize("client_type", client_types)
async def test_interrupted_reap_keeps_only_the_members_it_never_reached(
    clients: BothClients, client_type: str, schema_query_05_data: dict, httpx_mock: HTTPXMock
) -> None:
    """The deleted member and the interrupted one are dropped; the one never reached is kept."""
    httpx_mock.add_response(
        method="POST",
        url="http://mock/graphql/main",
        json=_group_query_response(member_ids=[TAG_ID, SECOND_TAG_ID, THIRD_TAG_ID]),
    )
    httpx_mock.add_response(
        method="POST", url="http://mock/graphql/main", json={"data": {"BuiltinTagDelete": {"ok": True}}}
    )
    httpx_mock.add_exception(httpx.ReadTimeout("read timed out"), method="POST", url="http://mock/graphql/main")
    httpx_mock.add_response(
        method="POST",
        url="http://mock/graphql/main",
        json={"data": {"CoreStandardGroupUpsert": {"ok": True, "object": {"id": GROUP_ID}}}},
    )

    with pytest.raises(ServerNotResponsiveError, match="Unable to read from"):
        await _track_nothing(clients=clients, client_type=client_type, schema=schema_query_05_data)

    upsert = httpx_mock.get_requests()[-1].read().decode()
    assert THIRD_TAG_ID in upsert
    assert SECOND_TAG_ID not in upsert
    assert TAG_ID not in upsert


def code_response(code: str) -> dict[str, Any]:
    return json.loads(read_fixture(file_name=f"{code}.json", fixture_subdir="error_catalogue/codes"))


UPSERT_RESPONSE: dict[str, Any] = {"data": {"CoreStandardGroupUpsert": {"ok": True, "object": {"id": GROUP_ID}}}}


@pytest.mark.parametrize("client_type", client_types)
async def test_cascade_deleted_member_is_dropped_without_a_failure(
    clients: BothClients, client_type: str, schema_query_05_data: dict, httpx_mock: HTTPXMock
) -> None:
    """A server-coded NODE_NOT_FOUND means another delete already took the member."""
    httpx_mock.add_response(
        method="POST", url="http://mock/graphql/main", json=_group_query_response(member_ids=[TAG_ID])
    )
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=code_response("node_not_found"))
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=UPSERT_RESPONSE)

    await _track_nothing(clients=clients, client_type=client_type, schema=schema_query_05_data)

    requests = httpx_mock.get_requests()
    assert len(requests) == 3
    assert TAG_ID not in requests[-1].read().decode()


@pytest.mark.parametrize("client_type", client_types)
async def test_locked_branch_stops_the_reap_instead_of_blaming_each_member(
    clients: BothClients, client_type: str, schema_query_05_data: dict, httpx_mock: HTTPXMock
) -> None:
    """A coded failure about the request is not recorded against the member it interrupted.

    Both members stay in the group: the server answered, so the interrupted delete removed nothing,
    and the second was never attempted. The failure surfaces as itself rather than as a cleanup
    error listing every member.
    """
    httpx_mock.add_response(
        method="POST", url="http://mock/graphql/main", json=_group_query_response(member_ids=[TAG_ID, SECOND_TAG_ID])
    )
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=code_response("merge_in_progress"))
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=UPSERT_RESPONSE)

    with pytest.raises(MergeInProgressError, match=r"^MERGE_IN_PROGRESS: "):
        await _track_nothing(clients=clients, client_type=client_type, schema=schema_query_05_data)

    requests = httpx_mock.get_requests()
    assert len(requests) == 3
    upsert = requests[-1].read().decode()
    assert TAG_ID in upsert
    assert SECOND_TAG_ID in upsert


@pytest.mark.parametrize("client_type", client_types)
async def test_failed_write_does_not_replace_the_error_that_stopped_the_reap(
    clients: BothClients, client_type: str, schema_query_05_data: dict, httpx_mock: HTTPXMock
) -> None:
    """The write after an interrupted reap usually fails too; the reap's own error is still raised."""
    httpx_mock.add_response(
        method="POST", url="http://mock/graphql/main", json=_group_query_response(member_ids=[TAG_ID])
    )
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=code_response("merge_in_progress"))
    httpx_mock.add_exception(httpx.ReadTimeout("read timed out"), method="POST", url="http://mock/graphql/main")

    with pytest.raises(MergeInProgressError, match=r"^MERGE_IN_PROGRESS: ") as exc_info:
        await _track_nothing(clients=clients, client_type=client_type, schema=schema_query_05_data)

    assert isinstance(exc_info.value.__cause__, ServerNotResponsiveError)


@dataclass
class InterruptionCase:
    name: str
    build: Callable[[], Exception]
    interrupted_member_kept: bool


INTERRUPTION_CASES = [
    InterruptionCase(
        name="coded-request-failure", build=lambda: catalogue_error("merge_in_progress"), interrupted_member_kept=True
    ),
    InterruptionCase(
        name="rate-limited",
        build=lambda: RateLimitError(url="http://mock/graphql/main", attempts=3),
        interrupted_member_kept=True,
    ),
    InterruptionCase(
        name="endpoint-not-found",
        build=lambda: URLNotFoundError(url="http://mock/graphql/main"),
        interrupted_member_kept=True,
    ),
    InterruptionCase(
        name="timeout",
        build=lambda: ServerNotResponsiveError(url="http://mock/graphql/main"),
        interrupted_member_kept=False,
    ),
    InterruptionCase(
        name="connection-lost",
        build=lambda: ServerNotReachableError(address="http://mock"),
        interrupted_member_kept=False,
    ),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in INTERRUPTION_CASES])
def test_interrupted_member_is_kept_only_when_the_server_rejected_the_delete(case: InterruptionCase) -> None:
    """A rejected delete removed nothing; without an answer the delete may have gone through."""
    result = ReapResult()
    candidates = [("BuiltinTag", TAG_ID), ("BuiltinTag", SECOND_TAG_ID)]

    stopped = query_groups._record_failure(result=result, exc=case.build(), candidates=candidates, position=0)

    assert stopped is True
    expected = [TAG_ID, SECOND_TAG_ID] if case.interrupted_member_kept else [SECOND_TAG_ID]
    assert result.unattempted == expected


def test_no_existing_group_leaves_nothing_to_reap_on_a_reused_context() -> None:
    """A context reused after an earlier lookup must not reap that lookup's members against this run."""
    context = InfrahubGroupContextBase()
    context.unused_member_ids = [TAG_ID]

    assert context._reconcile_with(existing_group=None, members=[]) == []
    assert context.unused_member_ids is None
    assert context.previous_members is None
    assert context._reap_candidates() == []


def test_reap_result_failure_prefers_the_error_that_stopped_the_reap() -> None:
    """A reap that was stopped raises its own error, even when members were refused before that."""
    interruption = ServerNotResponsiveError(url="http://mock/graphql/main")
    refusals = {"refused1": MANDATORY_RELATIONSHIP_ERROR}

    assert ReapResult(refused=refusals, error=interruption).failure() is interruption

    failure = ReapResult(refused=refusals).failure()
    assert isinstance(failure, TrackingGroupCleanupError)
    assert failure.failures == refusals

    assert ReapResult().failure() is None


def test_reap_result_failure_prefers_the_stopping_error_then_the_ordering_error() -> None:
    """The ordering failure is raised over refusals, but not over an error that stopped the reap."""
    interruption = ServerNotResponsiveError(url="http://mock/graphql/main")
    ordering_error = RecursionError("maximum recursion depth exceeded")
    refusals = {"refused1": MANDATORY_RELATIONSHIP_ERROR}

    assert ReapResult(refused=refusals, error=interruption, ordering_error=ordering_error).failure() is interruption
    assert ReapResult(refused=refusals, ordering_error=ordering_error).failure() is ordering_error
    assert ReapResult(refused=refusals, ordering_error=ordering_error).retained_member_ids == ["refused1"]


def test_reap_result_retains_refused_and_unattempted_members() -> None:
    result = ReapResult(refused={"refused1": MANDATORY_RELATIONSHIP_ERROR}, unattempted=["unattempted1"])
    assert result.retained_member_ids == ["refused1", "unattempted1"]
    assert ReapResult().retained_member_ids == []


TARGET_ID = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
DEPENDENT_ID = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
CHAIN_IDS = [
    "c1c1c1c1-c1c1-c1c1-c1c1-c1c1c1c1c1c1",
    "c2c2c2c2-c2c2-c2c2-c2c2-c2c2c2c2c2c2",
    "c3c3c3c3-c3c3-c3c3-c3c3-c3c3c3c3c3c3",
]


def _schema_with(base: dict, *nodes: dict[str, Any]) -> dict:
    return {**base, "nodes": [*base["nodes"], *nodes]}


def _group_with_members(members: list[tuple[str, str]]) -> dict[str, Any]:
    response = _group_query_response(member_ids=[])
    group = response["data"]["CoreStandardGroup"]["edges"][0]["node"]
    group["members"] = {
        "count": len(members),
        "edges": [
            {"node": {"id": member_id, "display_label": member_id, "__typename": kind}} for kind, member_id in members
        ],
    }
    return response


def _delete_response(kind: str) -> dict[str, Any]:
    return {"data": {f"{kind}Delete": {"ok": True}}}


def _deleted_ids(requests: list[httpx.Request], ids: list[str]) -> list[str]:
    """The ids named by the delete mutations, in the order they were sent."""
    deleted: list[str] = []
    for request in requests:
        body = request.read().decode()
        if "Delete" in body:
            deleted.extend(member_id for member_id in ids if member_id in body)
    return deleted


@pytest.mark.parametrize("client_type", client_types)
async def test_reap_deletes_the_holder_before_the_node_it_holds(
    clients: BothClients, client_type: str, schema_query_05_data: dict, httpx_mock: HTTPXMock
) -> None:
    """One run deletes both unused nodes, without a refused delete and without an extra request."""
    schema = _schema_with(
        schema_query_05_data,
        node_schema("Target"),
        node_schema("Dependent", relationships=[mandatory("target", "ReproTarget")]),
    )
    httpx_mock.add_response(
        method="POST",
        url="http://mock/graphql/main",
        json=_group_with_members([("ReproTarget", TARGET_ID), ("ReproDependent", DEPENDENT_ID)]),
    )
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=_delete_response("ReproDependent"))
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=_delete_response("ReproTarget"))
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=UPSERT_RESPONSE)

    await _track_nothing(clients=clients, client_type=client_type, schema=schema)

    requests = httpx_mock.get_requests()
    assert len(requests) == 4
    assert _deleted_ids(requests, [TARGET_ID, DEPENDENT_ID]) == [DEPENDENT_ID, TARGET_ID]


@pytest.mark.parametrize("client_type", client_types)
async def test_reap_reads_peers_to_order_members_of_a_self_referencing_kind(
    clients: BothClients, client_type: str, schema_query_05_data: dict, httpx_mock: HTTPXMock
) -> None:
    """One query reads the chain links' peers, then the last link is deleted first."""
    schema = _schema_with(
        schema_query_05_data, node_schema("Chain", relationships=[mandatory("previous", "ReproChain")])
    )
    previous = {CHAIN_IDS[1]: CHAIN_IDS[0], CHAIN_IDS[2]: CHAIN_IDS[1]}
    chain_response = {
        "data": {
            "ReproChain": {
                "count": len(CHAIN_IDS),
                "edges": [
                    {
                        "node": {
                            "id": member_id,
                            "display_label": member_id,
                            "__typename": "ReproChain",
                            "name": {"value": member_id},
                            "previous": {
                                "node": {"id": previous[member_id], "__typename": "ReproChain"}
                                if member_id in previous
                                else None
                            },
                        }
                    }
                    for member_id in CHAIN_IDS
                ],
            }
        }
    }
    httpx_mock.add_response(
        method="POST",
        url="http://mock/graphql/main",
        json=_group_with_members([("ReproChain", member_id) for member_id in CHAIN_IDS]),
    )
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=chain_response)
    # The test clients page by 3 items, so a full first page is followed by an empty one.
    httpx_mock.add_response(
        method="POST",
        url="http://mock/graphql/main",
        json={"data": {"ReproChain": {"count": len(CHAIN_IDS), "edges": []}}},
    )
    for _ in CHAIN_IDS:
        httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=_delete_response("ReproChain"))
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=UPSERT_RESPONSE)

    await _track_nothing(clients=clients, client_type=client_type, schema=schema)

    requests = httpx_mock.get_requests()
    assert len(requests) == 7
    assert _deleted_ids(requests, CHAIN_IDS) == CHAIN_IDS[::-1]


@pytest.mark.parametrize("client_type", client_types)
async def test_member_held_from_outside_the_group_is_kept_and_reported(
    clients: BothClients, client_type: str, schema_query_05_data: dict, httpx_mock: HTTPXMock
) -> None:
    """Ordering cannot help when a node the run does not delete holds the member."""
    schema = _schema_with(schema_query_05_data, node_schema("Target"))
    httpx_mock.add_response(
        method="POST", url="http://mock/graphql/main", json=_group_with_members([("ReproTarget", TARGET_ID)])
    )
    httpx_mock.add_response(
        method="POST",
        url="http://mock/graphql/main",
        json={"data": None, "errors": [{"message": MANDATORY_RELATIONSHIP_ERROR}]},
    )
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=UPSERT_RESPONSE)

    with pytest.raises(TrackingGroupCleanupError, match="Unable to delete 1 unused member") as exc_info:
        await _track_nothing(clients=clients, client_type=client_type, schema=schema)

    assert list(exc_info.value.failures) == [TARGET_ID]
    assert TARGET_ID in httpx_mock.get_requests()[-1].read().decode()


@pytest.mark.parametrize("client_type", client_types)
async def test_failed_peer_query_deletes_in_group_order_and_raises_after_the_group_write(
    clients: BothClients, client_type: str, schema_query_05_data: dict, httpx_mock: HTTPXMock
) -> None:
    """Without the order the members are deleted in group order, and the failure is raised once the group is written."""
    schema = _schema_with(
        schema_query_05_data, node_schema("Chain", relationships=[mandatory("previous", "ReproChain")])
    )
    members = [("ReproChain", member_id) for member_id in CHAIN_IDS]
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=_group_with_members(members))
    httpx_mock.add_exception(httpx.ReadTimeout("read timed out"), method="POST", url="http://mock/graphql/main")
    for _ in CHAIN_IDS:
        httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=_delete_response("ReproChain"))
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=UPSERT_RESPONSE)

    with pytest.raises(ServerNotResponsiveError, match="Unable to read from"):
        await _track_nothing(clients=clients, client_type=client_type, schema=schema)

    requests = httpx_mock.get_requests()
    assert len(requests) == 6
    assert _deleted_ids(requests, CHAIN_IDS) == CHAIN_IDS
    upsert = requests[-1].read().decode()
    assert "Upsert" in upsert
    assert not any(member_id in upsert for member_id in CHAIN_IDS)


@pytest.mark.parametrize("client_type", client_types)
async def test_failed_write_after_a_failed_peer_query_raises_the_write_error(
    clients: BothClients, client_type: str, schema_query_05_data: dict, httpx_mock: HTTPXMock
) -> None:
    """The ordering failure did not stop the deletes, so a write that fails on its own is what is raised."""
    schema = _schema_with(
        schema_query_05_data, node_schema("Chain", relationships=[mandatory("previous", "ReproChain")])
    )
    members = [("ReproChain", member_id) for member_id in CHAIN_IDS]
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=_group_with_members(members))
    httpx_mock.add_exception(httpx.ReadTimeout("read timed out"), method="POST", url="http://mock/graphql/main")
    for _ in CHAIN_IDS:
        httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=_delete_response("ReproChain"))
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=code_response("merge_in_progress"))

    with pytest.raises(MergeInProgressError, match=r"^MERGE_IN_PROGRESS: ") as exc_info:
        await _track_nothing(clients=clients, client_type=client_type, schema=schema)

    assert isinstance(exc_info.value.__cause__, ServerNotResponsiveError)


@pytest.mark.parametrize("client_type", client_types)
async def test_failed_peer_query_keeps_the_refused_member_and_raises_the_ordering_failure(
    clients: BothClients, client_type: str, schema_query_05_data: dict, httpx_mock: HTTPXMock
) -> None:
    """A member refused during the group-order fallback stays in the group; the ordering failure is still raised."""
    schema = _schema_with(
        schema_query_05_data, node_schema("Chain", relationships=[mandatory("previous", "ReproChain")])
    )
    members = [("ReproChain", member_id) for member_id in CHAIN_IDS]
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=_group_with_members(members))
    httpx_mock.add_exception(httpx.ReadTimeout("read timed out"), method="POST", url="http://mock/graphql/main")
    httpx_mock.add_response(
        method="POST",
        url="http://mock/graphql/main",
        json={"data": None, "errors": [{"message": MANDATORY_RELATIONSHIP_ERROR}]},
    )
    for _ in CHAIN_IDS[1:]:
        httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=_delete_response("ReproChain"))
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=UPSERT_RESPONSE)

    with pytest.raises(ServerNotResponsiveError, match="Unable to read from"):
        await _track_nothing(clients=clients, client_type=client_type, schema=schema)

    requests = httpx_mock.get_requests()
    assert len(requests) == 6
    assert _deleted_ids(requests, CHAIN_IDS) == CHAIN_IDS
    upsert = requests[-1].read().decode()
    assert CHAIN_IDS[0] in upsert
    assert not any(member_id in upsert for member_id in CHAIN_IDS[1:])


def test_mandatory_peer_ids_reads_both_cardinalities(clients: BothClients) -> None:
    from infrahub_sdk.node import InfrahubNode  # noqa: PLC0415

    schema = node_schemas(
        node_schema(
            "Left",
            relationships=[
                mandatory("rights", "ReproRight", cardinality="many"),
                mandatory("anchor", "ReproRight"),
                mandatory("spare", "ReproRight"),
            ],
        )
    )["ReproLeft"]
    node = InfrahubNode(
        client=clients.standard,
        schema=schema,
        data={"id": TARGET_ID, "rights": [{"id": CHAIN_IDS[0]}, {"id": CHAIN_IDS[1]}], "anchor": {"id": CHAIN_IDS[2]}},
    )

    peer_ids = query_groups._mandatory_peer_ids(
        node=node, relationships={"rights": True, "anchor": False, "spare": False}
    )

    assert peer_ids == set(CHAIN_IDS)


LEFT_IDS = ["l1l1l1l1-l1l1-l1l1-l1l1-l1l1l1l1l1l1", "l2l2l2l2-l2l2-l2l2-l2l2-l2l2l2l2l2l2"]
RIGHT_ID = "r1r1r1r1-r1r1-r1r1-r1r1-r1r1r1r1r1r1"
OUTSIDE_RIGHT_ID = "r9r9r9r9-r9r9-r9r9-r9r9-r9r9r9r9r9r9"


def _peer_query_response(kind: str, relationship: str, peers: dict[str, tuple[str, list[str]]]) -> dict[str, Any]:
    """The answer to a peer query on `kind` that reads one cardinality-many relationship, in the shape it asks for.

    `peers` maps each node id to the kind and the ids of the peers it holds through `relationship`.
    """
    return {
        "data": {
            kind: {
                "count": len(peers),
                "edges": [
                    {
                        "node": {
                            "id": node_id,
                            "display_label": node_id,
                            "__typename": kind,
                            relationship: {
                                "edges": [
                                    {
                                        "node": {
                                            "id": peer_id,
                                            "hfid": None,
                                            "display_label": peer_id,
                                            "__typename": peer_kind,
                                        }
                                    }
                                    for peer_id in peer_ids
                                ],
                            },
                        }
                    }
                    for node_id, (peer_kind, peer_ids) in peers.items()
                ],
            }
        }
    }


@pytest.mark.parametrize("client_type", client_types)
async def test_reap_reads_cardinality_many_peers_to_order_kinds_that_hold_each_other(
    clients: BothClients, client_type: str, schema_query_05_data: dict, httpx_mock: HTTPXMock
) -> None:
    """Each kind's peers are read through a cardinality-many relationship, then the holders are deleted first.

    The first left holds the right, which holds the second left, so group order would be refused twice.
    """
    schema = _schema_with(
        schema_query_05_data,
        node_schema("Left", relationships=[mandatory("rights", "ReproRight", cardinality="many")]),
        node_schema("Right", relationships=[mandatory("lefts", "ReproLeft", cardinality="many")]),
    )
    members = [("ReproLeft", LEFT_IDS[1]), ("ReproRight", RIGHT_ID), ("ReproLeft", LEFT_IDS[0])]
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=_group_with_members(members))
    httpx_mock.add_response(
        method="POST",
        url="http://mock/graphql/main",
        json=_peer_query_response(
            kind="ReproLeft",
            relationship="rights",
            peers={LEFT_IDS[1]: ("ReproRight", [OUTSIDE_RIGHT_ID]), LEFT_IDS[0]: ("ReproRight", [RIGHT_ID])},
        ),
    )
    httpx_mock.add_response(
        method="POST",
        url="http://mock/graphql/main",
        json=_peer_query_response(
            kind="ReproRight", relationship="lefts", peers={RIGHT_ID: ("ReproLeft", [LEFT_IDS[1]])}
        ),
    )
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=_delete_response("ReproLeft"))
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=_delete_response("ReproRight"))
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=_delete_response("ReproLeft"))
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=UPSERT_RESPONSE)

    # An ordering failure would be raised here, after the group write.
    await _track_nothing(clients=clients, client_type=client_type, schema=schema)

    requests = httpx_mock.get_requests()
    assert len(requests) == 7
    assert "rights {" in requests[1].read().decode()
    assert "lefts {" in requests[2].read().decode()
    assert _deleted_ids(requests, [*LEFT_IDS, RIGHT_ID]) == [LEFT_IDS[0], RIGHT_ID, LEFT_IDS[1]]
    assert "Upsert" in requests[-1].read().decode()


async def _order(clients: BothClients, client_type: str, candidates: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Order the candidates with the context of the client under test."""
    if client_type == "standard":
        context = InfrahubGroupContext(client=clients.standard)
        context.set_properties(identifier=IDENTIFIER, branch="main")
        return await context._order_for_deletion(candidates)
    sync_context = InfrahubGroupContextSync(client=clients.sync)
    sync_context.set_properties(identifier=IDENTIFIER, branch="main")
    return sync_context._order_for_deletion(candidates)


@pytest.mark.parametrize("client_type", client_types)
async def test_ordering_refreshes_the_schema_once_when_a_member_kind_is_not_cached(
    clients: BothClients, client_type: str, schema_query_05_data: dict, httpx_mock: HTTPXMock
) -> None:
    """A kind missing from the cached schema is fetched once, then ordered like any other."""
    client = clients.standard if client_type == "standard" else clients.sync
    client.schema.set_cache(schema=schema_query_05_data, branch="main")
    refreshed = _schema_with(
        schema_query_05_data,
        node_schema("Target"),
        node_schema("Dependent", relationships=[mandatory("target", "ReproTarget")]),
    )
    httpx_mock.add_response(method="GET", url="http://mock/api/schema?branch=main", json=refreshed)
    candidates = [("ReproTarget", TARGET_ID), ("ReproDependent", DEPENDENT_ID)]

    ordered = await _order(clients=clients, client_type=client_type, candidates=candidates)

    assert ordered == [("ReproDependent", DEPENDENT_ID), ("ReproTarget", TARGET_ID)]
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("client_type", client_types)
async def test_ordering_refreshes_the_schema_once_when_a_mandatory_peer_is_not_cached(
    clients: BothClients, client_type: str, schema_query_05_data: dict, httpx_mock: HTTPXMock
) -> None:
    """A cache filled for some namespaces only can lack the generic a mandatory relationship points to."""
    client = clients.standard if client_type == "standard" else clients.sync
    nodes = [node_schema("Address"), node_schema("Session", relationships=[mandatory("src", "ReproEndpoint")])]
    client.schema.set_cache(schema=_schema_with(schema_query_05_data, *nodes), branch="main")
    endpoint = {**node_schema("Endpoint"), "used_by": ["ReproAddress"]}
    refreshed = _schema_with(schema_query_05_data, *nodes)
    refreshed["generics"] = [*refreshed["generics"], endpoint]
    httpx_mock.add_response(method="GET", url="http://mock/api/schema?branch=main", json=refreshed)
    candidates = [("ReproAddress", TARGET_ID), ("ReproSession", DEPENDENT_ID)]

    ordered = await _order(clients=clients, client_type=client_type, candidates=candidates)

    assert ordered == [("ReproSession", DEPENDENT_ID), ("ReproAddress", TARGET_ID)]
    assert len(httpx_mock.get_requests()) == 1


@pytest.mark.parametrize("client_type", client_types)
async def test_ordering_sends_no_schema_request_when_every_member_kind_is_cached(
    clients: BothClients, client_type: str, schema_query_05_data: dict, httpx_mock: HTTPXMock
) -> None:
    client = clients.standard if client_type == "standard" else clients.sync
    client.schema.set_cache(
        schema=_schema_with(
            schema_query_05_data,
            node_schema("Target"),
            node_schema("Dependent", relationships=[mandatory("target", "ReproTarget")]),
        ),
        branch="main",
    )
    candidates = [("ReproTarget", TARGET_ID), ("ReproDependent", DEPENDENT_ID)]

    ordered = await _order(clients=clients, client_type=client_type, candidates=candidates)

    assert ordered == [("ReproDependent", DEPENDENT_ID), ("ReproTarget", TARGET_ID)]
    assert httpx_mock.get_requests() == []
