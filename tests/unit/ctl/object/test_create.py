"""Unit tests for the ``infrahub object create`` end-user CLI command."""

from __future__ import annotations

import textwrap
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from infrahub_sdk.ctl.cli_commands import app

runner = CliRunner()


def test_create_help() -> None:
    """``object create --help`` exits cleanly and includes usage text."""
    result = runner.invoke(app, ["object", "create", "--help"])
    assert result.exit_code == 0
    assert "kind" in result.stdout.lower() or "Usage" in result.stdout


def test_create_mutual_exclusivity() -> None:
    """Passing both --set and --file exits with a non-zero code."""
    result = runner.invoke(app, ["object", "create", "InfraDevice", "--set", "name=router1", "--file", "objects.yml"])
    assert result.exit_code != 0


def test_create_no_args() -> None:
    """Omitting both --set and --file exits with a non-zero code."""
    result = runner.invoke(app, ["object", "create", "InfraDevice"])
    assert result.exit_code != 0


def test_create_with_set_args() -> None:
    """``object create`` with --set creates a node and prints a confirmation."""
    mock_schema = MagicMock()
    mock_schema.attribute_names = ["name", "description"]
    mock_schema.relationship_names = ["site"]

    mock_node = MagicMock()
    mock_node.id = "test-id-001"
    mock_node.display_label = "router1"
    mock_node.save = AsyncMock()

    mock_client = MagicMock()
    mock_client.schema = MagicMock()
    mock_client.schema.get = AsyncMock(return_value=mock_schema)
    mock_client.create = AsyncMock(return_value=mock_node)

    with patch("infrahub_sdk.ctl.object.create.initialize_client", return_value=mock_client):
        result = runner.invoke(app, ["object", "create", "InfraDevice", "--set", "name=router1"])

    assert result.exit_code == 0, result.stdout
    assert "Saved" in result.stdout
    mock_client.schema.get.assert_awaited_once_with(kind="InfraDevice", branch=None)
    mock_client.create.assert_awaited_once_with(kind="InfraDevice", data={"name": "router1"}, branch=None)
    mock_node.save.assert_awaited_once_with(allow_upsert=True)


def test_create_with_set_args_and_branch() -> None:
    """``object create`` forwards --branch to client calls."""
    mock_schema = MagicMock()
    mock_schema.attribute_names = ["name"]
    mock_schema.relationship_names = []

    mock_node = MagicMock()
    mock_node.id = "test-id-002"
    mock_node.display_label = "router2"
    mock_node.save = AsyncMock()

    mock_client = MagicMock()
    mock_client.schema = MagicMock()
    mock_client.schema.get = AsyncMock(return_value=mock_schema)
    mock_client.create = AsyncMock(return_value=mock_node)

    with patch("infrahub_sdk.ctl.object.create.initialize_client", return_value=mock_client):
        result = runner.invoke(
            app,
            ["object", "create", "InfraDevice", "--set", "name=router2", "--branch", "dev"],
        )

    assert result.exit_code == 0, result.stdout
    mock_client.schema.get.assert_awaited_once_with(kind="InfraDevice", branch="dev")
    mock_client.create.assert_awaited_once_with(kind="InfraDevice", data={"name": "router2"}, branch="dev")


def test_create_with_file() -> None:
    """``object create`` with --file delegates to ObjectFile and prints a confirmation."""
    mock_file = MagicMock()
    mock_file.spec.data = [{"name": "router-a"}, {"name": "router-b"}]
    mock_file.spec.kind = "InfraDevice"
    mock_file.validate_format = AsyncMock()
    mock_file.process = AsyncMock()

    mock_client = MagicMock()

    with (
        patch("infrahub_sdk.ctl.object.create.initialize_client", return_value=mock_client),
        patch(
            "infrahub_sdk.ctl.object.create.ObjectFile.load_from_disk",
            return_value=[mock_file],
        ),
    ):
        result = runner.invoke(app, ["object", "create", "InfraDevice", "--file", "devices.yml"])

    assert result.exit_code == 0, result.stdout
    assert "Saved" in result.stdout
    assert "2" in result.stdout
    assert "InfraDevice" in result.stdout
    mock_file.validate_format.assert_awaited_once_with(client=mock_client, branch=None)
    mock_file.process.assert_awaited_once_with(client=mock_client, branch=None)


def test_create_with_file_multiple_files() -> None:
    """``object create`` with --file processes every file returned by load_from_disk."""

    def make_obj_file(kind: str, count: int) -> MagicMock:
        obj = MagicMock()
        obj.location = Path("multi.yml")
        obj.spec.data = [{"name": f"item-{i}"} for i in range(count)]
        obj.spec.kind = kind
        obj.validate_format = AsyncMock()
        obj.process = AsyncMock()
        return obj

    file_a = make_obj_file("InfraDevice", 2)
    file_b = make_obj_file("InfraDevice", 3)

    mock_client = MagicMock()

    with (
        patch("infrahub_sdk.ctl.object.create.initialize_client", return_value=mock_client),
        patch(
            "infrahub_sdk.ctl.object.create.ObjectFile.load_from_disk",
            return_value=[file_a, file_b],
        ),
    ):
        result = runner.invoke(app, ["object", "create", "InfraDevice", "--file", "multi.yml"])

    assert result.exit_code == 0, result.stdout
    file_a.validate_format.assert_awaited_once()
    file_a.process.assert_awaited_once()
    file_b.validate_format.assert_awaited_once()
    file_b.process.assert_awaited_once()


def test_create_with_file_kind_mismatch() -> None:
    """``object create`` with --file rejects files whose kind doesn't match the positional kind."""
    mock_file = MagicMock()
    mock_file.spec.data = [{"name": "item-0"}]
    mock_file.spec.kind = "InfraPrefix"
    mock_file.validate_format = AsyncMock()
    mock_file.process = AsyncMock()

    mock_client = MagicMock()

    with (
        patch("infrahub_sdk.ctl.object.create.initialize_client", return_value=mock_client),
        patch(
            "infrahub_sdk.ctl.object.create.ObjectFile.load_from_disk",
            return_value=[mock_file],
        ),
    ):
        result = runner.invoke(app, ["object", "create", "InfraDevice", "--file", "prefix.yml"])

    assert result.exit_code != 0
    assert "does not match" in result.stdout


def test_create_invalid_field() -> None:
    """Using --set with an unknown field name exits with a non-zero code."""
    mock_schema = MagicMock()
    mock_schema.attribute_names = ["name", "description"]
    mock_schema.relationship_names = ["site"]

    mock_client = MagicMock()
    mock_client.schema = MagicMock()
    mock_client.schema.get = AsyncMock(return_value=mock_schema)

    with patch("infrahub_sdk.ctl.object.create.initialize_client", return_value=mock_client):
        result = runner.invoke(app, ["object", "create", "InfraDevice", "--set", "nonexistent_field=value"])

    assert result.exit_code != 0


def test_create_multiple_set_args() -> None:
    """``object create`` accepts multiple --set options and passes all fields to the client."""
    mock_schema = MagicMock()
    mock_schema.attribute_names = ["name", "description"]
    mock_schema.relationship_names = []

    mock_node = MagicMock()
    mock_node.id = "test-id-003"
    mock_node.display_label = "router3"
    mock_node.save = AsyncMock()

    mock_client = MagicMock()
    mock_client.schema = MagicMock()
    mock_client.schema.get = AsyncMock(return_value=mock_schema)
    mock_client.create = AsyncMock(return_value=mock_node)

    with patch("infrahub_sdk.ctl.object.create.initialize_client", return_value=mock_client):
        result = runner.invoke(
            app,
            ["object", "create", "InfraDevice", "--set", "name=router3", "--set", "description=core router"],
        )

    assert result.exit_code == 0, result.stdout
    _, call_kwargs = mock_client.create.call_args
    assert call_kwargs["data"] == {"name": "router3", "description": "core router"}


@pytest.mark.parametrize("bad_arg", ["noequals", "=emptykey"])
def test_create_malformed_set_arg(bad_arg: str) -> None:
    """Malformed --set arguments (no ``=`` or empty key) exit with a non-zero code."""
    mock_client = MagicMock()

    with patch("infrahub_sdk.ctl.object.create.initialize_client", return_value=mock_client):
        result = runner.invoke(app, ["object", "create", "InfraDevice", "--set", bad_arg])

    assert result.exit_code != 0


# Regression tests for issue #1398 — see github.com/opsmill/infrahub-sdk-python/issues/1398.
#
# These use a real ObjectFile (not a MagicMock), because the bug lives in the
# `_data`-initialization property of ObjectFile and a bare MagicMock bypasses it.


def _write_tags_yaml(tmp_path: Path, kind: str = "BuiltinTag") -> str:
    path = tmp_path / "tags.yml"
    path.write_text(
        textwrap.dedent(
            f"""\
            ---
            apiVersion: infrahub.app/v1
            kind: Object
            spec:
              kind: {kind}
              data:
                - name: alpha
                - name: beta
            """
        )
    )
    return str(path)


def test_create_with_real_file_validates_content_before_spec(tmp_path: Path) -> None:
    """A valid ``--file`` call must not crash with ``_data hasn't been initialized yet``.

    Regression for https://github.com/opsmill/infrahub-sdk-python/issues/1398.
    """
    file_path = _write_tags_yaml(tmp_path, kind="BuiltinTag")

    async def _noop_validate_format(self: object, client: object, branch: str | None = None) -> None:
        return None

    async def _noop_process(self: object, client: object, branch: str | None = None) -> None:
        return None

    mock_client = MagicMock()

    with (
        patch("infrahub_sdk.ctl.object.create.initialize_client", return_value=mock_client),
        patch("infrahub_sdk.spec.object.ObjectFile.validate_format", _noop_validate_format),
        patch("infrahub_sdk.spec.object.ObjectFile.process", _noop_process),
    ):
        result = runner.invoke(app, ["object", "create", "BuiltinTag", "--file", file_path])

    assert "_data hasn't been initialized yet" not in result.stdout, result.stdout
    assert result.exit_code == 0, result.stdout
    assert "Saved 2 objects of kind BuiltinTag" in result.stdout


def test_create_with_real_file_kind_mismatch_reaches_mismatch_check(tmp_path: Path) -> None:
    """Report kind mismatch instead of the ``_data`` traceback.

    A real file whose ``spec.kind`` differs from the positional argument must
    print the mismatch error, not crash in ``obj_file.spec``. Regression for
    https://github.com/opsmill/infrahub-sdk-python/issues/1398.
    """
    file_path = _write_tags_yaml(tmp_path, kind="BuiltinTag")

    mock_client = MagicMock()

    with patch("infrahub_sdk.ctl.object.create.initialize_client", return_value=mock_client):
        result = runner.invoke(app, ["object", "create", "InfraDevice", "--file", file_path])

    assert result.exit_code != 0, result.stdout
    assert "_data hasn't been initialized yet" not in result.stdout, result.stdout
    assert "does not match positional kind 'InfraDevice'" in result.stdout


def test_create_with_real_file_invalid_object_file_handles_cleanly(tmp_path: Path) -> None:
    """An invalid object file must exit cleanly, with no unhandled traceback.

    Regression for https://github.com/opsmill/infrahub-sdk-python/issues/1398.
    """
    file_path = tmp_path / "bad.yml"
    # Missing required ``kind`` field triggers ValidationError during validate_content().
    file_path.write_text(
        textwrap.dedent(
            """\
            ---
            apiVersion: infrahub.app/v1
            spec:
              kind: BuiltinTag
              data:
                - name: alpha
            """
        )
    )

    mock_client = MagicMock()

    with patch("infrahub_sdk.ctl.object.create.initialize_client", return_value=mock_client):
        result = runner.invoke(app, ["object", "create", "BuiltinTag", "--file", str(file_path)])

    assert result.exit_code != 0, result.stdout
    assert "Traceback" not in result.stdout, result.stdout
    assert "Error:" in result.stdout


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        pytest.param("", "Invalid YAML/JSON file", id="empty"),
        pytest.param("kind: [Object\n", "Invalid YAML/JSON file", id="malformed"),
        pytest.param("- name: alpha\n", "Input should be a valid dictionary", id="not-a-mapping"),
    ],
)
def test_create_with_unloadable_file_reports_readable_error(tmp_path: Path, content: str, expected: str) -> None:
    """A file with no usable content must name the problem instead of printing a traceback."""
    file_path = tmp_path / "bad.yml"
    file_path.write_text(content)

    with patch("infrahub_sdk.ctl.object.create.initialize_client", return_value=MagicMock()):
        result = runner.invoke(app, ["object", "create", "BuiltinTag", "--file", str(file_path)])

    assert result.exit_code == 1, result.stdout
    assert "Traceback" not in result.stdout, result.stdout
    assert expected in result.stdout


@pytest.mark.parametrize("value", ["[prod]", "[/bold]"])
def test_create_with_invalid_file_prints_bracketed_value_verbatim(tmp_path: Path, value: str) -> None:
    """Rich must not drop ``[prod]`` as a style tag, nor fail on ``[/bold]`` as an unmatched closing tag."""
    file_path = tmp_path / "bad.yml"
    file_path.write_text(f'apiVersion: infrahub.app/v1\nkind: "{value}"\nspec: {{}}\n')

    with patch("infrahub_sdk.ctl.object.create.initialize_client", return_value=MagicMock()):
        result = runner.invoke(app, ["object", "create", "BuiltinTag", "--file", str(file_path)])

    assert result.exit_code == 1, result.stdout
    assert "Traceback" not in result.stdout, result.stdout
    assert f"'{value}'" in result.stdout
