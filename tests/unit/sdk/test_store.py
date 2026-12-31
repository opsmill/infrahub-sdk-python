from __future__ import annotations

import gc
import threading
import weakref
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pytest

from infrahub_sdk.exceptions import NodeInvalidError, NodeNotFoundError
from infrahub_sdk.node import InfrahubNode, InfrahubNodeSync
from infrahub_sdk.protocols import BuiltinIPAddressSync, BuiltinIPPrefix
from infrahub_sdk.schema import NodeSchema
from infrahub_sdk.store import NodeStore, NodeStoreBranch, NodeStoreSync, get_schema_name
from infrahub_sdk.transforms import InfrahubTransform

if TYPE_CHECKING:
    from collections.abc import Callable

    from pytest_httpx import HTTPXMock

    from infrahub_sdk.schema import NodeSchemaAPI

    from .conftest import BothClients

client_types = ["standard", "sync"]

LOCATION_ID = "54f3108c-1f21-44c4-93cf-ec5737587b48"


@dataclass
class LocationCopy:
    """One copy of a location to store; it has no human-friendly ID when `location_name` is not set."""

    location_name: str | None = "JFK1"
    id: str | None = LOCATION_ID
    key: str | None = None


def build_location(
    client_type: str, clients: BothClients, schema: NodeSchemaAPI, copy: LocationCopy
) -> InfrahubNode | InfrahubNodeSync:
    data = {"id": copy.id, "name": {"value": copy.location_name}, "type": {"value": "SITE"}}
    if client_type == "standard":
        return InfrahubNode(client=clients.standard, schema=schema, data=data)
    return InfrahubNodeSync(client=clients.sync, schema=schema, data=data)


def build_store(client_type: str) -> NodeStore | NodeStoreSync:
    return NodeStore(default_branch="main") if client_type == "standard" else NodeStoreSync(default_branch="main")


@pytest.mark.parametrize("client_type", client_types)
def test_node_store_set(client_type: str, clients: BothClients, schema_with_hfid: dict[str, NodeSchemaAPI]) -> None:
    if client_type == "standard":
        client = clients.standard
        store = NodeStore(default_branch="main")
        node_class = InfrahubNode
    else:
        client = clients.sync
        store = NodeStoreSync(default_branch="main")
        node_class = InfrahubNodeSync

    data = {
        "name": {"value": "JFK1"},
        "description": {"value": "JFK Airport"},
        "type": {"value": "SITE"},
    }
    node = node_class(client=client, schema=schema_with_hfid["location"], data=data)

    store.set(key="mykey", node=node)

    assert node._internal_id in store._branches[client.default_branch]._objs
    assert "mykey" in store._branches[client.default_branch]._keys
    assert store._branches[client.default_branch]._keys["mykey"] == node._internal_id


@pytest.mark.parametrize("client_type", client_types)
def test_node_store_set_no_hfid(client_type: str, clients: BothClients, location_schema: NodeSchemaAPI) -> None:
    if client_type == "standard":
        client = clients.standard
        store = NodeStore(default_branch="main")
        node_class = InfrahubNode
    else:
        client = clients.sync
        store = NodeStoreSync(default_branch="main")
        node_class = InfrahubNodeSync

    data = {
        "name": {"value": "JFK1"},
        "description": {"value": "JFK Airport"},
        "type": {"value": "SITE"},
    }
    node = node_class(client=client, schema=location_schema, data=data)

    store.set(key="mykey", node=node)

    assert store._branches[client.default_branch]._objs[node._internal_id] == node
    assert node._internal_id in store._branches[client.default_branch]._objs
    assert "mykey" in store._branches[client.default_branch]._keys
    assert store._branches[client.default_branch]._keys["mykey"] == node._internal_id

    branch_name = "mybranch"
    store.set(key="anotherkey", node=node, branch=branch_name)

    assert store._branches[branch_name]._objs[node._internal_id] == node
    assert node._internal_id in store._branches[branch_name]._objs
    assert "anotherkey" in store._branches[branch_name]._keys
    assert store._branches[branch_name]._keys["anotherkey"] == node._internal_id


@pytest.mark.parametrize("client_type", client_types)
def test_node_store_get(client_type: str, clients: BothClients, location_schema: NodeSchemaAPI) -> None:
    if client_type == "standard":
        client = clients.standard
        store = NodeStore(default_branch="main")
        node_class = InfrahubNode
    else:
        client = clients.sync
        store = NodeStoreSync(default_branch="main")
        node_class = InfrahubNodeSync

    data = {
        "id": "54f3108c-1f21-44c4-93cf-ec5737587b48",
        "name": {"value": "JFK1"},
        "description": {"value": "JFK Airport"},
        "type": {"value": "SITE"},
    }
    node = node_class(client=client, schema=location_schema, data=data)

    store.set(key="mykey", node=node)

    assert store.get(key=node._internal_id).id == node.id
    assert store.get(kind="BuiltinLocation", key="mykey").id == node.id
    assert store.get(key="mykey").id == node.id

    assert store.get(kind="BuiltinTest", key="mykey", raise_when_missing=False) is None

    assert store.get(kind="BuiltinLocation", key="anotherkey", raise_when_missing=False) is None
    assert store.get(key="anotherkey", raise_when_missing=False) is None

    with pytest.raises(NodeNotFoundError):
        store.get(kind="BuiltinLocation", key="anotherkey")
    with pytest.raises(NodeNotFoundError):
        store.get(key="anotherkey")
    with pytest.raises(NodeNotFoundError):
        store.get(key="mykey", branch="mybranch")

    with pytest.raises(NodeInvalidError):
        store.get(kind="BuiltinTest", key="mykey")

    store.set(key="mykey", node=node, branch="mybranch")
    assert store.get(key="mykey", branch="mybranch").id == node.id


@pytest.mark.parametrize("client_type", client_types)
def test_node_store_get_with_hfid(
    client_type: str, clients: BothClients, schema_with_hfid: dict[str, NodeSchemaAPI]
) -> None:
    if client_type == "standard":
        client = clients.standard
        store = NodeStore(default_branch="main")
        node_class = InfrahubNode
    else:
        client = clients.sync
        store = NodeStoreSync(default_branch="main")
        node_class = InfrahubNodeSync

    data = {
        "id": "54f3108c-1f21-44c4-93cf-ec5737587b48",
        "name": {"value": "JFK1"},
        "description": {"value": "JFK Airport"},
        "type": {"value": "SITE"},
    }
    node = node_class(client=client, schema=schema_with_hfid["location"], data=data)

    store.set(key="mykey", node=node)

    assert store.get(key=node._internal_id).id == node.id

    assert store.get(kind="BuiltinLocation", key="mykey").id == node.id
    assert store.get(key="mykey").id == node.id
    assert store.get(key="BuiltinLocation__JFK1").id == node.id
    assert store.get(kind="BuiltinLocation", key="JFK1").id == node.id
    assert store.get(key="54f3108c-1f21-44c4-93cf-ec5737587b48").id == node.id

    assert store.get(kind="BuiltinLocation", key="anotherkey", raise_when_missing=False) is None
    assert store.get(key="anotherkey", raise_when_missing=False) is None

    with pytest.raises(NodeNotFoundError):
        store.get(kind="BuiltinLocation", key="anotherkey")
    with pytest.raises(NodeNotFoundError):
        store.get(key="anotherkey")


def test_store_get_schema_name() -> None:
    assert get_schema_name(schema=BuiltinIPPrefix) == BuiltinIPPrefix.__name__
    assert get_schema_name(schema=BuiltinIPAddressSync) == BuiltinIPAddressSync.__name__[:-4]


@dataclass
class FreedCopiesCase:
    name: str
    copies: list[LocationCopy]
    expected_kept: list[int]


FREED_COPIES_CASES = [
    FreedCopiesCase(
        name="same-node-again",
        copies=[LocationCopy(), LocationCopy(), LocationCopy(), LocationCopy()],
        expected_kept=[3],
    ),
    FreedCopiesCase(
        name="newer-copies-without-hfid",
        copies=[
            LocationCopy(),
            LocationCopy(location_name=None),
            LocationCopy(location_name=None),
            LocationCopy(location_name=None),
        ],
        expected_kept=[0, 3],
    ),
    FreedCopiesCase(
        name="key-set-on-the-first-copy",
        copies=[LocationCopy(key="mykey"), LocationCopy(), LocationCopy(), LocationCopy()],
        expected_kept=[0, 3],
    ),
    FreedCopiesCase(
        name="key-set-on-every-copy",
        copies=[LocationCopy(key="mykey"), LocationCopy(key="mykey"), LocationCopy(key="mykey")],
        expected_kept=[2],
    ),
    FreedCopiesCase(
        name="renamed-between-copies",
        copies=[
            LocationCopy(),
            LocationCopy(),
            LocationCopy(location_name="LHR1"),
            LocationCopy(location_name="LHR1"),
        ],
        expected_kept=[1, 3],
    ),
]


@pytest.mark.parametrize("client_type", client_types)
@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in FREED_COPIES_CASES])
def test_node_store_set_frees_copies_that_no_lookup_returns(
    case: FreedCopiesCase, client_type: str, clients: BothClients, schema_with_hfid: dict[str, NodeSchemaAPI]
) -> None:
    store = build_store(client_type)
    stored: list[weakref.ref] = []
    for copy in case.copies:
        node = build_location(client_type, clients, schema=schema_with_hfid["location"], copy=copy)
        store.set(node=node, key=copy.key)
        stored.append(weakref.ref(node))
        del node

    gc.collect()

    assert [position for position, node_ref in enumerate(stored) if node_ref() is not None] == case.expected_kept


@pytest.mark.parametrize("client_type", client_types)
def test_node_store_set_again_does_not_grow_any_dictionary_of_the_store(
    client_type: str, clients: BothClients, schema_with_hfid: dict[str, NodeSchemaAPI]
) -> None:
    store = build_store(client_type)

    def store_copies(number: int) -> dict[str, int]:
        for _ in range(number):
            store.set(
                node=build_location(client_type, clients, schema=schema_with_hfid["location"], copy=LocationCopy())
            )
        attributes = vars(store._branches["main"])
        return {name: len(value) for name, value in attributes.items() if isinstance(value, dict)}

    sizes_after_one_copy = store_copies(1)

    assert store_copies(10) == sizes_after_one_copy


@pytest.mark.parametrize("client_type", client_types)
def test_node_store_set_frees_a_copy_first_stored_without_an_id(
    client_type: str, clients: BothClients, schema_with_hfid: dict[str, NodeSchemaAPI]
) -> None:
    """A node created in a script gets its id when it is saved, and is then stored again."""
    schema = schema_with_hfid["location"]
    store = build_store(client_type)
    created = build_location(client_type, clients, schema=schema, copy=LocationCopy(id=None))
    store.set(node=created)
    created.id = LOCATION_ID
    store.set(node=created)
    created_ref = weakref.ref(created)
    del created

    store.set(node=build_location(client_type, clients, schema=schema, copy=LocationCopy()))
    gc.collect()

    assert created_ref() is None


@pytest.mark.parametrize("client_type", client_types)
async def test_client_all_called_twice_frees_the_nodes_of_the_first_call(
    client_type: str, clients: BothClients, mock_query_repository_page1_1: HTTPXMock
) -> None:
    if client_type == "standard":
        client = clients.standard
        first_call = [weakref.ref(node) for node in await client.all(kind="CoreRepository")]
        second_call = await client.all(kind="CoreRepository")
    else:
        client = clients.sync
        first_call = [weakref.ref(node) for node in client.all(kind="CoreRepository")]
        second_call = client.all(kind="CoreRepository")

    gc.collect()

    assert [node_ref() for node_ref in first_call] == [None, None]
    assert client.store.count() == 2
    assert all(client.store.get(key=node.id) is node for node in second_call)


@dataclass
class CountCase:
    name: str
    copies: list[LocationCopy]
    expected_count: int


COUNT_CASES = [
    CountCase(
        name="distinct-ids",
        copies=[LocationCopy(location_name="JFK1", id="id-1"), LocationCopy(location_name="LHR1", id="id-2")],
        expected_count=2,
    ),
    CountCase(name="two-copies-of-one-id", copies=[LocationCopy(), LocationCopy()], expected_count=1),
    CountCase(
        name="two-copies-of-one-id-both-kept",
        copies=[LocationCopy(key="mykey"), LocationCopy()],
        expected_count=1,
    ),
    CountCase(
        name="nodes-without-an-id",
        copies=[LocationCopy(id=None), LocationCopy(id=None)],
        expected_count=2,
    ),
    CountCase(
        name="with-and-without-an-id",
        copies=[LocationCopy(), LocationCopy(), LocationCopy(location_name="LHR1", id=None)],
        expected_count=2,
    ),
]


@pytest.mark.parametrize("client_type", client_types)
@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in COUNT_CASES])
def test_node_store_count_returns_the_number_of_distinct_nodes(
    case: CountCase, client_type: str, clients: BothClients, schema_with_hfid: dict[str, NodeSchemaAPI]
) -> None:
    store = build_store(client_type)
    for copy in case.copies:
        store.set(
            node=build_location(client_type, clients, schema=schema_with_hfid["location"], copy=copy), key=copy.key
        )

    assert store.count() == case.expected_count


class GuardingLock:
    """Stand-in for the lock of a branch store: the store has its dictionaries only while the lock is held."""

    def __init__(self, branch_store: NodeStoreBranch) -> None:
        self.held = False
        self.times_taken = 0
        self._store_attributes = vars(branch_store)
        self._dictionaries = {name: value for name, value in self._store_attributes.items() if isinstance(value, dict)}
        self._remove_dictionaries()

    def __enter__(self) -> None:
        if self.held:
            raise RuntimeError("the lock is already held")
        self.held = True
        self.times_taken += 1
        self._store_attributes.update(self._dictionaries)

    def __exit__(self, *exc: object) -> None:
        self.held = False
        self._remove_dictionaries()

    def _remove_dictionaries(self) -> None:
        for name in self._dictionaries:
            del self._store_attributes[name]


@dataclass
class LockedCallCase:
    name: str
    call: Callable[[NodeStore | NodeStoreSync, InfrahubNode | InfrahubNodeSync], object]


LOCKED_CALL_CASES = [
    LockedCallCase(name="set", call=lambda store, node: store.set(node=node, key="mykey")),
    LockedCallCase(name="get", call=lambda store, _: store.get(key="JFK1", kind="BuiltinLocation")),
    LockedCallCase(
        name="get-missing-node", call=lambda store, _: store.get(key="anotherkey", raise_when_missing=False)
    ),
    LockedCallCase(name="count", call=lambda store, _: store.count()),
]


@pytest.mark.parametrize("client_type", client_types)
@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in LOCKED_CALL_CASES])
def test_node_store_uses_its_dictionaries_only_while_it_holds_the_branch_lock(
    case: LockedCallCase,
    client_type: str,
    clients: BothClients,
    schema_with_hfid: dict[str, NodeSchemaAPI],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = build_store(client_type)
    node = build_location(client_type, clients, schema=schema_with_hfid["location"], copy=LocationCopy())
    store.set(node=node)
    branch_store = store._branches["main"]
    lock = GuardingLock(branch_store)
    monkeypatch.setattr(branch_store, "_lock", lock)

    case.call(store, node)

    assert lock.times_taken == 1
    assert not lock.held


@pytest.mark.parametrize("client_type", client_types)
def test_node_store_set_computes_the_hfid_before_it_takes_the_branch_lock(
    client_type: str,
    clients: BothClients,
    schema_with_hfid: dict[str, NodeSchemaAPI],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The HFID of a rack contains the name of its location, which is read from the same branch store."""
    client = clients.standard if client_type == "standard" else clients.sync
    client.store.set(
        node=build_location(client_type, clients, schema=schema_with_hfid["location"], copy=LocationCopy())
    )
    rack_data = {
        "id": "rack-1",
        "facility_id": {"value": "R1"},
        "location": {"node": {"id": LOCATION_ID, "__typename": "BuiltinLocation"}},
    }
    rack: InfrahubNode | InfrahubNodeSync
    if client_type == "standard":
        rack = InfrahubNode(client=clients.standard, schema=schema_with_hfid["rack"], data=rack_data)
    else:
        rack = InfrahubNodeSync(client=clients.sync, schema=schema_with_hfid["rack"], data=rack_data)
    branch_store = client.store._branches["main"]
    lock = GuardingLock(branch_store)
    monkeypatch.setattr(branch_store, "_lock", lock)

    client.store.set(node=rack)

    assert lock.times_taken == 2, "one read of the location, then one write of the rack"
    assert client.store.get(key=["R1", "JFK1"], kind="BuiltinRack") is rack


@pytest.mark.parametrize("client_type", client_types)
def test_node_store_can_be_read_by_the_thread_that_already_reads_it(
    client_type: str,
    clients: BothClients,
    schema_with_hfid: dict[str, NodeSchemaAPI],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A signal handler or a finalizer can run in the middle of a store method, and read the same store."""
    store = build_store(client_type)
    node = build_location(client_type, clients, schema=schema_with_hfid["location"], copy=LocationCopy())
    store.set(node=node)
    get_all_kinds = node.get_all_kinds
    found: list[object] = []

    def interrupted_get_all_kinds() -> list[str]:
        found.append(store.get(key=LOCATION_ID))
        return get_all_kinds()

    monkeypatch.setattr(node, "get_all_kinds", interrupted_get_all_kinds)
    reader = threading.Thread(
        target=lambda: found.append(store.get(key=LOCATION_ID, kind="BuiltinLocation")), daemon=True
    )

    reader.start()
    reader.join(timeout=5)

    assert not reader.is_alive(), "the thread waits for a lock that it holds itself"
    assert [found_node is node for found_node in found] == [True, True]


@pytest.mark.parametrize("client_type", client_types)
def test_node_store_keeps_both_nodes_when_two_threads_store_the_first_nodes_of_a_branch(
    client_type: str,
    clients: BothClients,
    schema_with_hfid: dict[str, NodeSchemaAPI],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other thread stores its node after this one found no store for the branch, and before it added one."""
    schema = schema_with_hfid["location"]
    store = build_store(client_type)
    node = build_location(client_type, clients, schema=schema, copy=LocationCopy())
    other_node = build_location(client_type, clients, schema=schema, copy=LocationCopy(location_name="LHR1", id="id-2"))
    other_thread = threading.Thread(target=store.set, kwargs={"node": other_node})

    class InterruptedNodeStoreBranch(NodeStoreBranch):
        def __init__(self, name: str) -> None:
            super().__init__(name=name)
            if threading.current_thread() is not other_thread:
                other_thread.start()
                other_thread.join(timeout=5)

    monkeypatch.setattr("infrahub_sdk.store.NodeStoreBranch", InterruptedNodeStoreBranch)

    store.set(node=node)

    assert store.get(key=LOCATION_ID) is node
    assert store.get(key="id-2") is other_node


@pytest.mark.parametrize("client_type", client_types)
def test_node_store_get_from_an_unknown_branch_does_not_add_the_branch(client_type: str) -> None:
    store = build_store(client_type)

    assert store.get(key="mykey", branch="mybranch", raise_when_missing=False) is None
    with pytest.raises(NodeNotFoundError, match=r"Unable to find the node 'mykey' in the store \(mybranch\)"):
        store.get(key="mykey", branch="mybranch")

    assert store._branches == {}


PERSON_ID = "33333333-3333-3333-3333-333333333333"
CAR_ID = "44444444-4444-4444-4444-444444444444"
TAG_ID = "11111111-1111-1111-1111-111111111111"
GROUP_ID = "22222222-2222-2222-2222-222222222222"


@pytest.fixture
def person_with_cars_schema() -> dict[str, Any]:
    person = NodeSchema(
        name="Person",
        namespace="Testing",
        human_friendly_id=["name__value"],
        attributes=[
            {"name": "name", "kind": "Text", "unique": True},
            {"name": "age", "kind": "Number", "optional": True},
        ],
        relationships=[{"name": "cars", "peer": "TestingCar", "cardinality": "many", "optional": True}],
    ).convert_api()
    car = NodeSchema(
        name="Car",
        namespace="Testing",
        human_friendly_id=["name__value"],
        attributes=[{"name": "name", "kind": "Text", "unique": True}],
        relationships=[{"name": "owner", "peer": "TestingPerson", "cardinality": "one", "optional": True}],
    ).convert_api()
    return {"version": "1.0", "nodes": [person.model_dump(), car.model_dump()]}


class PersonFromStoreTransform(InfrahubTransform):
    query = "person_with_cars"

    async def transform(self, data: dict) -> dict:
        person = self.store.get(key="John", kind="TestingPerson")
        return {"name": person._get_attribute("name").value, "age": person._get_attribute("age").value}


async def test_transform_store_returns_main_node_by_hfid_when_its_peer_references_it_back(
    clients: BothClients, person_with_cars_schema: dict[str, Any]
) -> None:
    """In one response, the car's owner is an id-only copy of the person: it must not hide the person's values."""
    transform = PersonFromStoreTransform(
        client=clients.standard, infrahub_node=InfrahubNode, convert_query_response=True, branch="main"
    )
    transform.client.schema.set_cache(person_with_cars_schema, branch="main")
    data = {
        "TestingPerson": {
            "edges": [
                {
                    "node": {
                        "id": PERSON_ID,
                        "__typename": "TestingPerson",
                        "name": {"value": "John"},
                        "age": {"value": 42},
                        "cars": {
                            "edges": [
                                {
                                    "node": {
                                        "id": CAR_ID,
                                        "__typename": "TestingCar",
                                        "name": {"value": "Volt"},
                                        "owner": {"node": {"id": PERSON_ID, "__typename": "TestingPerson"}},
                                    }
                                }
                            ]
                        },
                    }
                }
            ]
        }
    }

    assert await transform.run(data=data) == {"name": "John", "age": 42}


def _group_with_tag_member_response() -> dict[str, Any]:
    member = {"node": {"id": TAG_ID, "hfid": ["red"], "display_label": "red", "__typename": "BuiltinTag"}}
    return {
        "data": {
            "CoreStandardGroup": {
                "count": 1,
                "edges": [
                    {
                        "node": {
                            "id": GROUP_ID,
                            "display_label": "tracking",
                            "__typename": "CoreStandardGroup",
                            "name": {"value": "tracking"},
                            "members": {"count": 1, "edges": [member]},
                        }
                    }
                ],
            }
        }
    }


@pytest.mark.parametrize("client_type", client_types)
async def test_get_group_with_members_keeps_values_of_node_stored_under_a_key(
    client_type: str, clients: BothClients, schema_query_05_data: dict, httpx_mock: HTTPXMock
) -> None:
    """A group member in the response has no attribute values: it must not replace the node stored under a key."""
    httpx_mock.add_response(method="POST", url="http://mock/graphql/main", json=_group_with_tag_member_response())
    tag_data = {"id": TAG_ID, "name": {"value": "red"}}

    if client_type == "standard":
        client = clients.standard
        client.schema.set_cache(schema=schema_query_05_data, branch="main")
        tag = InfrahubNode(client=client, schema=await client.schema.get(kind="BuiltinTag"), data=tag_data)
        client.store.set(key="red-tag", node=tag)
        await client.get(kind="CoreStandardGroup", name__value="tracking", include=["members"])
    else:
        client = clients.sync
        client.schema.set_cache(schema=schema_query_05_data, branch="main")
        tag = InfrahubNodeSync(client=client, schema=client.schema.get(kind="BuiltinTag"), data=tag_data)
        client.store.set(key="red-tag", node=tag)
        client.get(kind="CoreStandardGroup", name__value="tracking", include=["members"])

    assert client.store.get(key="red-tag")._get_attribute("name").value == "red"


@dataclass
class LookupCase:
    name: str
    copies: list[LocationCopy]
    expected_by_id: int
    expected_by_key: int
    expected_by_hfid: int


LOOKUP_CASES = [
    LookupCase(
        name="newer-copy-with-hfid",
        copies=[LocationCopy(key="mykey"), LocationCopy()],
        expected_by_id=1,
        expected_by_key=0,
        expected_by_hfid=1,
    ),
    LookupCase(
        name="newer-copy-without-hfid",
        copies=[LocationCopy(key="mykey"), LocationCopy(location_name=None)],
        expected_by_id=1,
        expected_by_key=0,
        expected_by_hfid=0,
    ),
    LookupCase(
        name="a-different-copy-for-each-lookup",
        copies=[LocationCopy(key="mykey"), LocationCopy(), LocationCopy(location_name=None)],
        expected_by_id=2,
        expected_by_key=0,
        expected_by_hfid=1,
    ),
    LookupCase(
        name="newer-copy-with-the-same-key",
        copies=[LocationCopy(key="mykey"), LocationCopy(key="mykey", location_name=None)],
        expected_by_id=1,
        expected_by_key=1,
        expected_by_hfid=0,
    ),
    LookupCase(
        name="newer-copy-renamed",
        copies=[LocationCopy(key="mykey"), LocationCopy(location_name="LHR1")],
        expected_by_id=1,
        expected_by_key=0,
        expected_by_hfid=0,
    ),
]


@pytest.mark.parametrize("client_type", client_types)
@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in LOOKUP_CASES])
def test_node_store_get_after_a_newer_copy_arrives(
    case: LookupCase, client_type: str, clients: BothClients, schema_with_hfid: dict[str, NodeSchemaAPI]
) -> None:
    store = build_store(client_type)
    nodes = [
        build_location(client_type, clients, schema=schema_with_hfid["location"], copy=copy) for copy in case.copies
    ]
    for copy, node in zip(case.copies, nodes, strict=True):
        store.set(node=node, key=copy.key)

    assert store.get(key=LOCATION_ID) is nodes[case.expected_by_id]
    assert store.get(key="mykey") is nodes[case.expected_by_key]
    assert store.get(key="JFK1", kind="BuiltinLocation") is nodes[case.expected_by_hfid]


@pytest.mark.parametrize("client_type", client_types)
def test_node_store_keeps_a_node_without_an_id_after_another_node_takes_its_key(
    client_type: str, clients: BothClients, location_schema: NodeSchemaAPI
) -> None:
    store = build_store(client_type)
    nodes = [build_location(client_type, clients, schema=location_schema, copy=LocationCopy(id=None)) for _ in range(2)]
    for node in nodes:
        store.set(node=node, key="mykey")

    assert store.get(key="mykey") is nodes[1]
    assert store.get(key=nodes[0]._internal_id) is nodes[0]
    assert store.count() == 2
