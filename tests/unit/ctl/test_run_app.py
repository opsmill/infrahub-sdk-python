from __future__ import annotations

from typing import TYPE_CHECKING

from typer.testing import CliRunner

from infrahub_sdk.ctl.cli_commands import app

if TYPE_CHECKING:
    from pathlib import Path

runner = CliRunner()


def test_run_names_the_script_and_the_reason_when_the_script_cannot_be_loaded(tmp_path: Path) -> None:
    script = tmp_path / "script_with_a_missing_import.py"
    script.write_text("import a_module_that_is_not_installed\n", encoding="utf-8")

    result = runner.invoke(app, ["run", str(script)])

    output = result.output.replace("\n", "")
    assert result.exit_code == 1
    assert f"Unable to Load the Python script at {script}" in output
    assert "No module named 'a_module_that_is_not_installed'" in output
    assert "Traceback" not in output


def test_run_names_the_method_that_the_script_does_not_have(tmp_path: Path) -> None:
    script = tmp_path / "script_without_the_method.py"
    script.write_text("async def run(client, log, branch):\n    pass\n", encoding="utf-8")

    result = runner.invoke(app, ["run", str(script), "--method", "deploy"])

    output = result.output.replace("\n", "")
    assert result.exit_code == 1
    assert f"Unable to Load the method deploy in the Python script at {script}" in output
    assert "Traceback" not in output


def test_run_gives_the_script_the_whole_value_of_a_variable(tmp_path: Path) -> None:
    script = tmp_path / "script_that_prints_its_variables.py"
    script.write_text("async def run(client, log, branch, **variables):\n    print(variables)\n", encoding="utf-8")

    result = runner.invoke(app, ["run", str(script), "description=mtu=9000"])

    assert result.exit_code == 0
    assert result.stdout == "{'description': 'mtu=9000'}\n"


def test_run_refuses_a_variable_that_is_not_key_value(tmp_path: Path) -> None:
    script = tmp_path / "script_that_must_not_run.py"
    script.write_text("async def run(client, log, branch, **variables):\n    print('script ran')\n", encoding="utf-8")

    result = runner.invoke(app, ["run", str(script), "site", "atl1"])

    assert result.exit_code == 2
    assert "Invalid format 'site'. Expected key=value." in result.stderr
    assert "script ran" not in result.output
