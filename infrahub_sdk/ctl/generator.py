from __future__ import annotations

import json
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import TYPE_CHECKING

import typer
from rich.console import Console

from ..ctl.client import initialize_client
from ..ctl.repository import find_repository_config_file, get_repository_config
from ..ctl.utils import execute_graphql_query, init_logging, parse_cli_vars
from ..exceptions import ModuleImportError
from ..node import InfrahubNode
from ..recorder import CountingRecorder

if TYPE_CHECKING:
    from collections.abc import Iterator
    from typing import TextIO

    from ..schema.repository import InfrahubRepositoryConfig


@contextmanager
def _open_timing_file(path: Path) -> Iterator[TextIO]:
    output = path.open("w", encoding="utf-8")
    try:
        yield output
    finally:
        try:
            output.close()
        except OSError as exc:
            typer.echo(f"Warning: could not close timing file {path}: {exc}", err=True)


async def run(
    generator_name: str,
    path: str,  # noqa: ARG001
    debug: bool,
    list_available: bool,
    branch: str | None = None,
    variables: list[str] | None = None,
    *,
    timings: bool = False,
    timings_json: Path | None = None,
) -> None:
    init_logging(debug=debug)
    repository_config = get_repository_config(find_repository_config_file())

    if list_available or not generator_name:
        list_generators(repository_config=repository_config)
        return

    with _open_timing_file(timings_json) if timings_json is not None else nullcontext() as timing_file:
        generator_config = repository_config.get_generator_definition(name=generator_name)

        console = Console()
        relative_path = str(generator_config.file_path.parent) if generator_config.file_path.parent != Path() else None

        try:
            generator_class = generator_config.load_class(import_root=str(Path.cwd()), relative_path=relative_path)
        except ModuleImportError as exc:
            console.print(f"[red]{exc.message}")
            raise typer.Exit(1) from exc

        variables_dict = parse_cli_vars(variables)

        client = initialize_client(branch=branch)
        counter = None
        if timings or timing_file is not None:
            counter = CountingRecorder(inner=client.config.custom_recorder)
            client.config.custom_recorder = counter

        if variables_dict:
            label = ",".join(f"{key}={value}" for key, value in variables_dict.items()) if counter is not None else None
            with _target_timing(
                counter=counter,
                generator_name=generator_config.name,
                label=label,
                console=console if timings else None,
                timing_file=timing_file,
            ):
                data = execute_graphql_query(
                    query=generator_config.query,
                    variables_dict=variables_dict,
                    branch=branch,
                    debug=False,
                    repository_config=repository_config,
                    recorder=counter,
                )
                generator = generator_class(
                    query=generator_config.query,
                    client=client,
                    branch=branch or "",
                    params=variables_dict,
                    convert_query_response=generator_config.convert_query_response,
                    execute_in_proposed_change=generator_config.execute_in_proposed_change,
                    execute_after_merge=generator_config.execute_after_merge,
                    infrahub_node=InfrahubNode,
                )
                await generator._init_client.schema.all(branch=generator.branch_name)
                await generator.run(identifier=generator_config.name, data=data)

        else:
            targets = await client.get(
                kind="CoreGroup", branch=branch, include=["members"], name__value=generator_config.targets
            )
            await targets._get_relationship_many(name="members").fetch()

            if not targets._get_relationship_many(name="members").peers:
                console.print(
                    f"[red]No members found within '{generator_config.targets}', not running generator '{generator_name}'"
                )
                return

            for member in targets._get_relationship_many(name="members").peers:
                label = (member.display_label or member.hfid_str or member.id) if counter is not None else None
                with _target_timing(
                    counter=counter,
                    generator_name=generator_config.name,
                    label=label,
                    console=console if timings else None,
                    timing_file=timing_file,
                ):
                    params = await member.peer.extract(params=generator_config.parameters)
                    generator = generator_class(
                        query=generator_config.query,
                        client=client,
                        branch=branch or "",
                        params=params,
                        convert_query_response=generator_config.convert_query_response,
                        execute_in_proposed_change=generator_config.execute_in_proposed_change,
                        execute_after_merge=generator_config.execute_after_merge,
                        infrahub_node=InfrahubNode,
                    )
                    data = execute_graphql_query(
                        query=generator_config.query,
                        variables_dict=params,
                        branch=branch,
                        debug=False,
                        repository_config=repository_config,
                        recorder=counter,
                    )
                    await generator._init_client.schema.all(branch=generator.branch_name)
                    await generator.run(identifier=generator_config.name, data=data)


@contextmanager
def _target_timing(
    counter: CountingRecorder | None,
    generator_name: str,
    label: str | None,
    console: Console | None,
    timing_file: TextIO | None,
) -> Iterator[None]:
    if counter is None:
        yield
        return

    counter.reset()
    start = time.perf_counter()
    succeeded = False
    try:
        yield
        succeeded = True
    finally:
        record = {
            "generator": generator_name,
            "target": label,
            "wall_time_seconds": round(time.perf_counter() - start, 3),
            "http_requests": counter.http_requests,
            "graphql_requests": counter.graphql_requests,
            "succeeded": succeeded,
        }
        if console is not None:
            status = "succeeded" if record["succeeded"] else "failed"
            console.print(
                f"Timing  target={record['target']}  time={record['wall_time_seconds']:.3f}s"
                f"  http_requests={record['http_requests']}  graphql_requests={record['graphql_requests']}  status={status}",
                markup=False,
                highlight=False,
                soft_wrap=True,
            )
        if timing_file is not None:
            try:
                timing_file.write(json.dumps(record) + "\n")
                timing_file.flush()
            except OSError as exc:
                typer.echo(f"Warning: could not write timing for {label}: {exc}", err=True)


def list_generators(repository_config: InfrahubRepositoryConfig) -> None:
    console = Console()
    console.print(f"Generators defined in repository: {len(repository_config.generator_definitions)}")

    for generator in repository_config.generator_definitions:
        console.print(f"{generator.name} ({generator.file_path}::{generator.class_name}) Target: {generator.targets}")
