from pathlib import Path

import typer
from rich.console import Console
from rich.markup import escape

from ..ctl import config

console = Console()


def load_configuration(value: str) -> str:
    """Load the configuration file using default environment variables or from the specified configuration file."""
    config.SETTINGS.load_and_exit(config_file=value)
    return value


def load_configuration_option(ctx: typer.Context, param: typer.CallbackParam, value: str) -> str:
    """Load the configuration file, which has to exist unless it is the default one."""
    if ctx.resilient_parsing:
        # Shell completion reads the output, so an error message would become a suggestion.
        return value

    source = ctx.get_parameter_source(param.name) if param.name else None
    # Compared by name, because recent Typer releases contain their own copy of the click enum.
    named_by_user = source is not None and source.name in {"COMMANDLINE", "ENVIRONMENT"}
    if named_by_user and not Path(value).is_file():
        console.print(f"[red]Unable to find the configuration file {escape(value)}")
        raise typer.Abort

    return load_configuration(value=value)


CONFIG_PARAM = typer.Option(
    config.DEFAULT_CONFIG_FILE, "--config-file", envvar=config.ENVVAR_CONFIG_FILE, callback=load_configuration_option
)
