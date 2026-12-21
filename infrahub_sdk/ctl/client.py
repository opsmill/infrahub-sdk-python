from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .. import InfrahubClient, InfrahubClientSync
from ..config import Config
from ..ctl import config

if TYPE_CHECKING:
    from ..recorder import Recorder


def initialize_client(
    branch: str | None = None,
    identifier: str | None = None,
    timeout: int | None = None,
    max_concurrent_execution: int | None = None,
    retry_on_failure: bool | None = None,
) -> InfrahubClient:
    return InfrahubClient(
        config=_define_config(
            branch=branch,
            identifier=identifier,
            timeout=timeout,
            max_concurrent_execution=max_concurrent_execution,
            retry_on_failure=retry_on_failure,
        )
    )


def initialize_client_sync(
    branch: str | None = None,
    identifier: str | None = None,
    timeout: int | None = None,
    max_concurrent_execution: int | None = None,
    retry_on_failure: bool | None = None,
    *,
    recorder: Recorder | None = None,
) -> InfrahubClientSync:
    return InfrahubClientSync(
        config=_define_config(
            branch=branch,
            identifier=identifier,
            timeout=timeout,
            max_concurrent_execution=max_concurrent_execution,
            retry_on_failure=retry_on_failure,
            recorder=recorder,
        )
    )


def _define_config(
    branch: str | None = None,
    identifier: str | None = None,
    timeout: int | None = None,
    max_concurrent_execution: int | None = None,
    retry_on_failure: bool | None = None,
    *,
    recorder: Recorder | None = None,
) -> Config:
    client_config: dict[str, Any] = {
        "address": config.SETTINGS.active.server_address,
        "insert_tracker": True,
        "identifier": identifier,
    }

    if config.SETTINGS.active.api_token:
        client_config["api_token"] = config.SETTINGS.active.api_token

    if timeout:
        client_config["timeout"] = timeout

    if max_concurrent_execution is not None:
        client_config["max_concurrent_execution"] = max_concurrent_execution

    if retry_on_failure is not None:
        client_config["retry_on_failure"] = retry_on_failure

    if recorder is not None:
        client_config["custom_recorder"] = recorder

    if branch:
        client_config["default_branch"] = branch
        # Overrides INFRAHUB_DEFAULT_BRANCH_FROM_GIT so the requested branch is not replaced by the Git branch.
        client_config["default_branch_from_git"] = False

    return Config(**client_config)
