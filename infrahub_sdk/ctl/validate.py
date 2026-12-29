from __future__ import annotations

import sys
from pathlib import Path

import typer
import ujson
from graphql import GraphQLSyntaxError, OperationDefinitionNode, OperationType, parse
from rich.console import Console
from rich.markup import escape

from ..async_typer import AsyncTyper
from ..ctl.client import initialize_client_sync
from ..ctl.exceptions import QueryNotFoundError
from ..ctl.utils import catch_exception, find_graphql_query, parse_cli_vars, print_graphql_query_errors
from ..exceptions import GraphQLError
from ..schema import validate_schema as validate_schema_offline
from ..utils import write_to_file
from ..yaml import SchemaFile
from .parameters import CONFIG_PARAM
from .utils import load_yamlfile_from_disk_and_exit

app = AsyncTyper()
console = Console()


@app.callback()
def callback() -> None:
    """Helper to validate the format of various files."""


@app.command(name="schema")
@catch_exception(console=console)
async def validate_schema(schema: Path, _: str = CONFIG_PARAM) -> None:
    """Validate the format of a schema file either in JSON or YAML."""
    schema_data = load_yamlfile_from_disk_and_exit(paths=[schema], file_type=SchemaFile, console=console)
    if not schema_data:
        console.print(f"[red]Unable to find {schema}")
        raise typer.Exit(1)

    has_error = False
    for schema_file in schema_data:
        result = validate_schema_offline(schema=schema_file.payload)

        for warning in result.warnings:
            console.print(f"[yellow]{escape(warning.message)}")

        if result.valid:
            continue

        has_error = True
        document = str(schema_file.location)
        if schema_file.multiple_documents:
            document += f" [{schema_file.document_position}]"
        console.print(f"[red]Schema not valid, found {len(result.errors)} error(s) in {escape(document)}")
        for error in result.errors:
            console.print(f"  {escape(error.message)}")

    if has_error:
        raise typer.Exit(1)

    console.print("[green]Schema is valid !!")


def _exit_unless_only_queries(name: str, query: str) -> None:
    """Exit when the document has a syntax error or an operation that is not a query."""
    try:
        document = parse(query)
    except GraphQLSyntaxError as exc:
        console.print(f"[red]Unable to validate '{escape(name)}': {escape(str(exc))}")
        raise typer.Exit(1) from exc

    for definition in document.definitions:
        if isinstance(definition, OperationDefinitionNode) and definition.operation != OperationType.QUERY:
            console.print(
                f"[red]Unable to validate '{escape(name)}': the file contains a {definition.operation.value} "
                "and this command only runs queries."
            )
            raise typer.Exit(1)


@app.command(name="graphql-query")
@catch_exception(console=console)
def validate_graphql(
    query: str,
    variables: list[str] | None = typer.Argument(
        None, help="Variables to pass along with the query. Format key=value key=value."
    ),
    debug: bool = typer.Option(False, help="Display more troubleshooting information."),
    branch: str = typer.Option(None, help="Branch on which to validate the GraphQL Query."),
    _: str = CONFIG_PARAM,
    out: str = typer.Option(None, help="Path to a file to save the result."),
) -> None:
    """Validate the format of a GraphQL Query stored locally by executing it on a remote GraphQL endpoint.

    A file that contains a mutation or a subscription is refused and nothing is executed.
    """
    try:
        query_str = find_graphql_query(query)
    except QueryNotFoundError:
        console.print(f"[red]Unable to find the GraphQL Query : {query}")
        sys.exit(1)

    _exit_unless_only_queries(name=query, query=query_str)

    console.print(f"[purple]Query '{query}' will be validated on branch '{branch}'.")

    variables_dict = parse_cli_vars(variables)

    client = initialize_client_sync()

    if not branch:
        branch = client.config.default_infrahub_branch

    try:
        response = client.execute_graphql(
            query=query_str,
            branch_name=branch,
            variables=variables_dict,
        )
    except GraphQLError as exc:
        print_graphql_query_errors(console=console, exc=exc)
        sys.exit(1)

    console.print("[green] Query executed successfully.")

    if debug:
        console.print("-" * 40)
        console.print(f"Response for GraphQL Query {query}")
        console.print(response)
        console.print("-" * 40)

    if out:
        json_string = ujson.dumps(response, indent=2, sort_keys=True)
        write_to_file(Path(out), json_string)
