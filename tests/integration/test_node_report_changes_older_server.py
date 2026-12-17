from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from infrahub_sdk.exceptions import UndefinedError
from infrahub_sdk.testing.docker import TestInfrahubDockerClient

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from infrahub_sdk import InfrahubClient
    from infrahub_sdk.node import InfrahubNode

# A release whose mutation payloads have no `action` or `affected_nodes` field.
OLDER_INFRAHUB_VERSION = "1.12.6"
TAG_KIND = "BuiltinTag"
NEW_TAG_NAME = "report-changes-new"


class TestReportChangesOnOlderServer(TestInfrahubDockerClient):
    @pytest.fixture(scope="class")
    def infrahub_version(self) -> str:
        return OLDER_INFRAHUB_VERSION

    @pytest.fixture(scope="class")
    async def existing_tag(self, client: InfrahubClient) -> AsyncGenerator[InfrahubNode, None]:
        tag = await client.create(kind=TAG_KIND, name="report-changes-existing")
        await tag.save()
        yield tag
        await tag.delete()

    async def test_save_new_node_with_report_changes_raises_and_writes_nothing(self, client: InfrahubClient) -> None:
        tag = await client.create(kind=TAG_KIND, name=NEW_TAG_NAME)

        with pytest.raises(UndefinedError, match=r"Cannot query field") as exc_info:
            await tag.save(report_changes=True)

        assert [error["message"] for error in exc_info.value.errors] == [
            "Cannot query field 'action' on type 'BuiltinTagCreate'.",
            "Cannot query field 'affected_nodes' on type 'BuiltinTagCreate'.",
        ]
        assert await client.filters(kind=TAG_KIND, name__value=NEW_TAG_NAME) == []

    async def test_delete_with_report_changes_raises_and_keeps_node(
        self, client: InfrahubClient, existing_tag: InfrahubNode
    ) -> None:
        with pytest.raises(UndefinedError, match=r"Cannot query field") as exc_info:
            await existing_tag.delete(report_changes=True)

        assert [error["message"] for error in exc_info.value.errors] == [
            "Cannot query field 'affected_nodes' on type 'BuiltinTagDelete'."
        ]
        stored_tag = await client.get(kind=TAG_KIND, id=existing_tag.id)
        assert stored_tag.id == existing_tag.id
