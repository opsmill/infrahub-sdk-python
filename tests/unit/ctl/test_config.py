from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest
from typer.testing import CliRunner

from infrahub_sdk.ctl import config
from infrahub_sdk.ctl.cli_commands import app
from tests.helpers.cli import remove_ansi_color

runner = CliRunner()

# This command needs no Infrahub server.
COMMAND = ["validate", "schema", "schema.yml"]


@pytest.fixture(autouse=True)
def project_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Run in an empty project, with settings that have not been loaded yet."""
    monkeypatch.setattr(config.SETTINGS, "_settings", None)
    monkeypatch.delenv(config.ENVVAR_CONFIG_FILE, raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "schema.yml").write_text('version: "1.0"\n', encoding="utf-8")
    return tmp_path


def test_config_file_option(project_directory: Path) -> None:
    (project_directory / "production.toml").write_text('server_address = "http://production:8000"\n', encoding="utf-8")

    result = runner.invoke(app, [*COMMAND, "--config-file", "production.toml"])

    assert result.exit_code == 0
    assert config.SETTINGS.active.server_address == "http://production:8000"


def test_config_file_default_is_optional() -> None:
    result = runner.invoke(app, COMMAND)

    assert result.exit_code == 0
    assert config.SETTINGS.active.server_address == "http://localhost:8000"


@dataclass
class MissingConfigFileCase:
    name: str
    config_file: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)


MISSING_CONFIG_FILE_CASES = [
    MissingConfigFileCase(name="option", config_file="prodction.toml", args=["--config-file", "prodction.toml"]),
    MissingConfigFileCase(
        name="option-with-the-default-name", config_file="infrahubctl.toml", args=["--config-file", "infrahubctl.toml"]
    ),
    MissingConfigFileCase(
        name="environment-variable", config_file="prodction.toml", env={"INFRAHUBCTL_CONFIG": "prodction.toml"}
    ),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in MISSING_CONFIG_FILE_CASES])
def test_config_file_named_by_the_user_not_found(case: MissingConfigFileCase) -> None:
    result = runner.invoke(app, [*COMMAND, *case.args], env=case.env)

    assert result.exit_code == 1
    assert f"Unable to find the configuration file {case.config_file}" in remove_ansi_color(result.output)
    assert "Schema is valid" not in result.output


def test_config_file_not_found_is_not_a_shell_completion_suggestion() -> None:
    result = runner.invoke(
        app,
        env={
            "_INFRAHUBCTL_COMPLETE": "complete_bash",
            "COMP_WORDS": "infrahubctl validate schema --config-file prodction.toml --he",
            "COMP_CWORD": "5",
        },
        prog_name="infrahubctl",
    )

    assert result.output.split() == ["--help"]


@dataclass
class UnreadableConfigFileCase:
    name: str
    content: bytes
    message: str


UNREADABLE_CONFIG_FILE_CASES = [
    UnreadableConfigFileCase(
        name="syntax-error",
        content=b"server_address = http://localhost:8000\n",
        message="Configuration file infrahubctl.toml is not valid TOML: Invalid value (at line 1, column 18)",
    ),
    UnreadableConfigFileCase(
        name="not-utf-8",
        content='api_token = "é"\n'.encode("latin-1"),
        message="Configuration file infrahubctl.toml is not valid TOML: 'utf-8' codec can't decode byte 0xe9",
    ),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in UNREADABLE_CONFIG_FILE_CASES])
def test_config_file_is_not_valid_toml(case: UnreadableConfigFileCase, project_directory: Path) -> None:
    (project_directory / config.DEFAULT_CONFIG_FILE).write_bytes(case.content)

    result = runner.invoke(app, COMMAND)

    assert result.exit_code == 1
    assert case.message in remove_ansi_color(result.output)
    # Any other exception would be printed with a traceback.
    assert isinstance(result.exception, SystemExit)
