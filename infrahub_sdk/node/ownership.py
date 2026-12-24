"""Owners and sources of a node, of an attribute and of a relationship."""

from __future__ import annotations

from typing import Any, TypeGuard

OWNERS_KEY = "owners"
SOURCES_KEY = "sources"
OWNERSHIP_KEY = "ownership"
METADATA_NODE_INPUT_KEYS = ("id", "hfid", "kind")
# The keys of a relationship given as a dict with its peers, its owners and its sources.
RELATIONSHIP_OBJECT_KEYS = frozenset({"peer", "peers", OWNERS_KEY, SOURCES_KEY})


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


class Ownership:
    """The owners that apply to a node, to an attribute or to a relationship, and where they come from.

    Attributes:
        state (str | None): What was set on the item itself: ``INHERIT``, ``OWNERS`` or ``NO_OWNER``.
        origin (str | None): Where the owners that apply come from, such as ``SELF``, ``OBJECT``, ``PARENT``,
            ``PROFILE`` or ``TEMPLATE``. ``None`` when no owner applies.
        origin_node (MetadataNode | None): The node that holds the owners that apply.
        owners (list[MetadataNode]): The owners that apply, own or inherited.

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
        self.owners: list[MetadataNode] = [MetadataNode(owner) for owner in data.get("owners") or []]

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


def is_owners_input(data: Any) -> TypeGuard[dict[str, Any]]:
    """Return whether the data gives only owners or sources to send, for a node or for a relationship."""
    return isinstance(data, dict) and bool(data) and set(data) <= {OWNERS_KEY, SOURCES_KEY}


def is_node_metadata_input(data: Any) -> TypeGuard[dict[str, Any]]:
    """Return whether the ``node_metadata`` of a node gives owners or sources to send.

    Raises:
        ValueError: If the data gives ``owners`` next to a key other than ``sources``.

    """
    if isinstance(data, dict) and OWNERS_KEY in data and (unknown := sorted(set(data) - {OWNERS_KEY, SOURCES_KEY})):
        raise ValueError(
            f"node_metadata takes only 'owners' and 'sources', not {', '.join(repr(key) for key in unknown)}"
        )
    return is_owners_input(data)


def split_relationship_object(data: Any, peer_key: str) -> tuple[Any, dict[str, Any]]:
    """Separate the peers of a relationship from the owners and the sources given next to them.

    Args:
        data (Any): The data given for the relationship.
        peer_key (str): ``peer`` for a relationship of cardinality one, ``peers`` for cardinality many.

    Returns:
        The peer or the peers, and the owners and the sources that were given. Data that is not a dict with
        only ``peer`` or ``peers``, ``owners`` and ``sources`` is returned as it is.

    Raises:
        ValueError: If the data gives ``peers`` to a relationship of cardinality one, or ``peer`` to a
            relationship of cardinality many.

    """
    if not isinstance(data, dict) or not data or not set(data) <= RELATIONSHIP_OBJECT_KEYS:
        return data, {}
    if wrong_key := ({"peer", "peers"} - {peer_key}) & set(data):
        raise ValueError(f"Use '{peer_key}' instead of '{wrong_key.pop()}' to give this relationship its {peer_key}")
    given = {key: data[key] for key in (OWNERS_KEY, SOURCES_KEY) if key in data}
    return data.get(peer_key), given


class OwnersAndSources:
    """Owners and sources of an attribute or a relationship.

    Reading them needs a query with ``include_owners=True``. A value assigned to ``owners`` or ``sources`` is sent
    by the next save of the node. Without an assignment, a save sends neither, so the server keeps what it has.

    Attributes:
        ownership (Ownership | None): The owners that apply and where they come from, when they were fetched.

    """

    ownership: Ownership | None = None
    _sources: list[MetadataNode] | None = None
    _owners_input: tuple[Any] | None = None
    _sources_input: tuple[Any] | None = None
    _owners_assigned: tuple[Any] | None = None
    _sources_assigned: tuple[Any] | None = None

    @property
    def owners(self) -> Any:
        """Return the owners assigned to this field, else the owners that apply when they were fetched.

        Assign a list of nodes, IDs or ``{"hfid": ..., "kind": ...}`` dictionaries to give the field its own owners,
        an empty list to give it no owner, or ``None`` to let it inherit its owners.

        Returns:
            Any: The assigned value, else a list of :class:`MetadataNode`, else ``None`` when the owners were
            not fetched.

        """
        if self._owners_assigned is not None:
            return self._owners_assigned[0]
        return self.ownership.owners if self.ownership else None

    @owners.setter
    def owners(self, value: Any) -> None:
        self._owners_input = (metadata_nodes_input(value, name=OWNERS_KEY),)
        self._owners_assigned = (value,)

    @property
    def sources(self) -> Any:
        """Return the sources assigned to this field, else its sources when they were fetched.

        Assign a list of nodes, IDs or ``{"hfid": ..., "kind": ...}`` dictionaries to give the field its sources, or an
        empty list to give it no source.

        Returns:
            Any: The assigned value, else a list of :class:`MetadataNode`, else ``None`` when the sources were
            not fetched.

        """
        if self._sources_assigned is not None:
            return self._sources_assigned[0]
        return self._sources

    @sources.setter
    def sources(self, value: Any) -> None:
        if value is None:
            raise ValueError("sources must be a list: use an empty list to give no source")
        self._sources_input = (metadata_nodes_input(value, name=SOURCES_KEY),)
        self._sources_assigned = (value,)

    def _load_owners_response(self, data: dict[str, Any]) -> bool:
        """Read the owners and the sources from the data of a response. Return whether the data held them.

        Raises:
            ValueError: If the data holds both ``ownership``, which a response gives, and ``owners``, which sets them.

        """
        if OWNERSHIP_KEY not in data:
            return False
        if OWNERS_KEY in data:
            raise ValueError(
                "Give 'owners' to set the owners: 'ownership' is what the server returns, it cannot be set"
            )
        # The server can return no ownership next to the sources, which are still what it stores, not a new value.
        ownership = data[OWNERSHIP_KEY]
        self.ownership = Ownership(ownership) if isinstance(ownership, dict) else None
        self._sources = [MetadataNode(source) for source in data.get(SOURCES_KEY) or []]
        return True

    def _load_owners_input(self, data: dict[str, Any]) -> None:
        """Take the owners and the sources that a user gave next to a value, a peer or peers."""
        if OWNERS_KEY in data:
            self.owners = data[OWNERS_KEY]
        if SOURCES_KEY in data:
            self.sources = data[SOURCES_KEY]

    def _pending_owners_input(self) -> dict[str, Any]:
        """Return the owners and the sources that the next mutation sends."""
        pending: dict[str, Any] = {}
        if self._owners_input is not None:
            pending[OWNERS_KEY] = self._owners_input[0]
        if self._sources_input is not None:
            pending[SOURCES_KEY] = self._sources_input[0]
        return pending

    def _copy_pending_owners_from(self, other: OwnersAndSources) -> None:
        """Keep the owners and the sources to send when a relationship gets another peer."""
        for name in ("_owners_input", "_sources_input", "_owners_assigned", "_sources_assigned"):
            if getattr(self, name) is None:
                setattr(self, name, getattr(other, name))

    def _mark_owners_sent(self) -> None:
        self._owners_input = None
        self._sources_input = None
