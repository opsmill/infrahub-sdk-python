from pathlib import Path

import pytest
from typer.testing import CliRunner

from infrahub_sdk.ctl.utils import get_fixtures_dir
from infrahub_sdk.ctl.validate import app
from tests.helpers.cli import remove_ansi_color

runner = CliRunner()


def test_validate_schema_valid() -> None:
    fixture_file = get_fixtures_dir() / "models" / "valid_model_01.json"

    result = runner.invoke(app=app, args=["schema", str(fixture_file)])
    assert result.exit_code == 0
    assert "Schema is valid" in result.stdout


def test_validate_schema_empty() -> None:
    fixture_file = get_fixtures_dir() / "models" / "empty.json"

    result = runner.invoke(app=app, args=["schema", str(fixture_file)])
    assert result.exit_code == 1
    assert "Invalid YAML/JSON file" in remove_ansi_color(result.stdout)


def test_validate_schema_non_valid() -> None:
    fixture_file = get_fixtures_dir() / "models" / "non_valid_model_01.json"

    result = runner.invoke(app=app, args=["schema", str(fixture_file)])
    assert result.exit_code == 1
    assert "Schema not valid" in remove_ansi_color(result.stdout)


@pytest.mark.xfail(reason="FIXME: Currently not catching the proper exception")
def test_validate_schema_json_non_valid() -> None:
    fixture_file = get_fixtures_dir() / "models" / "non_valid_json_01.json"

    result = runner.invoke(app=app, args=["schema", str(fixture_file)])
    assert result.exit_code == 1
    assert "Invalid JSON file" in result.stdout


def test_validate_schema_directory_names_every_unreadable_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "date.yml").write_text("version: 2024-13-45\n", encoding="utf-8")
    (tmp_path / "encoding.yml").write_bytes("version: é".encode("latin-1"))
    (tmp_path / "list.yml").write_text("- red\n- blue\n", encoding="utf-8")
    (tmp_path / "syntax.yml").write_text("nodes: [\n", encoding="utf-8")

    result = runner.invoke(app=app, args=["schema", "."])

    assert result.exit_code == 1
    assert remove_ansi_color(result.stdout).splitlines() == [
        "Invalid YAML/JSON file (date.yml)",
        "Unable to read encoding.yml with utf-8 encoding (encoding.yml)",
        "Invalid YAML/JSON file (list.yml)",
        "Invalid YAML/JSON file (syntax.yml)",
    ]


VALID_SCHEMA = """---
version: "1.0"
nodes:
  - name: Device
    namespace: Demo
    attributes:
      - name: name
        kind: Text
"""
INVALID_SCHEMA = VALID_SCHEMA.replace("kind: Text", "kind: Txt")


def test_validate_schema_checks_every_document(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    Path("schema.yml").write_text(VALID_SCHEMA + INVALID_SCHEMA + INVALID_SCHEMA, encoding="utf-8")

    result = runner.invoke(app=app, args=["schema", "schema.yml"])

    assert result.exit_code == 1
    output = remove_ansi_color(result.stdout)
    assert "Schema is valid" not in output
    assert [line for line in output.splitlines() if line.startswith("Schema not valid")] == [
        "Schema not valid, found 1 error(s) in schema.yml [2]",
        "Schema not valid, found 1 error(s) in schema.yml [3]",
    ]


def test_validate_schema_checks_every_file_of_a_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    Path("1_valid.yml").write_text(VALID_SCHEMA, encoding="utf-8")
    Path("2_invalid.yml").write_text(INVALID_SCHEMA, encoding="utf-8")

    result = runner.invoke(app=app, args=["schema", "."])

    assert result.exit_code == 1
    output = remove_ansi_color(result.stdout)
    assert "Schema is valid" not in output
    assert output.splitlines()[0] == "Schema not valid, found 1 error(s) in 2_invalid.yml"


def test_validate_schema_every_document_valid(tmp_path: Path) -> None:
    schema_file = tmp_path / "schema.yml"
    schema_file.write_text(VALID_SCHEMA + VALID_SCHEMA, encoding="utf-8")

    result = runner.invoke(app=app, args=["schema", str(schema_file)])

    assert result.exit_code == 0
    assert remove_ansi_color(result.stdout).splitlines() == ["Schema is valid !!"]
