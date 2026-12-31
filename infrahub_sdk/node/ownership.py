"""Owners and sources of a node, of an attribute and of a relationship."""

from __future__ import annotations

from typing import Any, TypeGuard

OWNERS_KEY = "owners"
SOURCES_KEY = "sources"
OWNERSHIP_KEY = "ownership"
METADATA_NODE_INPUT_KEYS = ("id", "hfid", "kind")
# Only a profile or an object template takes the `target_` keys, which give owners and sources to its nodes.
TARGET_FIELD_KEYS = {"target_field_owners": OWNERS_KEY, "target_field_sources": SOURCES_KEY}
NODE_METADATA_INPUT_KEYS = frozenset({OWNERS_KEY, SOURCES_KEY, "target_owners", "target_sources", *TARGET_FIELD_KEYS})
# A response names the owners `ownership`, but it uses the same names as the input for the sources.
NODE_METADATA_INPUT_ONLY_KEYS = frozenset({OWNERS_KEY, "target_owners", "target_field_owners"})
NODE_METADATA_RESPONSE_KEYS = frozenset(
    {
        "created_at",
        "created_by",
        "updated_at",
        "updated_by",
        "permissions",
        OWNERSHIP_KEY,
        "target_ownership",
        "target_field_ownership",
    }
)
# The keys that only the response of the server has for a relationship.
RELATIONSHIP_RESPONSE_KEYS = frozenset({"node", "edges", OWNERSHIP_KEY})


class MetadataNode:
    """An owner or a source, as the server returns it.

    Attributes:
        id (str | None): The ID of the owner or the source.
        hfid (list[str] | None): Its human-friendly ID.
        kind (str | None): Its kind.
        display_label (str | None): Its display label.
        is_deleted (bool): True when the node was deleted after it was set as an owner or a source.

    """

    def __init__(self, data: dict[str, Any]) -> None:
        """Build a ``MetadataNode`` from raw GraphQL data.

        Args:
            data (dict[str, Any]): Mapping with the ``id``, ``hfid``, ``kind``, ``display_label`` and
                ``is_deleted`` keys.

        """
        self.id: str | None = data.get("id")
        self.hfid: list[str] | None = data.get("hfid")
        self.kind: str | None = data.get("kind")
        self.display_label: str | None = data.get("display_label")
        self.is_deleted: bool = bool(data.get("is_deleted"))

    def __repr__(self) -> str:
        return f"MetadataNode(id={self.id!r}, kind={self.kind!r}, display_label={self.display_label!r})"

    @classmethod
    def _generate_query_data(cls) -> dict[str, Any]:
        return {"id": None, "hfid": None, "kind": None, "display_label": None, "is_deleted": None}


def read_metadata_nodes(data: list[dict[str, Any]] | None) -> tuple[MetadataNode, ...]:
    """Read owners or sources from a response. A tuple, because a save would not send a change made in place."""
    return tuple(MetadataNode(node) for node in data or [])


class Ownership:
    """The owners that apply to a node, to an attribute or to a relationship, and where they come from.

    Attributes:
        state (str | None): What was set on the item itself: ``INHERIT``, ``OWNERS`` or ``NO_OWNER``.
        origin (str | None): Where the owners that apply come from, such as ``SELF``, ``OBJECT``, ``PARENT``,
            ``PROFILE`` or ``TEMPLATE``. ``None`` when no owner applies.
        origin_node (MetadataNode | None): The node that holds the owners that apply.
        owners (tuple[MetadataNode, ...]): The owners that apply, own or inherited.

    """

    def __init__(self, data: dict[str, Any]) -> None:
        """Build an ``Ownership`` from raw GraphQL data.

        Args:
            data (dict[str, Any]): Mapping with the ``state``, ``origin``, ``origin_node`` and ``owners`` keys.

        """
        self.state: str | None = data.get("state")
        self.origin: str | None = data.get("origin")
        origin_node = data.get("origin_node")
        self.origin_node: MetadataNode | None = MetadataNode(origin_node) if origin_node else None
        self.owners = read_metadata_nodes(data.get("owners"))

    def __repr__(self) -> str:
        return f"Ownership(state={self.state!r}, origin={self.origin!r}, owners={self.owners!r})"

    @classmethod
    def _generate_query_data(cls) -> dict[str, Any]:
        return {
            "state": None,
            "origin": None,
            "origin_node": MetadataNode._generate_query_data(),
            "owners": MetadataNode._generate_query_data(),
        }


def owners_query_data() -> dict[str, Any]:
    """Return the query fields that read the owners and the sources of a node, an attribute or a relationship."""
    return {OWNERSHIP_KEY: Ownership._generate_query_data(), SOURCES_KEY: MetadataNode._generate_query_data()}


def metadata_node_input(item: Any) -> dict[str, Any]:
    """Convert one owner or one source to the form of the mutation input.

    Raises:
        ValueError: If ``item`` has no ID, and no human-friendly ID with a kind.

    """
    if isinstance(item, str) and item:
        return {"id": item}
    if isinstance(item, dict):
        reference = {key: item[key] for key in METADATA_NODE_INPUT_KEYS if item.get(key) is not None}
    else:
        reference = {"id": getattr(item, "id", None), "hfid": getattr(item, "hfid", None)}
        kind = item.get_kind() if hasattr(item, "get_kind") else getattr(item, "kind", None)
        reference["kind"] = kind if isinstance(kind, str) else None
    if reference.get("id"):
        return {"id": reference["id"]}
    if reference.get("hfid") and reference.get("kind"):
        hfid = reference["hfid"]
        return {"hfid": list(hfid) if isinstance(hfid, (list, tuple)) else [hfid], "kind": reference["kind"]}
    raise ValueError(
        f"{item!r} cannot be an owner or a source: give a node, an ID, or a dict with 'id' or with 'hfid' and 'kind'"
    )


def metadata_nodes_input(value: Any, name: str) -> list[dict[str, Any]] | None:
    """Convert a list of owners or sources to the form of the mutation input. ``None`` stays ``None``.

    Raises:
        TypeError: If ``value`` is neither ``None`` nor a list or a tuple.

    """
    if value is None:
        return None
    if not isinstance(value, (list, tuple)):
        raise TypeError(f"{name} must be a list or None, not {type(value).__name__}")
    return [metadata_node_input(item) for item in value]


def field_metadata_nodes_input(value: Any, name: str) -> list[dict[str, Any]]:
    """Convert the owners or the sources that a profile or an object template gives to the fields of its nodes.

    Raises:
        TypeError: If ``value`` is not a list or a tuple.
        ValueError: If an entry does not have exactly the name of a field and its owners or its sources.

    """
    if not isinstance(value, (list, tuple)):
        raise TypeError(f"{name} must be a list, not {type(value).__name__}")
    nodes_key = TARGET_FIELD_KEYS[name]
    for entry in value:
        # The server ignores an entry without owners or sources.
        if not isinstance(entry, dict) or set(entry) != {"field", nodes_key}:
            raise ValueError(f"Each entry of {name} must be a dict with 'field' and '{nodes_key}', not {entry!r}")
    return [
        {"field": entry["field"], nodes_key: metadata_nodes_input(entry[nodes_key], name=nodes_key)} for entry in value
    ]


def mark_as_response(data: Any) -> Any:
    """Add an empty ``ownership`` to sources that a query read alone, so that they are not taken as an assignment."""
    sources_keys = {SOURCES_KEY, "target_sources", "target_field_sources"}
    if isinstance(data, dict) and sources_keys & data.keys() and OWNERSHIP_KEY not in data:
        return {**data, OWNERSHIP_KEY: None}
    return data


def is_owners_input(data: Any) -> TypeGuard[dict[str, Any]]:
    """Return whether the data of a relationship gives only owners or sources, and no peer."""
    return isinstance(data, dict) and bool(data) and set(data) <= {OWNERS_KEY, SOURCES_KEY}


def is_node_metadata_input(data: Any) -> TypeGuard[dict[str, Any]]:
    """Return whether the ``node_metadata`` of a node gives owners or sources to send.

    Raises:
        ValueError: If the data is not a response of the server and has a key that is not an input.

    """
    if not isinstance(data, dict) or not data:
        return False
    if NODE_METADATA_RESPONSE_KEYS & data.keys() and not NODE_METADATA_INPUT_ONLY_KEYS & data.keys():
        return False
    if unknown := sorted(data.keys() - NODE_METADATA_INPUT_KEYS):
        raise ValueError(
            f"node_metadata takes only {', '.join(sorted(NODE_METADATA_INPUT_KEYS))}, not {', '.join(unknown)}"
        )
    return True


class OwnersAndSources:
    """The owners and the sources of one attribute or one relationship.

    Attributes:
        ownership (Ownership | None): The owners that apply and where they come from, when they were fetched.
        owners (tuple[MetadataNode, ...] | None): The owners assigned, else the owners that apply when they were
            fetched.
        sources (tuple[MetadataNode, ...] | None): The sources assigned, else the sources that were fetched.
        pending (dict[str, list[dict[str, Any]] | None]): The assigned owners and sources, which the next save sends.
            A value read from the server is not in it, so a save does not make inherited owners own owners.

    """

    def __init__(self, on_peer_of_many: bool = False) -> None:
        """Start with nothing fetched and nothing assigned.

        Args:
            on_peer_of_many (bool): Whether this is for one peer of a relationship of cardinality many, which has no
                owners and no sources of its own.

        """
        self.ownership: Ownership | None = None
        self.owners: tuple[MetadataNode, ...] | None = None
        self.sources: tuple[MetadataNode, ...] | None = None
        self.pending: dict[str, list[dict[str, Any]] | None] = {}
        self._on_peer_of_many = on_peer_of_many

    def assign(self, name: str, value: Any) -> None:
        """Set the owners or the sources that the next save sends.

        Raises:
            ValueError: If the value is on a peer of a relationship of cardinality many, or gives ``None`` as sources.

        """
        if self._on_peer_of_many:
            raise ValueError(f"A peer has no {name}: give the {name} to the relationship, next to its peers")
        if name == SOURCES_KEY and value is None:
            raise ValueError("sources must be a list: use an empty list to give no source")
        nodes = metadata_nodes_input(value, name=name)
        self.pending[name] = nodes
        setattr(self, name, None if nodes is None else read_metadata_nodes(nodes))

    def load(self, data: dict[str, Any]) -> None:
        """Read the owners and the sources of a response, or take those that a user gave.

        Raises:
            ValueError: If the data holds both ``ownership``, which a response gives, and ``owners``, which sets them.

        """
        if OWNERSHIP_KEY not in data:
            for name in (OWNERS_KEY, SOURCES_KEY):
                if name in data:
                    self.assign(name, data[name])
            return
        if OWNERS_KEY in data:
            raise ValueError(
                "Give 'owners' to set the owners: 'ownership' is what the server returns, it cannot be set"
            )
        # The server can return no ownership next to the sources, which are still what it stores, not a new value.
        ownership = data[OWNERSHIP_KEY]
        self.ownership = Ownership(ownership) if isinstance(ownership, dict) else None
        self.owners = self.ownership.owners if self.ownership else None
        self.sources = read_metadata_nodes(data.get(SOURCES_KEY))

    def load_relationship(self, data: Any, peer_key: str) -> Any:
        """Load the owners and the sources from the data of a relationship, and return the rest: its peers.

        Args:
            data (Any): The data of the relationship.
            peer_key (str): ``peer`` for a relationship of cardinality one, ``peers`` for cardinality many.

        Returns:
            Any: The peer or the peers.

        Raises:
            ValueError: If the data gives ``peers`` to a relationship of cardinality one, ``peer`` to a relationship
                of cardinality many, or another key next to the peers.

        """
        if not isinstance(data, dict) or not data:
            return data
        if RELATIONSHIP_RESPONSE_KEYS & data.keys():
            if OWNERSHIP_KEY in data:
                self.load(data)
            return data

        self.load(data)
        peers = {key: value for key, value in data.items() if key not in {OWNERS_KEY, SOURCES_KEY}}
        if wrong_key := ({"peer", "peers"} - {peer_key}) & peers.keys():
            raise ValueError(
                f"Use '{peer_key}' instead of '{wrong_key.pop()}' to give this relationship its {peer_key}"
            )
        if peer_key not in peers:
            return peers or None
        if other_keys := sorted(peers.keys() - {peer_key}):
            raise ValueError(f"Only owners and sources go next to '{peer_key}', not {', '.join(other_keys)}")
        return peers[peer_key]

    def keep(self, previous: OwnersAndSources) -> None:
        """Keep the owners and the sources of a relationship that gets another peer, except those given with it."""
        self.ownership = previous.ownership
        for name in (OWNERS_KEY, SOURCES_KEY):
            if name not in self.pending:
                setattr(self, name, getattr(previous, name))
        self.pending = {**previous.pending, **self.pending}


class MetadataNodesField:
    """The ``owners`` or the ``sources`` of an attribute or a relationship, which holds an ``OwnersAndSources``."""

    def __set_name__(self, owner: type, name: str) -> None:
        self._name = name

    def __get__(self, instance: Any, owner: type | None = None) -> Any:
        """Return the assigned value, else what was fetched, else ``None``."""
        return self if instance is None else getattr(instance._owners_and_sources, self._name)

    def __set__(self, instance: Any, value: Any) -> None:
        instance._owners_and_sources.assign(self._name, value)
