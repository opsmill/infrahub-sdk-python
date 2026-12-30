import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml
from pytest_httpx import HTTPXMock
from typer.testing import CliRunner

from infrahub_sdk.ctl.schema import app
from infrahub_sdk.ctl.utils import get_fixtures_dir
from tests.helpers.cli import remove_ansi_color

runner = CliRunner()


def test_schema_load_empty(httpx_mock: HTTPXMock) -> None:
    fixture_file = get_fixtures_dir() / "models" / "empty.json"
    result = runner.invoke(app=app, args=["load", str(fixture_file)])

    assert result.exit_code == 1
    assert "Invalid YAML/JSON file" in result.stdout


def test_schema_load_one_valid(httpx_mock: HTTPXMock) -> None:
    fixture_file = get_fixtures_dir() / "models" / "valid_model_01.json"

    httpx_mock.add_response(
        method="POST",
        url="http://mock/api/schema/load?branch=main",
        status_code=200,
        json={
            "hash": "497c17fbe915062c8c5a698be62130e4",
            "previous_hash": "d3f7f4e7161f0ae6538a01d5a42dc661",
            "diff": {
                "added": {"InfraDevice": {"added": {}, "changed": {}, "removed": {}}},
                "changed": {},
                "removed": {},
            },
            "schema_updated": True,
        },
    )
    result = runner.invoke(app=app, args=["load", str(fixture_file)])

    assert result.exit_code == 0
    assert f"schema '{fixture_file}' loaded successfully" in remove_ansi_color(result.stdout.replace("\n", ""))

    content = httpx_mock.get_requests()[0].content.decode("utf8")
    content_json = yaml.safe_load(content)
    fixture_file_content = yaml.safe_load(
        fixture_file.read_text(encoding="utf-8"),
    )
    assert content_json == {"schemas": [fixture_file_content]}


def test_schema_load_multiple(httpx_mock: HTTPXMock) -> None:
    fixture_file1 = get_fixtures_dir() / "models" / "valid_schemas" / "contract.yml"
    fixture_file2 = get_fixtures_dir() / "models" / "valid_schemas" / "rack.yml"

    httpx_mock.add_response(
        method="POST",
        url="http://mock/api/schema/load?branch=main",
        status_code=200,
        json={
            "hash": "497c17fbe915062c8c5a698be62130e4",
            "previous_hash": "d3f7f4e7161f0ae6538a01d5a42dc661",
            "diff": {
                "added": {"InfraDevice": {"added": {}, "changed": {}, "removed": {}}},
                "changed": {},
                "removed": {},
            },
            "schema_updated": True,
        },
    )
    result = runner.invoke(app=app, args=["load", str(fixture_file1), str(fixture_file2)])

    assert result.exit_code == 0
    clean_output = remove_ansi_color(result.stdout.replace("\n", ""))
    assert f"schema '{fixture_file1}' loaded successfully" in clean_output
    assert f"schema '{fixture_file2}' loaded successfully" in clean_output

    content = httpx_mock.get_requests()[0].content.decode("utf8")
    content_json = yaml.safe_load(content)
    fixture_file1_content = yaml.safe_load(fixture_file1.read_text(encoding="utf-8"))
    fixture_file2_content = yaml.safe_load(fixture_file2.read_text(encoding="utf-8"))
    assert content_json == {"schemas": [fixture_file1_content, fixture_file2_content]}


def test_schema_load_with_force_sends_force(httpx_mock: HTTPXMock) -> None:
    fixture_file = get_fixtures_dir() / "models" / "valid_model_01.json"
    httpx_mock.add_response(
        method="POST",
        url="http://mock/api/schema/load?branch=main&force=true",
        status_code=200,
        json={
            "hash": "497c17fbe915062c8c5a698be62130e4",
            "previous_hash": "d3f7f4e7161f0ae6538a01d5a42dc661",
            "diff": {
                "added": {"InfraDevice": {"added": {}, "changed": {}, "removed": {}}},
                "changed": {},
                "removed": {},
            },
            "schema_updated": True,
        },
    )

    result = runner.invoke(app=app, args=["load", "--force", str(fixture_file)])

    assert result.exit_code == 0
    assert f"schema '{fixture_file}' loaded successfully" in remove_ansi_color(result.stdout.replace("\n", ""))
    assert str(httpx_mock.get_requests()[0].url) == "http://mock/api/schema/load?branch=main&force=true"


def test_schema_load_notvalid_namespace() -> None:
    """An invalid namespace is now rejected client-side by the write contract.

    The SDK write models mirror the server's field constraints, so ``infrahubctl load``
    catches an invalid namespace during local validation and exits before sending the
    payload to the server.
    """
    fixture_file = get_fixtures_dir() / "models" / "non_valid_namespace.json"

    result = runner.invoke(app=app, args=["load", str(fixture_file)])

    assert result.exit_code == 1

    clean_output = remove_ansi_color(result.stdout.replace("\n", ""))
    assert "Schema not valid" in clean_output
    assert "nodes[0].namespace" in clean_output
    assert "String should match pattern" in clean_output
    assert "received: 'OuT'" in clean_output


def test_load_valid_generic_schema(httpx_mock: HTTPXMock) -> None:
    """A test which ensures that a generic schema is correctly loaded when loaded from infrahubctl command."""
    # Arrange
    fixture_file = get_fixtures_dir() / "models" / "valid_generic_schema.json"

    httpx_mock.add_response(
        method="POST",
        url="http://mock/api/schema/load?branch=main",
        status_code=200,
        json={
            "hash": "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4",
            "previous_hash": "d3f7f4e7161f0ae6538a01d5a42dc661",
            "diff": {
                "added": {
                    "TestingAnimal": {"added": {}, "changed": {}, "removed": {}},
                    "DogDog": {"added": {}, "changed": {}, "removed": {}},
                },
                "changed": {},
                "removed": {},
            },
            "schema_updated": True,
        },
    )

    # Act
    result = runner.invoke(app=app, args=["load", str(fixture_file)])

    # Assert
    assert result.exit_code == 0
    assert f"schema '{fixture_file}' loaded successfully" in remove_ansi_color(result.stdout.replace("\n", ""))

    content = httpx_mock.get_requests()[0].content.decode("utf8")
    content_json = yaml.safe_load(content)
    fixture_file_content = yaml.safe_load(
        fixture_file.read_text(encoding="utf-8"),
    )
    assert content_json == {"schemas": [fixture_file_content]}

    # Verify restricted_namespaces is present in the payload sent to the API
    sent_generics = content_json["schemas"][0]["generics"]
    assert len(sent_generics) == 1
    assert sent_generics[0]["restricted_namespaces"] == ["Dog"]


def test_schema_load_leaves_out_keys_with_no_value(httpx_mock: HTTPXMock, tmp_path: Path) -> None:
    schema_file = tmp_path / "schema.yml"
    schema_file.write_text(
        """\
version: "1.0"
nodes:
  - name: Device
    namespace: Infra
    attributes:
      - name: name
        kind: Text
        parameters:
      - name: serial
        kind: Text
        parameters:
          regex: null
          min_length:
""",
        encoding="utf-8",
    )
    httpx_mock.add_response(
        method="POST",
        url="http://mock/api/schema/load?branch=main",
        status_code=200,
        json={"hash": "497c17fbe915062c8c5a698be62130e4", "previous_hash": "", "diff": {}, "schema_updated": True},
    )

    result = runner.invoke(app=app, args=["load", str(schema_file)])

    assert result.exit_code == 0
    sent = json.loads(httpx_mock.get_requests()[0].content)
    attributes = sent["schemas"][0]["nodes"][0]["attributes"]
    assert attributes == [
        {"name": "name", "kind": "Text"},
        {"name": "serial", "kind": "Text", "parameters": {"regex": None}},
    ]


def test_schema_load_prints_known_and_unknown_warning_types(httpx_mock: HTTPXMock) -> None:
    fixture_file = get_fixtures_dir() / "models" / "valid_model_01.json"
    httpx_mock.add_response(
        method="POST",
        url="http://mock/api/schema/load?branch=main",
        status_code=200,
        json={
            "hash": "497c17fbe915062c8c5a698be62130e4",
            "previous_hash": "d3f7f4e7161f0ae6538a01d5a42dc661",
            "diff": {"added": {}, "changed": {}, "removed": {}},
            "schema_updated": True,
            "warnings": [
                {
                    "type": "renamed",
                    "kinds": [{"kind": "DcimDevice"}],
                    "message": "Renamed from 'InfraDevice' through 'migrate'",
                },
                {
                    "type": "future_type",
                    "kinds": [{"kind": "DcimDevice", "field": "hostname"}],
                    "message": "Something new",
                },
            ],
        },
    )

    result = runner.invoke(app=app, args=["load", str(fixture_file)])

    assert result.exit_code == 0
    clean_output = remove_ansi_color(result.stdout.replace("\n", ""))
    assert "renamed: Renamed from 'InfraDevice' through 'migrate' [DcimDevice]" in clean_output
    assert "future_type: Something new [DcimDevice.hostname]" in clean_output


def test_schema_load_prints_a_warning_type_with_brackets_as_text(httpx_mock: HTTPXMock) -> None:
    fixture_file = get_fixtures_dir() / "models" / "valid_model_01.json"
    httpx_mock.add_response(
        method="POST",
        url="http://mock/api/schema/load?branch=main",
        status_code=200,
        json={
            "hash": "497c17fbe915062c8c5a698be62130e4",
            "previous_hash": "d3f7f4e7161f0ae6538a01d5a42dc661",
            "diff": {"added": {}, "changed": {}, "removed": {}},
            "schema_updated": True,
            "warnings": [{"type": "[bold]future[/bold]", "kinds": [], "message": "Something new"}],
        },
    )

    result = runner.invoke(app=app, args=["load", str(fixture_file)])

    assert result.exit_code == 0
    clean_output = remove_ansi_color(result.stdout.replace("\n", ""))
    assert "[bold]future[/bold]: Something new" in clean_output


STAGE_URL = "http://mock/api/schema/stage?branch=main"
VALID_SCHEMA = get_fixtures_dir() / "models" / "valid_model_01.json"
STAGED_BODY = {
    "schema_change_id": "change-1",
    "task_id": "task-1",
    "diff": {"added": {"InfraDevice": None}, "changed": {}, "removed": {}},
    "warnings": [{"type": "renamed", "kinds": [{"kind": "InfraDevice"}], "message": "Renamed"}],
}


def run_load_stage(*args: str) -> tuple[int, list[str]]:
    result = runner.invoke(app=app, args=["load", "--stage", *args])
    return result.exit_code, remove_ansi_color(result.stdout).splitlines()


@dataclass
class SchemaLoadStageCase:
    name: str
    body: dict[str, Any]
    expected_lines: list[str]


SCHEMA_LOAD_STAGE_CASES: list[SchemaLoadStageCase] = [
    SchemaLoadStageCase(
        name="staged",
        body=STAGED_BODY,
        expected_lines=[
            f" schema '{VALID_SCHEMA}' staged successfully on branch 'main'",
            " Infrahub is calculating the impact (task task-1)",
            " Review the staged schema change in Infrahub, then apply or discard it.",
            " renamed: Renamed [InfraDevice]",
        ],
    ),
    SchemaLoadStageCase(
        name="calculation-not-started",
        body={**STAGED_BODY, "task_id": None, "warnings": []},
        expected_lines=[
            f" schema '{VALID_SCHEMA}' staged successfully on branch 'main'",
            (
                " Infrahub could not start the calculation of the impact: "
                "recalculate it before you apply the staged schema change."
            ),
        ],
    ),
    SchemaLoadStageCase(
        name="no-change",
        body={
            "schema_change_id": None,
            "task_id": None,
            "diff": {"added": {}, "changed": {}, "removed": {}},
            "warnings": [],
        },
        expected_lines=[
            (
                " The schema files change nothing on branch 'main': nothing was staged, "
                "and a schema change already staged on the branch is kept."
            ),
        ],
    ),
]


@pytest.mark.parametrize("case", [pytest.param(case, id=case.name) for case in SCHEMA_LOAD_STAGE_CASES])
def test_schema_load_stage(case: SchemaLoadStageCase, httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(method="POST", url=STAGE_URL, status_code=202, json=case.body)

    exit_code, lines = run_load_stage(str(VALID_SCHEMA))

    assert exit_code == 0
    assert lines == case.expected_lines


def test_schema_load_stage_sends_every_file_to_the_branch(httpx_mock: HTTPXMock) -> None:
    contract = get_fixtures_dir() / "models" / "valid_schemas" / "contract.yml"
    rack = get_fixtures_dir() / "models" / "valid_schemas" / "rack.yml"
    httpx_mock.add_response(
        method="POST", url="http://mock/api/schema/stage?branch=add-serial", status_code=202, json=STAGED_BODY
    )

    exit_code, lines = run_load_stage("--branch", "add-serial", str(contract), str(rack))

    assert exit_code == 0
    assert lines[:2] == [
        f" schema '{contract}' staged successfully on branch 'add-serial'",
        f" schema '{rack}' staged successfully on branch 'add-serial'",
    ]
    [request] = httpx_mock.get_requests()
    assert json.loads(request.content) == {
        "schemas": [yaml.safe_load(file.read_text(encoding="utf-8")) for file in (contract, rack)]
    }


def test_schema_load_stage_prints_the_errors_of_a_refusal(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="POST",
        url=STAGE_URL,
        status_code=422,
        json={"data": None, "errors": [{"message": "An apply of the staged schema change runs"}]},
    )

    exit_code, lines = run_load_stage(str(VALID_SCHEMA))

    assert exit_code == 1
    assert lines == ["Unable to stage the schema:", "  An apply of the staged schema change runs"]


def test_schema_load_stage_names_the_required_infrahub_version(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="POST",
        url=STAGE_URL,
        status_code=404,
        json={
            "data": None,
            "errors": [
                {"message": "The requested endpoint /api/schema/stage does not exist", "extensions": {"code": 404}}
            ],
        },
    )

    exit_code, lines = run_load_stage(str(VALID_SCHEMA))

    assert exit_code == 1
    assert lines == ["Error: Staging a schema change requires Infrahub 1.13.0 or later."]


def test_schema_load_stage_prints_the_message_of_a_server_error(httpx_mock: HTTPXMock) -> None:
    message = (
        "Could not submit the impact calculation of the schema change staged on the branch 'main'. "
        "Recalculate the impact to replace it."
    )
    httpx_mock.add_response(
        method="POST",
        url=STAGE_URL,
        status_code=503,
        json={"data": None, "errors": [{"message": message, "extensions": {"code": 503}}]},
    )

    exit_code, lines = run_load_stage(str(VALID_SCHEMA))

    assert exit_code == 1
    assert lines == [f"Error: {message}"]


def test_schema_load_stage_prints_the_http_error_without_a_server_message(httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(method="POST", url=STAGE_URL, status_code=503, text="<html>Unavailable</html>")

    exit_code, lines = run_load_stage(str(VALID_SCHEMA))

    assert exit_code == 1
    assert lines[0] == (
        "HTTP communication failure: Server error '503 Service Unavailable' "
        "for url 'http://mock/api/schema/stage?branch=main'"
    )


@pytest.mark.parametrize("other_option", [["--force"], ["--wait", "10"]], ids=["force", "wait"])
def test_schema_load_stage_refuses_the_options_of_a_direct_load(other_option: list[str], httpx_mock: HTTPXMock) -> None:
    exit_code, lines = run_load_stage(*other_option, str(VALID_SCHEMA))

    assert exit_code == 2
    assert lines == ["Error: --stage cannot be combined with --force or --wait."]
    assert httpx_mock.get_requests() == []


def test_schema_load_stage_prints_a_path_with_brackets_unchanged(httpx_mock: HTTPXMock, tmp_path: Path) -> None:
    directory = tmp_path / "[red]"
    directory.mkdir()
    schema_file = directory / "device.json"
    schema_file.write_text(VALID_SCHEMA.read_text(encoding="utf-8"), encoding="utf-8")
    httpx_mock.add_response(method="POST", url=STAGE_URL, status_code=202, json=STAGED_BODY)

    exit_code, lines = run_load_stage(str(schema_file))

    assert exit_code == 0
    assert lines[0] == f" schema '{schema_file}' staged successfully on branch 'main'"


def test_schema_load_stage_does_not_send_an_invalid_file(httpx_mock: HTTPXMock) -> None:
    invalid_schema = get_fixtures_dir() / "models" / "non_valid_namespace.json"

    exit_code, lines = run_load_stage(str(invalid_schema))

    assert exit_code == 1
    assert lines[0] == f"Schema not valid, found '1' error(s) in {invalid_schema}"
    assert httpx_mock.get_requests() == []


def test_schema_load_stage_prints_the_path_of_an_invalid_file_unchanged(tmp_path: Path) -> None:
    directory = tmp_path / "[red]"
    directory.mkdir()
    schema_file = directory / "device.json"
    invalid_schema = get_fixtures_dir() / "models" / "non_valid_namespace.json"
    schema_file.write_text(invalid_schema.read_text(encoding="utf-8"), encoding="utf-8")

    exit_code, lines = run_load_stage(str(schema_file))

    assert exit_code == 1
    assert lines[0] == f"Schema not valid, found '1' error(s) in {schema_file}"


@pytest.mark.parametrize("message", ["The value does not match [a-z]", "The value [/red] is not valid"])
def test_schema_load_stage_prints_the_message_of_a_refusal_unchanged(message: str, httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="POST", url=STAGE_URL, status_code=422, json={"data": None, "errors": [{"message": message}]}
    )

    exit_code, lines = run_load_stage(str(VALID_SCHEMA))

    assert exit_code == 1
    assert lines == ["Unable to stage the schema:", f"  {message}"]


@pytest.mark.parametrize("command", ["load", "check"])
def test_schema_command_prints_the_path_of_an_unreadable_file_unchanged(command: str, tmp_path: Path) -> None:
    schema_file = tmp_path / "bad[dcim].yml"
    schema_file.write_text("nodes: [", encoding="utf-8")

    result = runner.invoke(app=app, args=[command, str(schema_file)])

    assert result.exit_code == 1
    assert str(schema_file) in remove_ansi_color(result.stdout)


def test_schema_load_prints_the_path_of_a_loaded_file_unchanged(httpx_mock: HTTPXMock, tmp_path: Path) -> None:
    schema_file = tmp_path / "ok[dcim].json"
    schema_file.write_text(VALID_SCHEMA.read_text(encoding="utf-8"), encoding="utf-8")
    httpx_mock.add_response(
        method="POST",
        url="http://mock/api/schema/load?branch=main",
        json={"hash": "new", "previous_hash": "old", "warnings": []},
    )

    result = runner.invoke(app=app, args=["load", str(schema_file)])

    assert result.exit_code == 0
    assert remove_ansi_color(result.stdout).splitlines()[0] == f" schema '{schema_file}' loaded successfully"


def test_schema_check_prints_the_path_of_a_valid_file_unchanged(httpx_mock: HTTPXMock, tmp_path: Path) -> None:
    schema_file = tmp_path / "ok[dcim].json"
    schema_file.write_text(VALID_SCHEMA.read_text(encoding="utf-8"), encoding="utf-8")
    httpx_mock.add_response(
        method="POST",
        url="http://mock/api/schema/check?branch=main",
        status_code=202,
        json={"diff": {"added": {}, "changed": {}, "removed": {}}, "warnings": []},
    )

    result = runner.invoke(app=app, args=["check", str(schema_file)])

    assert result.exit_code == 0
    assert str(schema_file) in remove_ansi_color(result.stdout)
