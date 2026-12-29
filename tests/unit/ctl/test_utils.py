import json
import sys
from dataclasses import dataclass
from io import StringIO
from pathlib import Path
from typing import Any

import httpx
import pytest
import typer
from rich.console import Console
from typer.testing import CliRunner

from infrahub_sdk.async_typer import AsyncTyper
from infrahub_sdk.ctl.utils import (
    catch_exception,
    display_object_validate_format_error,
    handle_exception,
    parse_cli_vars,
    print_graphql_errors,
    print_graphql_query_errors,
    print_unchanged,
)
from infrahub_sdk.exceptions import (
    AuthenticationError,
    BranchNotFoundError,
    NodeNotFoundError,
    SchemaNotFoundError,
    TrackingGroupCleanupError,
    ValidationError,
    authentication_error_from_response,
    graphql_error_from_response,
)
from infrahub_sdk.spec.menu import MenuFile
from tests.helpers.cli import remove_ansi_color
from tests.helpers.fixtures import read_fixture

runner = CliRunner()

FIXTURE_SUBDIR = "error_catalogue"


def rendered(recorder: Console) -> str:
    return remove_ansi_color(recorder.file.getvalue())  # type: ignore[attr-defined]


def recording_console() -> Console:
    """A console that captures its output instead of writing it to the terminal."""
    return Console(record=True, file=StringIO(), width=200)


def load_envelope(name: str) -> dict[str, Any]:
    return json.loads(read_fixture(file_name=name, fixture_subdir=FIXTURE_SUBDIR))


def rendered_for(exc: Exception) -> str:
    """Drive the ladder and return what the user would have seen.

    The exit code is asserted rather than matched on: `typer.Exit` carries no message for `match=` to
    read, so the code is the only thing that confirms the ladder exited the way it was asked to.
    """
    console = recording_console()

    with pytest.raises(typer.Exit) as exc_info:
        handle_exception(exc=exc, console=console, exit_code=1)

    assert exc_info.value.exit_code == 1
    return rendered(console)


def test_catch_exception_async_passes_through_typer_exit() -> None:
    console = Console()
    app = AsyncTyper()

    @app.command()
    @catch_exception(console=console)
    async def fail() -> None:
        console.print("human-readable failure message")
        raise typer.Exit(1)

    result = runner.invoke(app, [])
    stdout = remove_ansi_color(result.stdout)

    assert result.exit_code == 1
    assert "human-readable failure message" in stdout
    assert "Traceback" not in stdout
    assert "Error: 1" not in stdout


@dataclass
class ControlFlowCase:
    name: str
    exc: Exception
    exit_code: int
    stderr: str


CONTROL_FLOW_CASES = [
    ControlFlowCase(name="abort", exc=typer.Abort(), exit_code=1, stderr="Aborted"),
    ControlFlowCase(
        name="bad-parameter",
        exc=typer.BadParameter("wrong [value]"),
        exit_code=2,
        stderr="Invalid value: wrong [value]",
    ),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in CONTROL_FLOW_CASES])
def test_catch_exception_leaves_an_exception_of_the_command_line_to_typer(case: ControlFlowCase) -> None:
    app = AsyncTyper()

    @app.command()
    @catch_exception(console=Console())
    def fail() -> None:
        raise case.exc

    result = runner.invoke(app, [])

    assert result.exit_code == case.exit_code
    assert case.stderr in result.stderr
    assert not result.stdout


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in CONTROL_FLOW_CASES])
def test_catch_exception_async_leaves_an_exception_of_the_command_line_to_typer(case: ControlFlowCase) -> None:
    app = AsyncTyper()

    @app.command()
    @catch_exception(console=Console())
    async def fail() -> None:
        raise case.exc

    result = runner.invoke(app, [])

    assert result.exit_code == case.exit_code
    assert case.stderr in result.stderr
    assert not result.stdout


def test_print_graphql_errors_renders_the_server_errors() -> None:
    console = recording_console()

    print_graphql_errors(
        console=console,
        errors=[{"message": "boom", "path": ["TestPerson"]}],
        fallback="never reached",
    )

    output = rendered(console)
    assert "boom" in output
    assert "TestPerson" in output
    assert "never reached" not in output


def test_print_graphql_errors_degrades_to_the_fallback() -> None:
    """An envelope whose entries did not match the declared shape must not exit silently."""
    console = recording_console()

    print_graphql_errors(console=console, errors=[], fallback="the raw payload the server sent")

    assert "the raw payload the server sent" in rendered(console)


def test_print_graphql_query_errors_reports_every_error() -> None:
    console = recording_console()
    exc = graphql_error_from_response(errors=[{"message": "first", "locations": [{"line": 1}]}, {"message": "second"}])

    print_graphql_query_errors(console=console, exc=exc)

    output = rendered(console)
    assert "2 error(s) occurred" in output
    assert "Message: first" in output
    assert "'line': 1" in output
    assert "Message: second" in output


def test_print_graphql_query_errors_keeps_the_branch_hint() -> None:
    """The hint reads the server's message, since a bare string never survives into `errors`."""
    console = recording_console()
    exc = graphql_error_from_response(errors=[{"message": "Branch: does-not-exist not found"}])

    print_graphql_query_errors(console=console, exc=exc)

    assert "you can specify a different branch with --branch" in rendered(console)


def test_print_graphql_query_errors_degrades_to_the_exception_message() -> None:
    console = recording_console()
    exc = graphql_error_from_response(errors=["a bare string where an array belongs"], query="query { x }")

    print_graphql_query_errors(console=console, exc=exc)

    output = rendered(console)
    assert "a bare string where an array belongs" in output
    assert "0 error(s)" not in output


class TestHandleExceptionLadder:
    """Asserts the rendering each class reaches, rather than reading the order off the source."""

    def test_a_node_lookup_miss_is_not_rendered_as_a_graphql_failure(self) -> None:
        """Re-rooting puts this class under `GraphQLError`, whose branch would print an error list."""
        output = rendered_for(NodeNotFoundError(identifier={"name": ["john"]}, node_type="TestPerson"))

        assert "Error: " in output
        assert "TestPerson" in output
        assert "error(s) occurred" not in output

    def test_a_schema_lookup_miss_keeps_its_own_rendering(self) -> None:
        output = rendered_for(SchemaNotFoundError(identifier="TestPerson"))

        assert "Error: Unable to find the schema 'TestPerson'." in output

    def test_a_catalogued_graphql_failure_names_the_code_and_the_server_message(self) -> None:
        envelope = load_envelope("graphql_uniqueness_violation.json")
        exc = graphql_error_from_response(errors=envelope["errors"], query="mutation { TestPersonCreate }")

        output = rendered_for(exc)

        assert "UNIQUENESS_VIOLATION" in output
        assert "already has name" in output
        assert "mutation { TestPersonCreate }" not in output

    def test_a_single_error_keeps_the_path_naming_the_failed_operation(self) -> None:
        """The coded line has nowhere to put the path, so the error list still has to render."""
        envelope = load_envelope("graphql_uniqueness_violation.json")
        exc = graphql_error_from_response(errors=envelope["errors"])

        output = rendered_for(exc)

        assert "TestPersonCreate" in output, "the path tells the user which operation failed"

    def test_the_governing_message_is_not_printed_twice(self) -> None:
        output = rendered_for(
            graphql_error_from_response(errors=load_envelope("graphql_uniqueness_violation.json")["errors"])
        )

        assert output.count("already has name") == 1

    def test_a_catalogued_authentication_failure_is_named_rather_than_labelled(self) -> None:
        """Labelling every 401 an authentication failure mislabels PERMISSION_DENIED, so the code wins."""
        request = httpx.Request("POST", "http://mock/graphql/main")
        response = httpx.Response(status_code=401, json=load_envelope("auth_token_expired.json"), request=request)
        exc = authentication_error_from_response(response=response)

        output = rendered_for(exc)

        assert "TOKEN_EXPIRED" in output
        assert "Expired Signature" in output
        assert "Authentication failure" not in output
        assert "extensions" not in output, "an envelope with no path must not render as a raw dict"

    def test_an_uncatalogued_authentication_failure_keeps_todays_rendering(self) -> None:
        """Only errors carrying a code take the new branch; everything else is unchanged."""
        output = rendered_for(AuthenticationError("no token supplied"))

        assert "Authentication failure: no token supplied" in output

    def test_a_branch_lookup_miss_is_not_rendered_as_a_graphql_failure(self) -> None:
        """Re-rooted alongside the other two, so it owes the same rendering as the other two."""
        output = rendered_for(BranchNotFoundError(identifier="does-not-exist"))

        assert "Error: Unable to find the branch 'does-not-exist' in the Database." in output
        assert "error(s) occurred" not in output

    def test_a_server_message_is_not_read_as_console_markup(self) -> None:
        """Rich eats anything shaped like a tag, and a branch name in brackets is exactly that."""
        exc = graphql_error_from_response(
            errors=[{"message": "Branch [main] does not exist", "extensions": {"code": "BRANCH_NOT_FOUND"}}]
        )

        output = rendered_for(exc)

        assert "Branch [main] does not exist" in output

    def test_every_server_error_is_rendered_not_just_the_governing_one(self) -> None:
        """The code names the first error only, so the rest must still reach the user."""
        envelope = load_envelope("graphql_multiple_errors.json")
        exc = graphql_error_from_response(errors=envelope["errors"])

        output = rendered_for(exc)

        assert "SCHEMA_NOT_FOUND" in output
        assert "first failure" in output
        assert "second failure" in output
        assert "third failure" in output

    def test_an_undescribed_error_without_a_path_keeps_its_raw_entry(self) -> None:
        """A validation error carries `locations` and no `path`, and those coordinates are the point.

        Undescribed rendering is unchanged by this feature, so the whole entry still prints.
        """
        exc = graphql_error_from_response(
            errors=[{"message": "Cannot query field 'nope'.", "locations": [{"line": 1, "column": 9}]}],
            query="query { nope }",
        )

        output = rendered_for(exc)

        assert "'line': 1" in output
        assert "'column': 9" in output

    def test_a_validation_error_the_server_could_not_describe_keeps_its_coordinates(self) -> None:
        """The shape a real server sends: coded `UNDEFINED_ERROR`, with `locations` and no `path`.

        Keying the coded branch on `code is not None` sent this down it and dropped the coordinates,
        under a headline that named nothing.
        """
        exc = graphql_error_from_response(
            errors=[
                {
                    "message": "Cannot query field 'nope' on type 'Query'.",
                    "locations": [{"line": 1, "column": 9}],
                    "extensions": {"code": "UNDEFINED_ERROR", "http_status": 500, "data": {}},
                },
                {
                    "message": "Cannot query field 'alsonope' on type 'Query'.",
                    "locations": [{"line": 1, "column": 20}],
                    "extensions": {"code": "UNDEFINED_ERROR", "http_status": 500, "data": {}},
                },
            ],
            query="query { nope alsonope }",
        )

        output = rendered_for(exc)

        assert "'line': 1" in output
        assert "'column': 9" in output
        assert "'column': 20" in output, "every error still renders, not just the governing one"
        # The code still appears inside each raw entry; what it must not be is a headline of its own.
        assert "UNDEFINED_ERROR" not in [line.strip() for line in output.splitlines()], (
            "a code that describes nothing must not be the line naming the failure"
        )

    def test_a_lookup_miss_message_is_not_read_as_console_markup(self) -> None:
        """The branch name arrives in brackets, which rich reads as a style tag and deletes."""
        output = rendered_for(BranchNotFoundError(identifier="main", message="Not found on the server [main]"))

        assert "Not found on the server [main]" in output

    def test_an_authentication_message_is_not_read_as_console_markup(self) -> None:
        output = rendered_for(AuthenticationError("rejected by [proxy-01]"))

        assert "rejected by [proxy-01]" in output

    def test_a_null_path_does_not_render_as_the_word_none(self) -> None:
        exc = graphql_error_from_response(
            errors=[{"message": "boom", "path": None, "extensions": {"code": "UNIQUENESS_VIOLATION"}}]
        )

        output = rendered_for(exc)

        assert "boom" in output
        assert "None" not in output

    def test_an_uncatalogued_graphql_failure_still_renders_the_server_errors(self) -> None:
        exc = graphql_error_from_response(errors=[{"message": "boom", "path": ["TestPerson"]}])

        output = rendered_for(exc)

        assert "boom" in output
        assert "TestPerson" in output

    def test_a_tracking_group_cleanup_failure_lists_every_member_and_reason(self) -> None:
        """A refused cleanup names each surviving node and why, and its reason is not read as markup."""
        failures = {
            "17d5e3f4-1a2b-4c6d-8e9f-0a1b2c3d4e5f": "Cannot delete BuiltinTag [blue]",
            "28e6f405-2b3c-4d7e-9fa0-1b2c3d4e5f60": "Cannot delete TestingPerson, a mandatory relationship points at it",
        }

        output = rendered_for(TrackingGroupCleanupError(failures=failures))

        assert "Unused tracking group members that could not be deleted" in output
        for node_id, reason in failures.items():
            assert node_id in output
            assert reason in output
        assert "Traceback" not in output


def test_catch_exception_sync_passes_through_typer_exit() -> None:
    console = Console()
    app = typer.Typer()

    @app.command()
    @catch_exception(console=console)
    def fail() -> None:
        console.print("human-readable failure message")
        raise typer.Exit(1)

    result = runner.invoke(app, [])
    stdout = remove_ansi_color(result.stdout)

    assert result.exit_code == 1
    assert "human-readable failure message" in stdout
    assert "Traceback" not in stdout
    assert "Error: 1" not in stdout


def test_catch_exception_adds_no_traceback_when_a_command_aborts_after_its_message() -> None:
    console = Console()
    app = typer.Typer()

    @app.command()
    @catch_exception(console=console)
    def fail() -> None:
        console.print("human-readable failure message")
        raise typer.Abort from None

    result = runner.invoke(app, [])
    stdout = remove_ansi_color(result.stdout)

    assert result.exit_code == 1
    assert "human-readable failure message" in stdout
    assert "Traceback" not in stdout


def test_display_object_validate_format_error_keeps_brackets() -> None:
    menu = MenuFile(location=Path("menus/[main].yml"), content={})
    error = ValidationError(
        identifier="menus/[main].yml",
        messages=["spec | Input should be a valid dictionary, received '[/devices]' (dict_type)"],
    )
    console = recording_console()
    display_object_validate_format_error(file=menu, error=error, console=console)

    assert rendered(console) == (
        " File 'menus/[main].yml' is not valid!\n"
        " spec | Input should be a valid dictionary, received '[/devices]' (dict_type)\n"
    )


@dataclass
class CliVarsCase:
    name: str
    variables: list[str] | None
    expected: dict[str, str]


CLI_VARS_CASES = [
    CliVarsCase(name="none", variables=None, expected={}),
    CliVarsCase(name="two-variables", variables=["site=atl1", "role=leaf"], expected={"site": "atl1", "role": "leaf"}),
    CliVarsCase(name="equals-sign-in-value", variables=["description=mtu=9000"], expected={"description": "mtu=9000"}),
    CliVarsCase(name="value-ends-with-equals-sign", variables=["key=YWJj=="], expected={"key": "YWJj=="}),
    CliVarsCase(name="empty-value", variables=["site="], expected={"site": ""}),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in CLI_VARS_CASES])
def test_parse_cli_vars(case: CliVarsCase) -> None:
    assert parse_cli_vars(case.variables) == case.expected


@pytest.mark.parametrize("variable", ["atl1", "=atl1", ""])
def test_parse_cli_vars_refuses_an_argument_that_is_not_key_value(variable: str) -> None:
    with pytest.raises(typer.BadParameter, match=f"Invalid format '{variable}'"):
        parse_cli_vars(["role=leaf", variable])


@pytest.mark.parametrize("text", ["hostname atl1", "hostname atl1\n"])
def test_print_unchanged_ends_the_last_line_on_a_terminal(
    text: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)

    print_unchanged(text)

    assert capsys.readouterr().out == "hostname atl1\n"
