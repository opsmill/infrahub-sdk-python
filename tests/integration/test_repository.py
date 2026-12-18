from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest
from dulwich import porcelain
from dulwich.objects import Commit
from typer.testing import CliRunner

from infrahub_sdk.ctl import config
from infrahub_sdk.ctl.cli_commands import app
from infrahub_sdk.ctl.parameters import load_configuration
from infrahub_sdk.testing.docker import TestInfrahubDockerClient
from infrahub_sdk.testing.repository import GitRepo, GitRepoType
from infrahub_sdk.utils import get_fixtures_dir
from tests.helpers.utils import strip_color

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path

    from infrahub_sdk import InfrahubClient, InfrahubClientSync

runner = CliRunner()

SERVER_DEFAULT_REFERENCE = "main"
EXPLICIT_REFERENCE = "develop"


class TestInfrahubRepository(TestInfrahubDockerClient):
    @pytest.fixture(scope="class")
    def ctl_client_config(self, client: InfrahubClient) -> Generator[None, None, None]:
        """Configure the CLI to talk to the test Infrahub instance."""
        load_configuration(value="infrahubctl.toml")
        assert config.SETTINGS._settings
        original_server_address = config.SETTINGS._settings.server_address
        config.SETTINGS._settings.server_address = client.config.address
        original_username = os.environ.get("INFRAHUB_USERNAME")
        original_password = os.environ.get("INFRAHUB_PASSWORD")
        try:
            if client.config.username and client.config.password:
                os.environ["INFRAHUB_USERNAME"] = client.config.username
                os.environ["INFRAHUB_PASSWORD"] = client.config.password
            yield
        finally:
            config.SETTINGS._settings.server_address = original_server_address
            if original_username is not None:
                os.environ["INFRAHUB_USERNAME"] = original_username
            else:
                os.environ.pop("INFRAHUB_USERNAME", None)
            if original_password is not None:
                os.environ["INFRAHUB_PASSWORD"] = original_password
            else:
                os.environ.pop("INFRAHUB_PASSWORD", None)

    async def test_add_repository(self, client: InfrahubClient, remote_repos_dir: Path) -> None:
        src_directory = get_fixtures_dir() / "integration/mock_repo"
        repo = GitRepo(name="mock_repo", src_directory=src_directory, dst_directory=remote_repos_dir)
        commit = repo._repo.git[repo._repo.git.head()]
        assert isinstance(commit, Commit)
        assert len(list(repo._repo.git.get_walker())) == 1
        assert commit.message.decode("utf-8") == "First commit"

        response = await repo.add_to_infrahub(client=client)
        assert response.get(f"{repo.type.value}Create", {}).get("ok")

        repos = await client.all(kind=repo.type)
        assert repos

    @pytest.mark.parametrize("read_only", [False, True])
    @pytest.mark.parametrize("ref", [None, EXPLICIT_REFERENCE])
    def test_ctl_repository_add_reference(
        self,
        client_sync: InfrahubClientSync,
        remote_repos_dir: Path,
        ctl_client_config: None,
        read_only: bool,
        ref: str | None,
    ) -> None:
        """`infrahubctl repository add` keeps the server default when `--ref` is omitted.

        The test is synchronous because the CLI command starts its own event loop.
        """
        repo_type = GitRepoType.READ_ONLY if read_only else GitRepoType.INTEGRATED
        name = f"ctl_repo_{'read_only' if read_only else 'integrated'}_{ref or 'default'}"
        repo = GitRepo(
            name=name,
            src_directory=get_fixtures_dir() / "integration/mock_repo",
            dst_directory=remote_repos_dir,
            type=repo_type,
        )
        porcelain.branch_create(repo.repo.git, EXPLICIT_REFERENCE)

        arguments = ["repository", "add", name, f"{repo.remote_directory_name}/{name}"]
        if read_only:
            arguments.append("--read-only")
        if ref is not None:
            arguments.extend(["--ref", ref])

        result = runner.invoke(app=app, args=arguments)
        assert result.exit_code == 0, strip_color(result.stdout)

        node = client_sync.get(kind=repo_type.value, name__value=name)
        reference_attribute = "ref" if read_only else "default_branch"
        assert getattr(node, reference_attribute).value == (ref or SERVER_DEFAULT_REFERENCE)
