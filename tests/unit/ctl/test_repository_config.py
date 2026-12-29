from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import pytest
from typer.testing import CliRunner

from infrahub_sdk.ctl.cli_commands import app
from infrahub_sdk.ctl.repository import get_repository_config
from infrahub_sdk.schema.repository import InfrahubRepositoryConfig
from tests.helpers.cli import remove_ansi_color

runner = CliRunner()


@dataclass
class RepositoryConfigFileCase:
    name: str
    text: str


EMPTY_FILE_CASES = [
    RepositoryConfigFileCase(name="no-content", text=""),
    RepositoryConfigFileCase(name="only-comments", text="# queries:\n"),
    RepositoryConfigFileCase(name="only-a-separator", text="---\n"),
]

INVALID_FILE_CASES = [
    RepositoryConfigFileCase(name="list", text="- queries\n"),
    RepositoryConfigFileCase(name="empty-list", text="[]\n"),
    RepositoryConfigFileCase(name="text", text="queries\n"),
    RepositoryConfigFileCase(name="impossible-date", text="queries: 2024-13-45\n"),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in EMPTY_FILE_CASES])
def test_empty_repository_config_file_has_no_entries(case: RepositoryConfigFileCase, tmp_path: Path) -> None:
    config_file = tmp_path / ".infrahub.yml"
    config_file.write_text(case.text, encoding="utf-8")

    assert get_repository_config(config_file) == InfrahubRepositoryConfig()


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in INVALID_FILE_CASES])
def test_invalid_repository_config_file_is_named(
    case: RepositoryConfigFileCase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    Path(".infrahub.yml").write_text(case.text, encoding="utf-8")

    result = runner.invoke(app, ["render", "--list"])

    assert result.exit_code == 1
    assert remove_ansi_color(result.output).splitlines() == ["Cannot parse '.infrahub.yml' content."]
