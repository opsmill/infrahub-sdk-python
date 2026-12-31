from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from infrahub_sdk.exceptions import GraphQLError
from infrahub_sdk.queries import QUERY_RELATIONSHIP_INPUT, relationship_input_is_object
from infrahub_sdk.spec.object import ObjectFile
from infrahub_sdk.testing.docker import TestInfrahubDockerClient
from infrahub_sdk.testing.schemas.car_person import (
    TESTING_CAR,
    TESTING_MANUFACTURER,
    TESTING_PERSON,
    SchemaCarPerson,
)

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from infrahub_sdk import InfrahubClient, InfrahubClientSync
    from infrahub_sdk.node import InfrahubNode, InfrahubNodeSync
    from infrahub_sdk.schema import SchemaRoot


@dataclass
class Fleet:
    emea: InfrahubNode
    apac: InfrahubNode
    admin: InfrahubNode
    joe: InfrahubNode
    jane: InfrahubNode
    maker: InfrahubNode
    red: InfrahubNode
    blue: InfrahubNode


def _ids(nodes: Iterable[Any]) -> list[str]:
    return sorted(node.id for node in nodes)


def _owners(car: InfrahubNode | InfrahubNodeSync) -> dict[str, Any]:
    """The owner state, the owners and the sources of the car, of one attribute and of its relationships."""
    metadata = car.get_node_metadata()
    return {
        "node": (metadata.ownership.state, _ids(metadata.ownership.owners), _ids(metadata.sources)),
        "description": (
            car.description.ownership.state,
            _ids(car.description.ownership.owners),
            _ids(car.description.sources),
        ),
        "owner": (car.owner.ownership.state, _ids(car.owner.ownership.owners), _ids(car.owner.sources)),
        "manufacturer": (
            car.manufacturer.ownership.state,
            _ids(car.manufacturer.ownership.owners),
            _ids(car.manufacturer.sources),
        ),
        "tags": (car.tags.ownership.state, _ids(car.tags.ownership.owners), _ids(car.tags.sources)),
    }


async def _read(client: InfrahubClient, car: InfrahubNode) -> InfrahubNode:
    return await client.get(kind=TESTING_CAR, id=car.id, include=["tags"], include_owners=True)


class TestNodeOwners(TestInfrahubDockerClient, SchemaCarPerson):
    @pytest.fixture(scope="class")
    async def fleet(self, default_branch: str, client: InfrahubClient, schema_base: SchemaRoot) -> Fleet:
        response = await client.execute_graphql(query=QUERY_RELATIONSHIP_INPUT)
        if not relationship_input_is_object(response):
            pytest.skip("Requires an Infrahub server that takes each relationship as an object")

        await client.schema.wait_until_converged(branch=default_branch)
        loaded = await client.schema.load(
            schemas=[schema_base.to_schema_dict()], branch=default_branch, wait_until_converged=True
        )
        assert loaded.errors == {}

        async def create(kind: str, name: str) -> InfrahubNode:
            node = await client.create(kind=kind, name=name)
            await node.save()
            return node

        return Fleet(
            emea=await create("CoreAccountGroup", "dc-emea"),
            apac=await create("CoreAccountGroup", "dc-apac"),
            admin=await client.get(kind="CoreAccount", name__value="admin"),
            joe=await create(TESTING_PERSON, "Joe"),
            jane=await create(TESTING_PERSON, "Jane"),
            maker=await create(TESTING_MANUFACTURER, "Mercedes"),
            red=await create("BuiltinTag", "red"),
            blue=await create("BuiltinTag", "blue"),
        )

    @pytest.fixture(scope="class")
    async def car(self, client: InfrahubClient, fleet: Fleet) -> InfrahubNode:
        car = await client.create(
            kind=TESTING_CAR,
            name="A1",
            color="black",
            description={"value": "First car", "owners": [fleet.emea], "sources": [fleet.admin]},
            owner={"peer": fleet.joe, "owners": [fleet.emea]},
            manufacturer=fleet.maker,
            tags={"peers": [fleet.red], "owners": []},
            node_metadata={"owners": [fleet.emea], "sources": [fleet.admin]},
        )
        await car.save()
        return car

    async def test_create_with_owners_and_sources(
        self, client: InfrahubClient, fleet: Fleet, car: InfrahubNode
    ) -> None:
        emea, admin = fleet.emea.id, fleet.admin.id

        stored = await _read(client, car)

        assert _owners(stored) == {
            "node": ("OWNERS", [emea], [admin]),
            "description": ("OWNERS", [emea], [admin]),
            "owner": ("OWNERS", [emea], []),
            "manufacturer": ("INHERIT", [emea], []),
            "tags": ("NO_OWNER", [], []),
        }
        assert stored.owner.id == fleet.joe.id
        assert _ids(stored.tags.peers) == [fleet.red.id]

    async def test_all_and_filters_read_the_owners(
        self, client: InfrahubClient, fleet: Fleet, car: InfrahubNode
    ) -> None:
        from_all = await client.all(kind=TESTING_CAR, include_owners=True)
        from_filters = await client.filters(kind=TESTING_CAR, name__value="A1", include_owners=True)
        by_default = await client.get(kind=TESTING_CAR, id=car.id)

        assert _ids(from_all[0].get_node_metadata().ownership.owners) == [fleet.emea.id]
        assert _ids(from_filters[0].description.ownership.owners) == [fleet.emea.id]
        assert by_default.description.ownership is None

    async def test_save_without_assignment_keeps_the_owners(
        self, client: InfrahubClient, fleet: Fleet, car: InfrahubNode
    ) -> None:
        before = _owners(await _read(client, car))

        fetched = await _read(client, car)
        fetched.color.value = "white"
        await fetched.save()

        assert _owners(await _read(client, car)) == before

    async def test_owners_given_back_as_they_were_read_keep_the_owner_state(
        self, client: InfrahubClient, fleet: Fleet, car: InfrahubNode
    ) -> None:
        node = await _read(client, car)
        before = _owners(node)
        assert {state for state, _, _ in before.values()} == {"OWNERS", "INHERIT", "NO_OWNER"}

        node.set_owners(node.get_node_metadata().ownership.owners)
        for field in (node.description, node.owner, node.manufacturer, node.tags):
            field.set_owners(field.ownership.owners)
        await node.save()

        assert _owners(await _read(client, car)) == before

    async def test_update_assigned_owners_and_sources(
        self, client: InfrahubClient, fleet: Fleet, car: InfrahubNode
    ) -> None:
        apac, admin = fleet.apac.id, fleet.admin.id
        node = await client.get(kind=TESTING_CAR, id=car.id)
        node.description.set_owners([fleet.apac])
        node.owner.set_owners([])
        node.manufacturer = {"owners": [fleet.apac.id]}
        node.tags.set_owners(None)
        node.tags.set_sources([fleet.admin])
        node.set_owners([{"hfid": ["dc-apac"], "kind": "CoreAccountGroup"}])
        node.set_sources([])

        await node.save()

        stored = await _read(client, car)
        assert _owners(stored) == {
            "node": ("OWNERS", [apac], []),
            "description": ("OWNERS", [apac], [admin]),
            "owner": ("NO_OWNER", [], []),
            "manufacturer": ("OWNERS", [apac], []),
            "tags": ("INHERIT", [apac], [admin]),
        }
        assert stored.owner.id == fleet.joe.id
        assert stored.manufacturer.id == fleet.maker.id
        assert _ids(stored.tags.peers) == [fleet.red.id]

    async def test_new_peers_keep_the_relationship_owners(
        self, client: InfrahubClient, fleet: Fleet, car: InfrahubNode
    ) -> None:
        node = await client.get(kind=TESTING_CAR, id=car.id)
        node.tags.set_owners([fleet.emea])
        await node.save()

        node = await client.get(kind=TESTING_CAR, id=car.id, include=["tags"])
        node.tags.add(fleet.blue)
        await node.save()

        stored = await _read(client, car)
        assert _ids(stored.tags.peers) == sorted([fleet.red.id, fleet.blue.id])
        assert _owners(stored)["tags"] == ("OWNERS", [fleet.emea.id], [fleet.admin.id])

    async def test_new_peer_keeps_the_relationship_owners(
        self, client: InfrahubClient, fleet: Fleet, car: InfrahubNode
    ) -> None:
        other_maker = await client.create(kind=TESTING_MANUFACTURER, name="Audi")
        await other_maker.save()
        node = await _read(client, car)
        node.manufacturer.set_owners([fleet.apac])
        node.manufacturer = other_maker
        await node.save()

        stored = await _read(client, car)
        assert stored.manufacturer.id == other_maker.id
        assert _owners(stored)["manufacturer"] == ("OWNERS", [fleet.apac.id], [])

    async def test_profile_gives_owners_to_its_nodes(self, client: InfrahubClient, fleet: Fleet) -> None:
        profile = await client.create(
            kind=f"Profile{TESTING_MANUFACTURER}",
            profile_name="emea",
            node_metadata={"target_owners": [fleet.emea]},
        )
        await profile.save()
        maker = await client.create(kind=TESTING_MANUFACTURER, name="Fiat", profiles=[profile])
        await maker.save()

        stored = await client.get(kind=TESTING_MANUFACTURER, id=maker.id, include_owners=True)

        ownership = stored.get_node_metadata().ownership
        assert (ownership.state, ownership.origin, _ids(ownership.owners)) == ("INHERIT", "PROFILE", [fleet.emea.id])

    async def test_profile_gives_owners_and_sources_to_fields_of_its_nodes(
        self, client: InfrahubClient, fleet: Fleet
    ) -> None:
        profile = await client.create(
            kind=f"Profile{TESTING_MANUFACTURER}",
            profile_name="apac",
            description="Managed by APAC",
            node_metadata={
                "target_owners": [fleet.emea],
                "target_field_owners": [
                    {"field": "description", "owners": [fleet.apac]},
                    {"field": "customers", "owners": []},
                ],
                "target_field_sources": [{"field": "description", "sources": [fleet.admin]}],
            },
        )
        await profile.save()
        maker = await client.create(kind=TESTING_MANUFACTURER, name="Skoda", profiles=[profile])
        await maker.save()

        stored = await client.get(kind=TESTING_MANUFACTURER, id=maker.id, include=["customers"], include_owners=True)

        assert _ids(stored.get_node_metadata().ownership.owners) == [fleet.emea.id]
        assert stored.description.value == "Managed by APAC"
        assert (stored.description.ownership.origin, _ids(stored.description.ownership.owners)) == (
            "PROFILE",
            [fleet.apac.id],
        )
        assert fleet.admin.id in _ids(stored.description.sources)
        assert _ids(stored.customers.ownership.owners) == []

    async def test_upsert_with_owners(self, client: InfrahubClient, fleet: Fleet, car: InfrahubNode) -> None:
        node = await client.create(
            kind=TESTING_CAR,
            name="A1",
            color="red",
            description={"value": "Upserted", "owners": []},
            owner=fleet.joe,
            manufacturer={"peer": fleet.maker, "owners": None},
            node_metadata={"owners": [], "sources": [fleet.admin]},
        )

        await node.save(allow_upsert=True)

        assert node.id == car.id
        stored = _owners(await _read(client, car))
        assert stored["node"] == ("NO_OWNER", [], [fleet.admin.id])
        assert stored["description"] == ("NO_OWNER", [], [fleet.admin.id])
        assert stored["manufacturer"] == ("INHERIT", [], [])

    async def test_owner_on_the_link_to_a_peer_is_refused(self, client: InfrahubClient, fleet: Fleet) -> None:
        node = await client.create(
            kind=TESTING_CAR,
            name="B1",
            color="black",
            owner={"id": fleet.jane.id, "_relation__owner": fleet.emea.id},
            manufacturer=fleet.maker,
        )

        with pytest.raises(GraphQLError, match="Links have no owners"):
            await node.save()

    def test_sync_client(self, client_sync: InfrahubClientSync, fleet: Fleet) -> None:
        emea, admin = fleet.emea.id, fleet.admin.id
        node = client_sync.create(
            kind=TESTING_CAR,
            name="C1",
            color="black",
            description={"value": "Sync car", "owners": [emea], "sources": [admin]},
            owner={"id": fleet.jane.id, "is_protected": True, "owners": [emea]},
            manufacturer=fleet.maker.id,
            tags={"peers": [fleet.red.id], "owners": []},
            node_metadata={"owners": [emea], "sources": [admin]},
        )
        node.save()

        created = client_sync.get(kind=TESTING_CAR, id=node.id, include=["tags"], include_owners=True)
        assert _owners(created) == {
            "node": ("OWNERS", [emea], [admin]),
            "description": ("OWNERS", [emea], [admin]),
            "owner": ("OWNERS", [emea], []),
            "manufacturer": ("INHERIT", [emea], []),
            "tags": ("NO_OWNER", [], []),
        }

        created.description.set_owners(None)
        created.owner.set_owners([])
        created.set_owners(None)
        created.save()

        updated = _owners(client_sync.get(kind=TESTING_CAR, id=node.id, include=["tags"], include_owners=True))
        assert updated["node"] == ("INHERIT", [], [admin])
        assert updated["description"] == ("INHERIT", [], [admin])
        assert updated["owner"] == ("NO_OWNER", [], [])

    async def test_object_file_with_owners(self, client: InfrahubClient, fleet: Fleet, tmp_path: Path) -> None:
        admin = {"kind": "CoreAccount", "hfid": ["admin"]}
        content = {
            "apiVersion": "infrahub.app/v1",
            "kind": "Object",
            "spec": {
                "kind": TESTING_MANUFACTURER,
                "data": [
                    {
                        "name": "Renault",
                        "node_metadata": {"owners": ["dc-emea", admin], "sources": [admin]},
                        "description": {"value": "From a file", "owners": []},
                        "customers": {"owners": ["dc-apac"]},
                    }
                ],
            },
        }
        path = tmp_path / "manufacturer.yml"
        path.write_text(yaml.safe_dump(content), encoding="utf-8")
        object_file = ObjectFile.load_from_disk(paths=[path])[0]

        await object_file.validate_format(client=client)
        await object_file.process(client=client)

        stored = await client.get(
            kind=TESTING_MANUFACTURER, name__value="Renault", include=["customers"], include_owners=True
        )
        metadata = stored.get_node_metadata()
        assert _ids(metadata.ownership.owners) == sorted([fleet.emea.id, fleet.admin.id])
        assert _ids(metadata.sources) == [fleet.admin.id]
        assert stored.description.ownership.state == "NO_OWNER"
        assert _ids(stored.customers.ownership.owners) == [fleet.apac.id]
