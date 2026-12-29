"""The commands that print a generated text print it without a change."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest
from typer.testing import CliRunner

from infrahub_sdk.ctl.cli_commands import app

if TYPE_CHECKING:
    from pathlib import Path

    from pytest_httpx import HTTPXMock

runner = CliRunner()

REPOSITORY_CONFIG = """---
queries:
  - {name: tags, file_path: tags.gql}
jinja2_transforms:
  - {name: result, query: tags, template_path: result.j2}
python_transforms:
  - {name: result, class_name: Result, file_path: result_transform.py}
"""

TRANSFORM = """import json
from pathlib import Path

from infrahub_sdk.transforms import InfrahubTransform


class Result(InfrahubTransform):
    query = "tags"

    async def transform(self, data):
        return json.loads(Path("result.json").read_text(encoding="utf-8"))
"""

SCHEMA = """---
version: "1.0"
nodes:
  - name: Device
    namespace: Demo
    attributes:
      - {name: name, kind: Text}
"""


@dataclass
class ResultCase:
    name: str
    text: str


RESULT_CASES = [
    ResultCase(name="section-in-brackets", text="[defaults]\ntimeout = 30"),
    ResultCase(name="path-in-brackets", text="path [/etc/hosts]"),
    ResultCase(name="long-line", text="servers = " + ",".join(str(number) for number in range(200))),
    ResultCase(name="ipv6-address-with-emoji-code", text="address 2001:db8:a:1::1/64"),
    ResultCase(name="tab", text="interface eth0\n\tmtu 9000"),
    ResultCase(name="escape-sequence", text="\x1b[1mbanner\x1b[0m"),
]


@pytest.fixture
def repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, httpx_mock: HTTPXMock) -> Path:
    (tmp_path / ".infrahub.yml").write_text(REPOSITORY_CONFIG, encoding="utf-8")
    (tmp_path / "tags.gql").write_text("query tags { BuiltinTag { count } }", encoding="utf-8")
    (tmp_path / "result_transform.py").write_text(TRANSFORM, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("INFRAHUB_DEFAULT_BRANCH_FROM_GIT", "false")
    httpx_mock.add_response(
        method="POST",
        url="http://mock/graphql/main",
        json={"data": {"BuiltinTag": {"count": 0}}},
        is_reusable=True,
    )
    return tmp_path


@pytest.mark.parametrize("command", ["render", "transform"])
@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in RESULT_CASES])
def test_prints_the_text_that_out_writes(repository: Path, case: ResultCase, command: str) -> None:
    (repository / "result.j2").write_text(case.text, encoding="utf-8")
    (repository / "result.json").write_text(json.dumps(case.text), encoding="utf-8")

    printed = runner.invoke(app, [command, "result"])
    saved = runner.invoke(app, [command, "result", "--out", "result.txt"])

    assert printed.stdout == case.text
    assert printed.stdout_bytes == (repository / "result.txt").read_bytes()
    assert (printed.exit_code, saved.exit_code) == (0, 0)


def test_transform_prints_valid_json(repository: Path) -> None:
    data = {"description": "a long description " * 20, "path": "[/etc/hosts]"}
    (repository / "result.json").write_text(json.dumps(data), encoding="utf-8")

    result = runner.invoke(app, ["transform", "result"])

    assert result.exit_code == 0
    assert json.loads(result.stdout) == data


def test_protocols_prints_the_code_that_out_writes(tmp_path: Path) -> None:
    schema = tmp_path / "schema.yml"
    schema.write_text(SCHEMA, encoding="utf-8")

    printed = runner.invoke(app, ["protocols", "--schemas", str(schema), "--out", ""])
    saved = runner.invoke(app, ["protocols", "--schemas", str(schema), "--out", str(tmp_path / "protocols.py")])

    assert (printed.exit_code, saved.exit_code) == (0, 0)
    assert printed.stdout == (tmp_path / "protocols.py").read_text(encoding="utf-8")
