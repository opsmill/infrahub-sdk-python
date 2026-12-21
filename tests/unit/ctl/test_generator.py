from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from io import StringIO
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import mock_open

import httpx
import pytest
from rich.console import Console
from typer.testing import CliRunner

from infrahub_sdk.client import InfrahubClient
from infrahub_sdk.config import Config
from infrahub_sdk.ctl import generator as generator_module
from infrahub_sdk.ctl.cli import app
from infrahub_sdk.ctl.cli_commands import generator
from infrahub_sdk.node import InfrahubNode
from infrahub_sdk.schema import AttributeSchemaAPI, NodeSchemaAPI
from infrahub_sdk.schema.main import AttributeKind
from infrahub_sdk.schema.repository import InfrahubGeneratorDefinitionConfig, InfrahubRepositoryConfig

if TYPE_CHECKING:
    from infrahub_sdk.recorder import Recorder

QUERY_RESULT = {"data": {"FirewallRules": {"edges": []}}}


@dataclass
class ExecutedQuery:
    """A call the CLI made to the GraphQL query."""

    name: str
    variables: dict[str, Any]


@dataclass
class GeneratorRun:
    """A generator the CLI instantiated and ran for one target."""

    identifier: str
    params: dict[str, Any]
    data: dict


@dataclass
class CliHarness:
    """Replaces everything `infrahubctl generator` talks to and records what it did.

    Members are read when the CLI asks for them, so a test can set them after the harness
    is installed.
    """

    definition: InfrahubGeneratorDefinitionConfig
    members: list[InfrahubNode] = field(default_factory=list)
    queries: list[ExecutedQuery] = field(default_factory=list)
    runs: list[GeneratorRun] = field(default_factory=list)
    fail_for: dict[str, Any] | None = None

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(generator_module, "find_repository_config_file", lambda: Path(".infrahub.yml"))
        monkeypatch.setattr(generator_module, "get_repository_config", self._repository_config)
        monkeypatch.setattr(generator_module, "execute_graphql_query", self._execute_graphql_query)
        monkeypatch.setattr(generator_module, "initialize_client", self._initialize_client)
        monkeypatch.setattr(InfrahubGeneratorDefinitionConfig, "load_class", self._load_class)

    def _repository_config(self, config_file: Path) -> InfrahubRepositoryConfig:
        return InfrahubRepositoryConfig(generator_definitions=[self.definition])

    def _initialize_client(self, branch: str | None = None) -> StubClient:
        return StubClient(harness=self)

    def _load_class(self, *args: object, **kwargs: object) -> type[RecordingGenerator]:
        harness = self

        class BoundGenerator(RecordingGenerator):
            _harness = harness

        return BoundGenerator

    def _execute_graphql_query(
        self,
        query: str,
        variables_dict: dict[str, Any],
        repository_config: InfrahubRepositoryConfig,
        branch: str | None = None,
        debug: bool = False,
        recorder: Recorder | None = None,
    ) -> dict:
        self.queries.append(ExecutedQuery(name=query, variables=variables_dict))
        if recorder is not None:
            recorder.record(httpx.Response(200, request=httpx.Request("POST", "http://mock/graphql/main")))
        return QUERY_RESULT


class RecordingGenerator:
    """Stands in for the generator class the CLI imports from the repository.

    The signature mirrors the call in `ctl/generator.py`, so a change there fails here.
    """

    _harness: CliHarness

    def __init__(
        self,
        query: str,
        client: InfrahubClient,
        branch: str,
        params: dict[str, Any],
        convert_query_response: bool,
        execute_in_proposed_change: bool,
        execute_after_merge: bool,
        infrahub_node: type[InfrahubNode],
    ) -> None:
        self.client = client
        self.params = params
        self.branch_name = branch
        self._init_client = StubSchemaClient()

    async def run(self, identifier: str, data: dict) -> None:
        self._harness.runs.append(GeneratorRun(identifier=identifier, params=self.params, data=data))
        recorder = self.client.config.custom_recorder
        recorder.record(httpx.Response(200, request=httpx.Request("GET", "http://mock/api/schema")))
        for _ in range(2):
            recorder.record(httpx.Response(200, request=httpx.Request("POST", "http://mock/graphql/main")))
        if self.params == self._harness.fail_for:
            raise ValueError("generator failed")


class StubSchema:
    async def all(self, branch: str | None = None) -> None:
        return None


class StubSchemaClient:
    def __init__(self) -> None:
        self.schema = StubSchema()


@dataclass
class StubRelatedNode:
    peer: InfrahubNode

    @property
    def display_label(self) -> str | None:
        return self.peer.display_label

    @property
    def hfid_str(self) -> str | None:
        return self.peer.hfid_str

    @property
    def id(self) -> str | None:
        return self.peer.id


class StubRelationship:
    def __init__(self, peers: list[StubRelatedNode]) -> None:
        self.peers = peers

    async def fetch(self) -> None:
        return None


class StubGroup:
    """The CoreGroup node the CLI fetches by name."""

    def __init__(self, members: list[InfrahubNode]) -> None:
        self.relationship = StubRelationship(peers=[StubRelatedNode(peer=member) for member in members])

    def _get_relationship_many(self, name: str) -> StubRelationship:
        assert name == "members"
        return self.relationship


class StubClient:
    def __init__(self, harness: CliHarness) -> None:
        self.harness = harness
        self.config = Config(address="http://mock")

    async def get(self, **kwargs: object) -> StubGroup:
        return StubGroup(members=self.harness.members)


@pytest.fixture
async def node_client() -> InfrahubClient:
    """Client the test nodes are bound to, not the one the CLI uses."""
    return InfrahubClient(config=Config(address="http://mock"))


@pytest.fixture
async def rule_schema() -> NodeSchemaAPI:
    """A kind with no name attribute, identified by another attribute."""
    return NodeSchemaAPI(
        name="Rules",
        namespace="Firewall",
        human_friendly_id=["rule_id__value"],
        attributes=[
            AttributeSchemaAPI(name="rule_id", kind=AttributeKind.NUMBER, unique=True),
            AttributeSchemaAPI(name="status", kind=AttributeKind.TEXT),
        ],
    )


@pytest.fixture
def generator_definition() -> InfrahubGeneratorDefinitionConfig:
    return InfrahubGeneratorDefinitionConfig(
        name="process_pending_rules",
        file_path=Path("generators/process_pending.py"),
        query="pending_rules_context",
        targets="pending-firewall-rules",
        parameters={"rule_id": "rule_id__value"},
    )


@pytest.fixture
def cli(monkeypatch: pytest.MonkeyPatch, generator_definition: InfrahubGeneratorDefinitionConfig) -> CliHarness:
    harness = CliHarness(definition=generator_definition)
    harness.install(monkeypatch=monkeypatch)
    return harness


def build_rule(client: InfrahubClient, schema: NodeSchemaAPI, node_id: str, rule_id: int, status: str) -> InfrahubNode:
    return InfrahubNode(
        client=client,
        schema=schema,
        data={"id": node_id, "rule_id": {"value": rule_id}, "status": {"value": status}},
    )


@pytest.fixture
def two_rules(node_client: InfrahubClient, rule_schema: NodeSchemaAPI) -> list[InfrahubNode]:
    return [
        build_rule(client=node_client, schema=rule_schema, node_id="5d2c0f96", rule_id=12345, status="draft"),
        build_rule(client=node_client, schema=rule_schema, node_id="7a1b2c3d", rule_id=67890, status="draft"),
    ]


@pytest.fixture
def console_output(monkeypatch: pytest.MonkeyPatch) -> StringIO:
    output = StringIO()
    console = Console(file=output, width=1000, no_color=True, force_terminal=False)
    monkeypatch.setattr(generator_module, "Console", lambda: console)
    return output


async def run_cli(
    variables: list[str] | None = None, *, timings: bool = False, timings_json: Path | None = None
) -> None:
    await generator_module.run(
        generator_name="process_pending_rules",
        path=".",
        debug=False,
        list_available=False,
        variables=variables,
        **({"timings": True} if timings else {}),
        **({"timings_json": timings_json} if timings_json is not None else {}),
    )


def timing_lines(output: StringIO) -> list[str]:
    return [
        re.sub(r"(?<=  time=)[0-9]+\.[0-9]{3}(?=s  )", "<seconds>", line)
        for line in output.getvalue().splitlines()
        if line.startswith("Timing")
    ]


async def test_runs_a_target_kind_without_a_name_attribute(
    cli: CliHarness, node_client: InfrahubClient, rule_schema: NodeSchemaAPI
) -> None:
    """The reported failure: a target with no name attribute used to abort the whole run."""
    cli.members = [
        build_rule(client=node_client, schema=rule_schema, node_id="5d2c0f96", rule_id=12345, status="draft")
    ]

    await run_cli()

    assert cli.runs == [GeneratorRun(identifier="process_pending_rules", params={"rule_id": 12345}, data=QUERY_RESULT)]
    assert cli.queries == [ExecutedQuery(name="pending_rules_context", variables={"rule_id": 12345})]


async def test_gives_each_member_its_own_params(cli: CliHarness, two_rules: list[InfrahubNode]) -> None:
    """Params identify the tracking group, so members must not share them."""
    cli.members = two_rules

    await run_cli()

    assert [run.params for run in cli.runs] == [{"rule_id": 12345}, {"rule_id": 67890}]


async def test_resolves_every_declared_parameter(
    cli: CliHarness, node_client: InfrahubClient, rule_schema: NodeSchemaAPI
) -> None:
    """Every entry of the parameters mapping is resolved, not only the first one."""
    cli.definition.parameters = {"rule_id": "rule_id__value", "status": "status__value"}
    cli.members = [
        build_rule(client=node_client, schema=rule_schema, node_id="5d2c0f96", rule_id=12345, status="draft")
    ]

    await run_cli()

    assert [run.params for run in cli.runs] == [{"rule_id": 12345, "status": "draft"}]


async def test_does_not_run_when_the_group_is_empty(cli: CliHarness) -> None:
    await run_cli()

    assert cli.runs == []
    assert cli.queries == []


async def test_variables_given_on_the_command_line_bypass_the_group(cli: CliHarness) -> None:
    """Variables passed as key=value run the generator once, without looking at the group."""
    await run_cli(variables=["rule_id=12345"])

    assert cli.runs == [
        GeneratorRun(identifier="process_pending_rules", params={"rule_id": "12345"}, data=QUERY_RESULT)
    ]
    assert cli.queries == [ExecutedQuery(name="pending_rules_context", variables={"rule_id": "12345"})]


async def test_timings_prints_one_line_per_member(
    cli: CliHarness, two_rules: list[InfrahubNode], console_output: StringIO
) -> None:
    cli.members = two_rules

    await run_cli(timings=True)

    assert timing_lines(console_output) == [
        "Timing  target=FirewallRules__12345  time=<seconds>s  http_requests=4  graphql_requests=3  status=succeeded",
        "Timing  target=FirewallRules__67890  time=<seconds>s  http_requests=4  graphql_requests=3  status=succeeded",
    ]


async def test_timings_labels_a_run_with_cli_variables(cli: CliHarness, console_output: StringIO) -> None:
    await run_cli(variables=["rule_id=12345", "status=draft"], timings=True)

    assert timing_lines(console_output) == [
        "Timing  target=rule_id=12345,status=draft  time=<seconds>s  http_requests=4  graphql_requests=3  status=succeeded",
    ]


def test_generator_command_prints_literal_timing_labels(cli: CliHarness, console_output: StringIO) -> None:
    result = CliRunner().invoke(app, ["generator", "--timings", "process_pending_rules", "status=[draft]"])

    assert result.exit_code == 0
    assert timing_lines(console_output) == [
        "Timing  target=status=[draft]  time=<seconds>s  http_requests=4  graphql_requests=3  status=succeeded",
    ]


async def test_timings_prints_failed_member_before_raising(
    cli: CliHarness, two_rules: list[InfrahubNode], console_output: StringIO
) -> None:
    cli.members = two_rules
    cli.fail_for = {"rule_id": 67890}

    with pytest.raises(ValueError, match="generator failed"):
        await run_cli(timings=True)

    assert timing_lines(console_output) == [
        "Timing  target=FirewallRules__12345  time=<seconds>s  http_requests=4  graphql_requests=3  status=succeeded",
        "Timing  target=FirewallRules__67890  time=<seconds>s  http_requests=4  graphql_requests=3  status=failed",
    ]


async def test_timings_are_absent_by_default(
    cli: CliHarness, two_rules: list[InfrahubNode], console_output: StringIO
) -> None:
    cli.members = two_rules

    await run_cli()

    assert "Timing" not in console_output.getvalue()


async def test_timings_json_writes_one_line_per_member(
    cli: CliHarness, two_rules: list[InfrahubNode], tmp_path: Path
) -> None:
    cli.members = two_rules
    timings_file = tmp_path / "timings.jsonl"

    await run_cli(timings_json=timings_file)

    lines = timings_file.read_text(encoding="utf-8").splitlines(keepends=True)
    assert len(lines) == 2
    for line, target in zip(lines, ["FirewallRules__12345", "FirewallRules__67890"], strict=True):
        assert line.endswith("\n")
        record = json.loads(line)
        assert list(record) == [
            "generator",
            "target",
            "wall_time_seconds",
            "http_requests",
            "graphql_requests",
            "succeeded",
        ]
        wall_time = record.pop("wall_time_seconds")
        assert type(wall_time) is float
        assert wall_time >= 0
        assert record == {
            "generator": "process_pending_rules",
            "target": target,
            "http_requests": 4,
            "graphql_requests": 3,
            "succeeded": True,
        }


async def test_timings_json_writes_failed_member_before_raising(
    cli: CliHarness, two_rules: list[InfrahubNode], tmp_path: Path
) -> None:
    cli.members = two_rules
    cli.fail_for = {"rule_id": 67890}
    timings_file = tmp_path / "timings.jsonl"

    with pytest.raises(ValueError, match="generator failed"):
        await run_cli(timings_json=timings_file)

    lines = timings_file.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[1])["succeeded"] is False


async def test_timings_json_creates_an_empty_file_for_an_empty_group(cli: CliHarness, tmp_path: Path) -> None:
    timings_file = tmp_path / "timings.jsonl"

    await run_cli(timings_json=timings_file)

    assert timings_file.stat().st_size == 0


async def test_timings_json_replaces_an_existing_file(cli: CliHarness, tmp_path: Path) -> None:
    timings_file = tmp_path / "timings.jsonl"
    timings_file.write_text("previous contents\n", encoding="utf-8")

    await run_cli(timings_json=timings_file)

    assert timings_file.stat().st_size == 0


def test_generator_command_with_timings_json_prints_no_timing_lines(
    cli: CliHarness, two_rules: list[InfrahubNode], tmp_path: Path, console_output: StringIO
) -> None:
    cli.members = two_rules
    timings_file = tmp_path / "timings.jsonl"

    result = CliRunner().invoke(app, ["generator", "--timings-json", str(timings_file), "process_pending_rules"])

    assert result.exit_code == 0, result.output
    assert timing_lines(console_output) == []


def test_generator_command_writes_both_timing_outputs_for_cli_variables(
    cli: CliHarness, tmp_path: Path, console_output: StringIO
) -> None:
    timings_file = tmp_path / "timings.jsonl"

    result = CliRunner().invoke(
        app, ["generator", "--timings", "--timings-json", str(timings_file), "process_pending_rules", "status=[draft]"]
    )

    assert result.exit_code == 0, result.output
    (line,) = timings_file.read_text(encoding="utf-8").splitlines()
    record = json.loads(line)
    assert console_output.getvalue().splitlines()[-1] == (
        f"Timing  target=status=[draft]  time={record.pop('wall_time_seconds'):.3f}s"
        "  http_requests=4  graphql_requests=3  status=succeeded"
    )
    assert record == {
        "generator": "process_pending_rules",
        "target": "status=[draft]",
        "http_requests": 4,
        "graphql_requests": 3,
        "succeeded": True,
    }


async def test_timing_write_error_preserves_generator_failure(
    cli: CliHarness, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.fail_for = {"rule_id": "12345"}
    output = mock_open()
    output.return_value.write.side_effect = OSError("disk full")
    monkeypatch.setattr(Path, "open", output)

    with pytest.raises(ValueError, match="generator failed"):
        await run_cli(variables=["rule_id=12345"], timings_json=Path("timings.jsonl"))

    assert "disk full" in capsys.readouterr().err


async def test_timing_flush_and_close_errors_allow_remaining_targets(
    cli: CliHarness, two_rules: list[InfrahubNode], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.members = two_rules
    output = mock_open()
    output.return_value.flush.side_effect = OSError("flush failed")
    output.return_value.close.side_effect = OSError("close failed")
    monkeypatch.setattr(Path, "open", output)

    await run_cli(timings_json=Path("timings.jsonl"))

    assert len(cli.runs) == 2
    errors = capsys.readouterr().err
    assert "flush failed" in errors
    assert "close failed" in errors


async def test_direct_command_call_defaults_to_no_timings(cli: CliHarness, console_output: StringIO) -> None:
    await generator(generator_name="process_pending_rules", variables=["rule_id=12345"], list_available=False, path=".")

    assert len(cli.runs) == 1
    assert timing_lines(console_output) == []
