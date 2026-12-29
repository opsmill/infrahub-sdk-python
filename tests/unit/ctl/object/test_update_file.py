from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from typer.testing import CliRunner

from infrahub_sdk.ctl.cli_commands import app
from tests.helpers.cli import remove_ansi_color

if TYPE_CHECKING:
    from pytest_httpx import HTTPXMock

runner = CliRunner()

VALID_DOCUMENT = b"""apiVersion: infrahub.app/v1
kind: Object
spec:
  kind: BuiltinTag
  data:
    - name: red
"""


@dataclass
class UnreadableObjectFileCase:
    name: str
    content: bytes
    message: str


UNREADABLE_OBJECT_FILE_CASES = [
    UnreadableObjectFileCase(
        name="syntax-error-in-the-second-document",
        content=VALID_DOCUMENT + b"---\nkind: [\n",
        message="Invalid YAML/JSON file (updates.yml)",
    ),
    UnreadableObjectFileCase(name="list", content=b"- red\n", message="Invalid YAML/JSON file (updates.yml)"),
    UnreadableObjectFileCase(
        name="not-utf-8",
        content="kind: é\n".encode("latin-1"),
        message="Unable to read updates.yml with utf-8 encoding (updates.yml)",
    ),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in UNREADABLE_OBJECT_FILE_CASES])
def test_update_with_an_unreadable_file_sends_nothing(
    case: UnreadableObjectFileCase, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, httpx_mock: HTTPXMock
) -> None:
    monkeypatch.chdir(tmp_path)
    Path("updates.yml").write_bytes(case.content)

    result = runner.invoke(app, ["object", "update", "BuiltinTag", "red", "--file", "updates.yml"])

    assert httpx_mock.get_requests() == []
    assert result.exit_code == 1
    output = remove_ansi_color(result.output)
    assert case.message in output
    assert "Traceback" not in output
