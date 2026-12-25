from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from infrahub_sdk.constants import InfrahubClientMode
from infrahub_sdk.exceptions import NodeNotFoundError, TrackingGroupCleanupError
from infrahub_sdk.testing.docker import TestInfrahubDockerClient
from infrahub_sdk.testing.schemas.animal import TESTING_CAT, TESTING_PERSON, SchemaAnimal

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator

    from infrahub_sdk import InfrahubClient, InfrahubClientSync

# Cats are deleted before persons: an animal holds a mandatory relationship to its owner.
TRACKED_KINDS = (TESTING_CAT, TESTING_PERSON, "BuiltinTag", "CoreStandardGroup")


async def _delete_tracked_nodes(client: InfrahubClient, prefixes: tuple[str, ...]) -> None:
    """Delete the nodes and tracking groups a test class left on main."""
    for kind in TRACKED_KINDS:
        for node in await client.filters(kind=kind):
            if str(node.name.value or "").startswith(prefixes):
                await node.delete()


class TestTracking(TestInfrahubDockerClient, SchemaAnimal):
    BRANCH = "tracking-branch01"
    # Naming the tracking identifier keeps the groups these tests create identifiable at teardown,
    # where the client default would bury them among every other run's python-sdk-<hash> groups.
    IDENTIFIER = "tracking-zero-members"
    NAME_PREFIXES = ("Tracking", "tracking-", "BranchTracking", "branch-tracking-", IDENTIFIER)

    @pytest.fixture(scope="class")
    async def base_dataset(self, client: InfrahubClient, load_schema: None) -> AsyncGenerator[None, None]:
        await client.branch.create(branch_name=self.BRANCH)
        yield
        # The branch goes first: what these tests created on it goes with it, so main needs one pass.
        await client.branch.delete(branch_name=self.BRANCH)
        await _delete_tracked_nodes(client=client, prefixes=self.NAME_PREFIXES)

    async def test_zero_member_run_prunes_previous_members(self, client: InfrahubClient, base_dataset: None) -> None:
        person_name = "TrackingZeroMemberPerson"
        tag_name = "tracking-zero-TAG"
        params = {"person_name": person_name}

        async with client.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True) as clt:
            tag = await clt.create(kind="BuiltinTag", name=tag_name)
            await tag.save(allow_upsert=True)
            person = await clt.create(kind=TESTING_PERSON, name=person_name, tags=[tag])
            await person.save(allow_upsert=True)

        group_name = client.group_context._generate_group_name()
        group = await client.get(kind="CoreStandardGroup", name__value=group_name, include=["members"])
        assert len(group.members.peers) == 2

        # A run that saves nothing must still prune everything the previous run tracked.
        async with client.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True):
            pass

        group = await client.get(kind="CoreStandardGroup", name__value=group_name, include=["members"])
        assert len(group.members.peers) == 0

        with pytest.raises(NodeNotFoundError, match=tag_name):
            await client.get(kind="BuiltinTag", name__value=tag_name)
        with pytest.raises(NodeNotFoundError, match=person_name):
            await client.get(kind=TESTING_PERSON, name__value=person_name)

    async def test_zero_member_run_without_existing_group_creates_nothing(
        self, client: InfrahubClient, base_dataset: None
    ) -> None:
        params = {"person_name": "TrackingNeverAnyMembers"}

        async with client.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True):
            pass

        group_name = client.group_context._generate_group_name()
        with pytest.raises(NodeNotFoundError, match=group_name):
            await client.get(kind="CoreStandardGroup", name__value=group_name)

    async def test_refused_delete_does_not_abort_remaining_reaps(
        self, client: InfrahubClient, base_dataset: None
    ) -> None:
        person_name = "TrackingRefusedPerson"
        doomed_tag_name = "tracking-refused-DOOMED"
        keeper_tag_name = "tracking-refused-KEEPER"
        params = {"person_name": person_name}

        async with client.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True) as clt:
            person = await clt.create(kind=TESTING_PERSON, name=person_name)
            await person.save(allow_upsert=True)
            doomed_tag = await clt.create(kind="BuiltinTag", name=doomed_tag_name)
            await doomed_tag.save(allow_upsert=True)

        group_name = client.group_context._generate_group_name()
        group = await client.get(kind="CoreStandardGroup", name__value=group_name, include=["members"])
        assert len(group.members.peers) == 2

        # An animal outside the tracking group makes its owner undeletable,
        # because Animal.owner is a mandatory relationship.
        cat = await client.create(kind=TESTING_CAT, name="TrackingRefusedCat", breed="Bengal", owner=person)
        await cat.save()

        # Second run saves only a new tag, so the person and the first tag both
        # become reap candidates. The person's delete is refused by the server.
        with pytest.raises(TrackingGroupCleanupError, match="Unable to delete 1 unused member") as exc_info:
            async with client.start_tracking(
                identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True
            ) as clt:
                keeper_tag = await clt.create(kind="BuiltinTag", name=keeper_tag_name)
                await keeper_tag.save(allow_upsert=True)

        assert list(exc_info.value.failures) == [person.id]

        # The refused delete must not prevent the other unused member from being reaped.
        with pytest.raises(NodeNotFoundError, match=doomed_tag_name):
            await client.get(kind="BuiltinTag", name__value=doomed_tag_name)

        # The person survived, and must still be a group member so a later run can retry it.
        await client.get(kind=TESTING_PERSON, name__value=person_name)
        group = await client.get(kind="CoreStandardGroup", name__value=group_name, include=["members"])
        assert sorted(group.members.peer_ids) == sorted([person.id, keeper_tag.id])

    async def test_zero_member_run_keeps_undeletable_member(self, client: InfrahubClient, base_dataset: None) -> None:
        person_name = "TrackingRetryPerson"
        params = {"person_name": person_name}

        async with client.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True) as clt:
            person = await clt.create(kind=TESTING_PERSON, name=person_name)
            await person.save(allow_upsert=True)

        cat = await client.create(kind=TESTING_CAT, name="TrackingRetryCat", breed="Bengal", owner=person)
        await cat.save()

        # A zero-member run now attempts the reap; the person's delete is refused.
        with pytest.raises(TrackingGroupCleanupError, match="Unable to delete 1 unused member"):
            async with client.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True):
                pass

        assert client.mode == InfrahubClientMode.DEFAULT

        group_name = client.group_context._generate_group_name()
        group = await client.get(kind="CoreStandardGroup", name__value=group_name, include=["members"])
        assert group.members.peer_ids == [person.id]

        # Once the blocking node is gone, the next zero-member run reaps the person.
        await client.delete(kind=TESTING_CAT, id=cat.id)
        async with client.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True):
            pass

        group = await client.get(kind="CoreStandardGroup", name__value=group_name, include=["members"])
        assert len(group.members.peers) == 0
        with pytest.raises(NodeNotFoundError, match=person_name):
            await client.get(kind=TESTING_PERSON, name__value=person_name)

    async def test_zero_member_run_prunes_on_the_tracked_branch(
        self, client: InfrahubClient, base_dataset: None
    ) -> None:
        person_name = "BranchTrackingPerson"
        tag_name = "branch-tracking-TAG"
        params = {"person_name": person_name}

        async with client.start_tracking(
            identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True, branch=self.BRANCH
        ) as clt:
            tag = await clt.create(kind="BuiltinTag", name=tag_name, branch=self.BRANCH)
            await tag.save(allow_upsert=True)
            person = await clt.create(kind=TESTING_PERSON, name=person_name, tags=[tag], branch=self.BRANCH)
            await person.save(allow_upsert=True)

        group_name = client.group_context._generate_group_name()
        group = await client.get(
            kind="CoreStandardGroup", name__value=group_name, include=["members"], branch=self.BRANCH
        )
        assert len(group.members.peers) == 2

        # The group belongs to the branch, not to main.
        with pytest.raises(NodeNotFoundError, match=group_name):
            await client.get(kind="CoreStandardGroup", name__value=group_name, branch="main")

        # A zero-member run on the branch must delete the branch's nodes. Deleting on the
        # client default branch instead would not find them and would silently succeed.
        async with client.start_tracking(
            identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True, branch=self.BRANCH
        ):
            pass

        group = await client.get(
            kind="CoreStandardGroup", name__value=group_name, include=["members"], branch=self.BRANCH
        )
        assert len(group.members.peers) == 0

        with pytest.raises(NodeNotFoundError, match=tag_name):
            await client.get(kind="BuiltinTag", name__value=tag_name, branch=self.BRANCH)
        with pytest.raises(NodeNotFoundError, match=person_name):
            await client.get(kind=TESTING_PERSON, name__value=person_name, branch=self.BRANCH)

    async def test_unused_owner_and_animal_are_deleted_in_one_run(
        self, client: InfrahubClient, base_dataset: None
    ) -> None:
        """The person is created first, so the group lists it before the cat that holds it."""
        person_name = "TrackingOrderedPerson"
        params = {"person_name": person_name}

        async with client.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True) as clt:
            person = await clt.create(kind=TESTING_PERSON, name=person_name)
            await person.save(allow_upsert=True)
            cat = await clt.create(kind=TESTING_CAT, name="TrackingOrderedCat", breed="Bengal", owner=person)
            await cat.save(allow_upsert=True)

        group_name = client.group_context._generate_group_name()
        group = await client.get(kind="CoreStandardGroup", name__value=group_name, include=["members"])
        assert group.members.peer_ids == [person.id, cat.id]

        async with client.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True):
            pass

        group = await client.get(kind="CoreStandardGroup", name__value=group_name, include=["members"])
        assert len(group.members.peers) == 0
        with pytest.raises(NodeNotFoundError, match=cat.id):
            await client.get(kind=TESTING_CAT, id=cat.id)
        with pytest.raises(NodeNotFoundError, match=person.id):
            await client.get(kind=TESTING_PERSON, id=person.id)


class TestTrackingSync(TestInfrahubDockerClient, SchemaAnimal):
    BRANCH = "sync-tracking-branch01"
    IDENTIFIER = "sync-tracking-zero-members"
    NAME_PREFIXES = ("SyncTracking", "sync-tracking-", "SyncBranchTracking", "sync-branch-tracking-", IDENTIFIER)

    @pytest.fixture(scope="class")
    async def base_dataset(self, client: InfrahubClient, load_schema: None) -> AsyncGenerator[None, None]:
        await client.branch.create(branch_name=self.BRANCH)
        yield
        # The branch goes first: what these tests created on it goes with it, so main needs one pass.
        await client.branch.delete(branch_name=self.BRANCH)
        await _delete_tracked_nodes(client=client, prefixes=self.NAME_PREFIXES)

    def test_zero_member_run_prunes_previous_members(self, client_sync: InfrahubClientSync, base_dataset: None) -> None:
        person_name = "SyncTrackingZeroMemberPerson"
        tag_name = "sync-tracking-zero-TAG"
        params = {"person_name": person_name}

        with client_sync.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True) as clt:
            tag = clt.create(kind="BuiltinTag", name=tag_name)
            tag.save(allow_upsert=True)
            person = clt.create(kind=TESTING_PERSON, name=person_name, tags=[tag])
            person.save(allow_upsert=True)

        group_name = client_sync.group_context._generate_group_name()
        group = client_sync.get(kind="CoreStandardGroup", name__value=group_name, include=["members"])
        assert len(group.members.peers) == 2

        # A run that saves nothing must still prune everything the previous run tracked.
        with client_sync.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True):
            pass

        group = client_sync.get(kind="CoreStandardGroup", name__value=group_name, include=["members"])
        assert len(group.members.peers) == 0

        with pytest.raises(NodeNotFoundError, match=tag_name):
            client_sync.get(kind="BuiltinTag", name__value=tag_name)
        with pytest.raises(NodeNotFoundError, match=person_name):
            client_sync.get(kind=TESTING_PERSON, name__value=person_name)

    def test_zero_member_run_without_existing_group_creates_nothing(
        self, client_sync: InfrahubClientSync, base_dataset: None
    ) -> None:
        params = {"person_name": "SyncTrackingNeverAnyMembers"}

        with client_sync.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True):
            pass

        group_name = client_sync.group_context._generate_group_name()
        with pytest.raises(NodeNotFoundError, match=group_name):
            client_sync.get(kind="CoreStandardGroup", name__value=group_name)

    def test_refused_delete_does_not_abort_remaining_reaps(
        self, client_sync: InfrahubClientSync, base_dataset: None
    ) -> None:
        person_name = "SyncTrackingRefusedPerson"
        doomed_tag_name = "sync-tracking-refused-DOOMED"
        keeper_tag_name = "sync-tracking-refused-KEEPER"
        params = {"person_name": person_name}

        with client_sync.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True) as clt:
            person = clt.create(kind=TESTING_PERSON, name=person_name)
            person.save(allow_upsert=True)
            doomed_tag = clt.create(kind="BuiltinTag", name=doomed_tag_name)
            doomed_tag.save(allow_upsert=True)

        group_name = client_sync.group_context._generate_group_name()
        group = client_sync.get(kind="CoreStandardGroup", name__value=group_name, include=["members"])
        assert len(group.members.peers) == 2

        # An animal outside the tracking group makes its owner undeletable,
        # because Animal.owner is a mandatory relationship.
        cat = client_sync.create(kind=TESTING_CAT, name="SyncTrackingRefusedCat", breed="Bengal", owner=person)
        cat.save()

        # Second run saves only a new tag, so the person and the first tag both
        # become reap candidates. The person's delete is refused by the server.
        with (
            pytest.raises(TrackingGroupCleanupError, match="Unable to delete 1 unused member") as exc_info,
            client_sync.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True) as clt,
        ):
            keeper_tag = clt.create(kind="BuiltinTag", name=keeper_tag_name)
            keeper_tag.save(allow_upsert=True)

        assert list(exc_info.value.failures) == [person.id]

        # The refused delete must not prevent the other unused member from being reaped.
        with pytest.raises(NodeNotFoundError, match=doomed_tag_name):
            client_sync.get(kind="BuiltinTag", name__value=doomed_tag_name)

        # The person survived, and must still be a group member so a later run can retry it.
        client_sync.get(kind=TESTING_PERSON, name__value=person_name)
        group = client_sync.get(kind="CoreStandardGroup", name__value=group_name, include=["members"])
        assert sorted(group.members.peer_ids) == sorted([person.id, keeper_tag.id])

    def test_zero_member_run_keeps_undeletable_member(
        self, client_sync: InfrahubClientSync, base_dataset: None
    ) -> None:
        person_name = "SyncTrackingRetryPerson"
        params = {"person_name": person_name}

        with client_sync.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True) as clt:
            person = clt.create(kind=TESTING_PERSON, name=person_name)
            person.save(allow_upsert=True)

        cat = client_sync.create(kind=TESTING_CAT, name="SyncTrackingRetryCat", breed="Bengal", owner=person)
        cat.save()

        # A zero-member run now attempts the reap; the person's delete is refused.
        with (
            pytest.raises(TrackingGroupCleanupError, match="Unable to delete 1 unused member"),
            client_sync.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True),
        ):
            pass

        assert client_sync.mode == InfrahubClientMode.DEFAULT

        group_name = client_sync.group_context._generate_group_name()
        group = client_sync.get(kind="CoreStandardGroup", name__value=group_name, include=["members"])
        assert group.members.peer_ids == [person.id]

        # Once the blocking node is gone, the next zero-member run reaps the person.
        client_sync.delete(kind=TESTING_CAT, id=cat.id)
        with client_sync.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True):
            pass

        group = client_sync.get(kind="CoreStandardGroup", name__value=group_name, include=["members"])
        assert len(group.members.peers) == 0
        with pytest.raises(NodeNotFoundError, match=person_name):
            client_sync.get(kind=TESTING_PERSON, name__value=person_name)

    def test_zero_member_run_prunes_on_the_tracked_branch(
        self, client_sync: InfrahubClientSync, base_dataset: None
    ) -> None:
        person_name = "SyncBranchTrackingPerson"
        tag_name = "sync-branch-tracking-TAG"
        params = {"person_name": person_name}

        with client_sync.start_tracking(
            identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True, branch=self.BRANCH
        ) as clt:
            tag = clt.create(kind="BuiltinTag", name=tag_name, branch=self.BRANCH)
            tag.save(allow_upsert=True)
            person = clt.create(kind=TESTING_PERSON, name=person_name, tags=[tag], branch=self.BRANCH)
            person.save(allow_upsert=True)

        group_name = client_sync.group_context._generate_group_name()
        group = client_sync.get(
            kind="CoreStandardGroup", name__value=group_name, include=["members"], branch=self.BRANCH
        )
        assert len(group.members.peers) == 2

        # The sync group lookup must target the branch. Looking on the client default
        # branch would miss this group entirely and skip the cleanup.
        with client_sync.start_tracking(
            identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True, branch=self.BRANCH
        ):
            pass

        group = client_sync.get(
            kind="CoreStandardGroup", name__value=group_name, include=["members"], branch=self.BRANCH
        )
        assert len(group.members.peers) == 0

        with pytest.raises(NodeNotFoundError, match=tag_name):
            client_sync.get(kind="BuiltinTag", name__value=tag_name, branch=self.BRANCH)
        with pytest.raises(NodeNotFoundError, match=person_name):
            client_sync.get(kind=TESTING_PERSON, name__value=person_name, branch=self.BRANCH)

    def test_unused_owner_and_animal_are_deleted_in_one_run(
        self, client_sync: InfrahubClientSync, base_dataset: None
    ) -> None:
        """The person is created first, so the group lists it before the cat that holds it."""
        person_name = "SyncTrackingOrderedPerson"
        params = {"person_name": person_name}

        with client_sync.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True) as clt:
            person = clt.create(kind=TESTING_PERSON, name=person_name)
            person.save(allow_upsert=True)
            cat = clt.create(kind=TESTING_CAT, name="SyncTrackingOrderedCat", breed="Bengal", owner=person)
            cat.save(allow_upsert=True)

        group_name = client_sync.group_context._generate_group_name()
        group = client_sync.get(kind="CoreStandardGroup", name__value=group_name, include=["members"])
        assert group.members.peer_ids == [person.id, cat.id]

        with client_sync.start_tracking(identifier=self.IDENTIFIER, params=params, delete_unused_nodes=True):
            pass

        group = client_sync.get(kind="CoreStandardGroup", name__value=group_name, include=["members"])
        assert len(group.members.peers) == 0
        with pytest.raises(NodeNotFoundError, match=cat.id):
            client_sync.get(kind=TESTING_CAT, id=cat.id)
        with pytest.raises(NodeNotFoundError, match=person.id):
            client_sync.get(kind=TESTING_PERSON, id=person.id)
