from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Generic, cast, overload

from typing_extensions import TypeVar

from ..exceptions import Error
from ..protocols_base import CoreNodeBase
from ..schema import RelationshipCardinality
from .constants import (
    PROFILE_KIND_PREFIX,
    PROPERTIES_FLAG,
    PROPERTIES_OBJECT,
)
from .inline_peers import PEER_REFERENCE_KEYS, peers_are_inline_input
from .metadata import NodeMetadata, RelationshipMetadata
from .ownership import MetadataNode, NoOwnersField, OwnersAndSources, Ownership, owners_query_data

if TYPE_CHECKING:
    from collections.abc import Sequence

    from ..client import InfrahubClient, InfrahubClientSync
    from ..constants import Priority
    from ..schema import RelationshipSchemaAPI
    from .node import InfrahubNode, InfrahubNodeBase, InfrahubNodeSync

# Type of the related peer node. Defaults to ``InfrahubNode``/``InfrahubNodeSync`` so that
# existing un-parameterised ``RelatedNode`` / ``RelatedNodeSync`` usage keeps returning the
# dynamic node, while generated protocols can parameterise it (e.g. ``RelatedNode[CoreDevice]``)
# to preserve the peer type through ``.peer`` / ``.get()``.
PeerT = TypeVar("PeerT", default="InfrahubNode")
PeerTSync = TypeVar("PeerTSync", default="InfrahubNodeSync")


def _is_peer_node(data: Any) -> bool:
    """True when the data is a peer node instance rather than raw relationship data."""
    # Imported lazily to avoid a circular import: node.py imports this module at load time.
    from .node import InfrahubNodeBase  # noqa: PLC0415

    return isinstance(data, (CoreNodeBase, InfrahubNodeBase))


def _inline_input(schema: RelationshipSchemaAPI, data: Any) -> dict[str, Any] | None:
    """Return the peer's fields when its relationship takes them as mutation input instead of a reference."""
    if peers_are_inline_input(schema) and isinstance(data, dict) and not data.keys() & PEER_REFERENCE_KEYS:
        return dict(data)
    return None


def _peer_input(data: Any) -> Any:
    """Narrow another related node to its peer identifiers; pass anything else through.

    The edge properties of the source relationship do not carry over to the new one.
    """
    if not isinstance(data, RelatedNodeBase):
        return data
    return {
        key: value
        for key, value in (
            ("id", data.id),
            ("hfid", data.hfid),
            ("__typename", data.typename),
            ("kind", data.kind),
            ("display_label", data.display_label),
        )
        if value is not None
    }


class RelatedNodeBase:
    """Base class for representing a related node in a relationship.

    A ``RelatedNodeBase`` is the peer end of a cardinality-one relationship. It carries
    the lightweight identification of the peer (``id``, ``hfid``, ``typename``, ...) along
    with the relationship-edge properties (``source``, ``owner``, ``is_protected``, ...).
    The peer node is fetched lazily through :meth:`RelatedNode.fetch` /
    :meth:`RelatedNodeSync.fetch`.

    Attributes:
        schema (RelationshipSchemaAPI): The schema describing the relationship.
        name (str | None): The name of the relationship slot on the parent node.
        updated_at (str | None): ISO-8601 timestamp of the most recent edge update.
        is_loaded (bool): True when the node's data contained the relationship, it was assigned since,
            it does not belong to a node, or the node has no ``id`` yet.
        owners (Any): The owners assigned to a cardinality-one relationship, else the owners that apply when the
            query asked for them with ``include_owners=True``. An assigned value is sent by the next save of the
            node. The owners of a cardinality-many relationship are on its relationship manager, not on a peer.
        sources (Any): The sources assigned to a cardinality-one relationship, else its sources when the query
            asked for them with ``include_owners=True``.
        ownership (Ownership | None): The owners that apply and where they come from, when the query asked for
            them with ``include_owners=True``.

    """

    def __init__(self, branch: str, schema: RelationshipSchemaAPI, data: Any | dict, name: str | None = None) -> None:
        """Build a ``RelatedNodeBase`` from raw data.

        Args:
            branch (str): The branch where the related node resides.
            schema (RelationshipSchemaAPI): The schema of the relationship.
            data (Any | dict): Data representing the related node. Accepts a peer
                :class:`CoreNodeBase` instance, another ``RelatedNodeBase`` (only its peer
                identifiers are copied), a list (treated as an HFID), a string (treated as
                an ID), a dict in either paginated or flat GraphQL format, or a dict with the
                ``peer`` and the ``owners`` and ``sources`` of the relationship.
            name (str, optional): The name of the relationship slot on the parent node.

        """
        self.schema = schema
        self.name = name

        self._branch = branch
        self._node: InfrahubNodeBase | None = None
        self._has_data = False

        self._properties_flag = PROPERTIES_FLAG
        self._properties_object = PROPERTIES_OBJECT
        self._properties = self._properties_flag + self._properties_object

        self._peer: InfrahubNodeBase | CoreNodeBase | None = None
        self._id: str | None = None
        self._hfid: list[str] | None = None
        self._display_label: str | None = None
        self._typename: str | None = None
        self._kind: str | None = None
        self._source_typename: str | None = None
        self._relationship_metadata: RelationshipMetadata | None = None
        # True once the user has assigned to this relationship via Node.__setattr__.
        # Distinguishes "never loaded" (partial GraphQL payload) from "explicitly cleared"
        # so we don't silently null-clear unfetched relationships on save.
        self._peer_has_been_mutated: bool = False

        self._owners_and_sources = OwnersAndSources(on_peer_of_many=schema.cardinality == RelationshipCardinality.MANY)
        data = _peer_input(self._owners_and_sources.load_relationship(data, peer_key="peer"))
        self._inline_input = _inline_input(schema=schema, data=data)

        if _is_peer_node(data):
            self._peer = cast("InfrahubNodeBase | CoreNodeBase", data)
            for prop in self._properties:
                setattr(self, prop, None)

        elif isinstance(data, list):
            data = {"hfid": data}
        elif not isinstance(data, dict):
            data = {"id": data}

        if isinstance(data, dict):
            # To support both with and without pagination, we split data into node_data and properties_data
            # We should probably clean that once we'll remove the code without pagination.
            node_data = data.get("node", data)
            properties_data = data.get("properties", data)

            if node_data:
                self._id = node_data.get("id", None)
                self._hfid = node_data.get("hfid", None)
                self._kind = node_data.get("kind", None)
                self._display_label = node_data.get("display_label", None)
                self._typename = node_data.get("__typename", None)

            self.updated_at: str | None = data.get("updated_at", properties_data.get("updated_at", None))

            # FIXME, we won't need that once we are only supporting paginated results
            if self._typename and self._typename.startswith("Related"):
                self._typename = self._typename[7:]

            for prop in self._properties:
                prop_data = properties_data.get(prop, properties_data.get(f"_relation__{prop}", None))
                if prop_data and isinstance(prop_data, dict) and "id" in prop_data:
                    setattr(self, prop, prop_data["id"])
                    if prop == "source" and "__typename" in prop_data:
                        self._source_typename = prop_data["__typename"]
                elif prop_data and isinstance(prop_data, (str, bool)):
                    setattr(self, prop, prop_data)
                else:
                    setattr(self, prop, None)

            self._load_edge_metadata(data)

    def _load_edge_metadata(self, data: dict[str, Any]) -> None:
        if data.get("relationship_metadata"):
            self._relationship_metadata = RelationshipMetadata(data["relationship_metadata"])

    owners = NoOwnersField()

    @property
    def ownership(self) -> Ownership | None:
        """Return the owners that apply and where they come from, when the query asked for them.

        ``None`` also after ``set_owners``, until the node is queried again.
        """
        return self._owners_and_sources.ownership

    @property
    def sources(self) -> tuple[MetadataNode, ...] | None:
        """Return the sources that were set, else the sources when the query asked for them."""
        return self._owners_and_sources.sources

    def set_owners(self, owners: Sequence[Any] | None) -> None:
        """Set the owners of this relationship, which the next save of the node sends.

        Args:
            owners (Sequence[Any] | None): A list of nodes, IDs or ``{"hfid": ..., "kind": ...}`` dictionaries gives
                own owners. An empty list gives no owner. ``None`` lets the relationship inherit its owners, and so do
                the inherited owners of ``ownership.owners`` when they are given back unchanged.

        Raises:
            TypeError: If ``owners`` is neither ``None`` nor a list or a tuple.
            ValueError: If an owner has no ID, and no human-friendly ID with a kind, or if a list holds an
                inherited owner.

        """
        self._owners_and_sources.set_owners(owners)

    def set_sources(self, sources: Sequence[Any]) -> None:
        """Set the sources of this relationship, which the next save of the node sends.

        Args:
            sources (Sequence[Any]): A list of nodes, IDs or ``{"hfid": ..., "kind": ...}`` dictionaries. An empty
                list gives no source.

        Raises:
            TypeError: If ``sources`` is not a list or a tuple.
            ValueError: If ``sources`` is ``None``, or if a source has no ID, and no human-friendly ID with a kind.

        """
        self._owners_and_sources.set_sources(sources)

    @property
    def id(self) -> str | None:
        """Return the parsed peer id without triggering a store lookup.

        Returns None when the response carried only hfid_str (no id, no peer)
        — in that case .peer.id would resolve through the store and yield a
        non-None id, so .id and .peer.id are NOT interchangeable.

        Returns:
            str | None: The peer node ID, or ``None`` when neither the peer nor an ID is set.

        Raises:
            FieldNotLoadedError: The node was queried with ``only`` and the relationship was not fetched.

        """
        self._raise_if_not_loaded()
        if self._peer:
            return self._peer.id
        return self._id

    @property
    def hfid(self) -> list[Any] | None:
        """Return the human-friendly ID of the related node.

        When the cached peer was fetched with ``only`` and has no HFID, because the response did not
        contain one and the fields it carries do not give one, the HFID the relationship was loaded with
        is returned instead.

        Returns:
            list[Any] | None: The peer HFID as a list of components, or ``None`` when not set.

        Raises:
            FieldNotLoadedError: The node was queried with ``only`` and the relationship was not fetched.

        """
        self._raise_if_not_loaded()
        if self._peer:
            peer_hfid = self._peer.hfid
            if peer_hfid is None and self._peer_is_from_only:
                return self._hfid
            return peer_hfid
        return self._hfid

    @property
    def hfid_str(self) -> str | None:
        """Return the human-friendly ID of the related node as a separator-joined string.

        The returned string includes the kind prefix and is therefore suitable as a key
        for the client store. When the cached peer was fetched with ``only`` and has no HFID,
        because the response did not contain one and the fields it carries do not give one, the
        string is built from the HFID the relationship was loaded with.

        Returns:
            str | None: The peer HFID joined with the HFID separator, or ``None`` when
            unavailable (no resolved peer or missing HFID).

        Raises:
            FieldNotLoadedError: The node was queried with ``only`` and the relationship was not fetched.

        """
        self._raise_if_not_loaded()
        if not self._peer:
            return None
        if self._peer.hfid:
            return self._peer.get_human_friendly_id_as_string(include_kind=True)
        if self._peer_is_from_only and self._hfid:
            return "__".join([self._peer.get_kind(), *(str(part) for part in self._hfid)])
        return None

    @property
    def _peer_is_from_only(self) -> bool:
        # The cached peer can be typed as a protocol, which does not declare the marker.
        return getattr(self._peer, "_only_marker", None) is not None

    @property
    def is_resource_pool(self) -> bool:
        """Return whether the related node is a resource pool.

        Returns:
            bool: ``True`` when the resolved peer inherits from ``CoreResourcePool``.

        """
        if self._peer:
            return self._peer.is_resource_pool()
        return False

    @property
    def initialized(self) -> bool:
        """Return whether this related node has an identifier.

        Returns:
            bool: ``True`` when an ID or HFID is known and the relationship can be referenced.

        """
        if self._peer:
            return bool(self._peer.id) or bool(self._peer.hfid)
        return bool(self._id) or bool(self._hfid)

    @property
    def is_loaded(self) -> bool:
        """Return whether this relationship holds the peer from its node's data or from an assignment.

        Never raises and sends no request.

        Returns:
            bool: ``True`` when the data the node was built from contained the relationship, even
            without a peer, when the relationship was assigned since, when it does not belong to a
            node (such as a peer inside a cardinality-many relationship), or when its node has no
            ``id`` yet. ``False`` otherwise.

        """
        return self._has_data or self._node is None or not self._node.id

    def _bind(self, node: InfrahubNodeBase, present: bool) -> None:
        self._node = node
        self._has_data = present

    def _raise_if_not_loaded(self) -> None:
        if not self.is_loaded and self._node is not None and self._node._only_marker is not None:
            raise self._node._only_marker.not_loaded_error(kind=self._node.get_kind(), field=self.schema.name)

    @property
    def display_label(self) -> str | None:
        """Return the human-readable label of the related node.

        Returns:
            str | None: The peer display label, or ``None`` when not provided.

        Raises:
            FieldNotLoadedError: The node was queried with ``only`` and the relationship was not fetched.

        """
        self._raise_if_not_loaded()
        if self._peer:
            return self._peer.display_label
        return self._display_label

    @property
    def typename(self) -> str | None:
        """Return the GraphQL ``__typename`` of the related node.

        Returns:
            str | None: The peer typename, or ``None`` when not provided.

        Raises:
            FieldNotLoadedError: The node was queried with ``only`` and the relationship was not fetched.

        """
        self._raise_if_not_loaded()
        if self._peer:
            return self._peer.typename
        return self._typename

    @property
    def kind(self) -> str | None:
        """Return the schema kind of the related node.

        Returns:
            str | None: The peer schema kind, or ``None`` when not provided.

        Raises:
            FieldNotLoadedError: The node was queried with ``only`` and the relationship was not fetched.

        """
        self._raise_if_not_loaded()
        if self._peer:
            return self._peer.get_kind()
        return self._kind

    @property
    def is_from_profile(self) -> bool:
        """Return whether this relationship was set from a profile.

        A relationship is considered profile-sourced when the typename of its ``source``
        property starts with the profile kind prefix.

        Returns:
            bool: ``True`` when the relationship's source is a profile node.

        """
        if not self._source_typename:
            return False
        return bool(re.match(rf"^{PROFILE_KIND_PREFIX}[A-Z]", self._source_typename))

    def get_relationship_metadata(self) -> RelationshipMetadata | None:
        """Return the relationship-edge metadata (``updated_at``, ``updated_by``).

        The metadata is populated only when the parent query was executed with
        ``include_metadata=True``.

        Returns:
            RelationshipMetadata | None: The edge metadata if fetched, otherwise ``None``.

        """
        return self._relationship_metadata

    def _generate_input_data(self, allocate_from_pool: bool = False) -> dict[str, Any]:
        if self._inline_input is not None:
            return dict(self._inline_input)

        data: dict[str, Any] = {}

        if self.is_resource_pool and allocate_from_pool:
            return {"from_pool": {"id": self.id}}

        if self.id is not None:
            data["id"] = self.id
        elif self.hfid is not None:
            data["hfid"] = self.hfid
            if self._kind is not None:
                data["kind"] = self._kind

        for prop_name in self._properties:
            if getattr(self, prop_name) is not None:
                data[f"_relation__{prop_name}"] = getattr(self, prop_name)

        return data

    def _generate_mutation_query(self) -> dict[str, Any]:
        if self.name and self.is_resource_pool:
            # If a related node points to a pool, ask for the ID of the pool allocated resource
            return {self.name: {"node": {"id": None, "display_label": None, "__typename": None}}}
        return {}

    @classmethod
    def _generate_query_data(
        cls,
        peer_data: dict[str, Any] | None = None,
        property: bool = False,
        include_metadata: bool = False,
        include_owners: bool = False,
    ) -> dict:
        """Generates the basic structure of a GraphQL query for a single relationship.

        Args:
            peer_data (dict[str, Union[Any, Dict]], optional): Additional data to be included in the query for the node.
                This is used to add extra fields when prefetching related node data.
            property (bool, optional): If True, includes property fields (is_protected, source, owner, etc.).
            include_metadata (bool, optional): If True, includes node_metadata (for the peer node) and
                relationship_metadata (for the relationship edge) fields.
            include_owners (bool, optional): If True, includes the owners and the sources of the relationship.

        Returns:
            Dict: A dictionary representing the basic structure of a GraphQL query, including the node's ID, display label,
                and typename. The method also includes additional properties and any peer_data provided.

        """
        data: dict[str, Any] = {"node": {"id": None, "hfid": None, "display_label": None, "__typename": None}}
        properties: dict[str, Any] = {}

        if property:
            for prop_name in PROPERTIES_FLAG:
                properties[prop_name] = None
            for prop_name in PROPERTIES_OBJECT:
                properties[prop_name] = {"id": None, "display_label": None, "__typename": None}

            data["properties"] = properties

        if include_metadata:
            # node_metadata is for the peer InfrahubNode (populated via from_graphql)
            data["node_metadata"] = NodeMetadata._generate_query_data()
            # relationship_metadata is for the relationship edge itself
            data["relationship_metadata"] = RelationshipMetadata._generate_query_data()

        if include_owners:
            data.update(owners_query_data())

        if peer_data:
            data["node"].update(peer_data)

        return data


class RelatedNode(RelatedNodeBase, Generic[PeerT]):
    """Asynchronous related node bound to an :class:`InfrahubClient`.

    Extends :class:`RelatedNodeBase` with the ability to lazily resolve the peer node:
    :meth:`fetch` retrieves the full peer from the backend, :meth:`get` returns it from
    the local cache or the client store, and :attr:`peer` is a convenience accessor
    around :meth:`get`.
    """

    def __init__(
        self,
        client: InfrahubClient,
        branch: str,
        schema: RelationshipSchemaAPI,
        data: Any | dict,
        name: str | None = None,
    ) -> None:
        """Initialize the async related node.

        Args:
            client (InfrahubClient): The client used to interact with the backend asynchronously.
            branch (str): The branch where the related node resides.
            schema (RelationshipSchema): The schema of the relationship.
            data (Union[Any, dict]): Data representing the related node.
            name (Optional[str]): The name of the related node.

        """
        self._client = client
        super().__init__(branch=branch, schema=schema, data=data, name=name)

    async def fetch(
        self, timeout: int | None = None, priority: Priority | None = None, only: list[str] | None = None
    ) -> None:
        """Fetch the peer with its default fields, or only the fields named in ``only``, and cache it on this object.

        After ``fetch()`` completes, attribute and relationship access on the peer is
        available via :attr:`peer` or :meth:`get`.

        Args:
            timeout (int, optional): Overrides the default timeout used when querying the
                GraphQL API. Specified in seconds.
            priority: Override the client-wide request priority for this fetch. When None, the client default is used.
            only (list[str], optional): The only attributes and relationships to fetch on the peer, which also gets
                its ``id``, ``display_label`` and ``__typename``. Reading a field of the peer that was not fetched
                raises FieldNotLoadedError.

        Raises:
            FieldNotLoadedError: The node was queried with ``only`` and the relationship was not fetched.
            FieldNotFoundError: A name in ``only`` is not a field of the peer's kind; raised before the peer is
                queried.
            TypeError: ``only`` is a string instead of a list of field names; raised before the peer is queried.
            Error: If neither ``id`` nor ``typename`` is set on this related node.

        """
        self._raise_if_not_loaded()
        if not self.id or not self.typename:
            raise Error("Unable to fetch the peer, id and/or typename are not defined")

        # Pass `only` only when set, so client overrides written before it keep working.
        only_kwargs: dict[str, Any] = {} if only is None else {"only": only}
        self._peer = await self._client.get(
            kind=self.typename,
            id=self.id,
            populate_store=True,
            branch=self._branch,
            timeout=timeout,
            priority=priority,
            **only_kwargs,
        )

    @property
    def peer(self) -> PeerT:
        """Return the resolved peer node.

        This is a convenience accessor for :meth:`get`; the peer must already have been
        fetched or stored in the client store.

        Returns:
            PeerT: The resolved peer node.

        Raises:
            FieldNotLoadedError: The node was queried with ``only`` and the relationship was not fetched.

        """
        return self.get()

    def get(self) -> PeerT:
        """Return the resolved peer node from cache or the client store.

        Lookup order:

        1. The peer cached locally after a successful :meth:`fetch`.
        2. The client store keyed by ``id`` and ``typename``.
        3. The client store keyed by ``hfid_str``.

        When resolving via ``hfid_str`` the returned node has a non-None id even when
        this ``RelatedNode``'s ``.id`` is None — that is the case in which ``.peer.id``
        and ``.id`` diverge.

        Returns:
            PeerT: The resolved peer node.

        Raises:
            FieldNotLoadedError: The node was queried with ``only`` and the relationship was not fetched.
            ValueError: If neither an ID nor an HFID is available to look up the peer.

        """
        self._raise_if_not_loaded()
        if self._peer:
            return cast("PeerT", self._peer)

        if self.id and self.typename:
            return cast("PeerT", self._client.store.get(key=self.id, kind=self.typename, branch=self._branch))

        if self.hfid_str:
            return cast("PeerT", self._client.store.get(key=self.hfid_str, branch=self._branch))

        raise ValueError("Node must have at least one identifier (ID or HFID) to query it.")


class RelatedNodeSync(RelatedNodeBase, Generic[PeerTSync]):
    """Synchronous related node bound to an :class:`InfrahubClientSync`.

    Synchronous counterpart of :class:`RelatedNode`. Extends :class:`RelatedNodeBase`
    with the ability to lazily resolve the peer node: :meth:`fetch` retrieves the full
    peer from the backend, :meth:`get` returns it from the local cache or the client
    store, and :attr:`peer` is a convenience accessor around :meth:`get`.
    """

    def __init__(
        self,
        client: InfrahubClientSync,
        branch: str,
        schema: RelationshipSchemaAPI,
        data: Any | dict,
        name: str | None = None,
    ) -> None:
        """Initialize the sync related node.

        Args:
            client (InfrahubClientSync): The client used to interact with the backend synchronously.
            branch (str): The branch where the related node resides.
            schema (RelationshipSchema): The schema of the relationship.
            data (Union[Any, dict]): Data representing the related node.
            name (Optional[str]): The name of the related node.

        """
        self._client = client
        super().__init__(branch=branch, schema=schema, data=data, name=name)

    def fetch(
        self, timeout: int | None = None, priority: Priority | None = None, only: list[str] | None = None
    ) -> None:
        """Fetch the peer with its default fields, or only the fields named in ``only``, and cache it on this object.

        After ``fetch()`` completes, attribute and relationship access on the peer is
        available via :attr:`peer` or :meth:`get`.

        Args:
            timeout (int, optional): Overrides the default timeout used when querying the
                GraphQL API. Specified in seconds.
            priority: Override the client-wide request priority for this fetch. When None, the client default is used.
            only (list[str], optional): The only attributes and relationships to fetch on the peer, which also gets
                its ``id``, ``display_label`` and ``__typename``. Reading a field of the peer that was not fetched
                raises FieldNotLoadedError.

        Raises:
            FieldNotLoadedError: The node was queried with ``only`` and the relationship was not fetched.
            FieldNotFoundError: A name in ``only`` is not a field of the peer's kind; raised before the peer is
                queried.
            TypeError: ``only`` is a string instead of a list of field names; raised before the peer is queried.
            Error: If neither ``id`` nor ``typename`` is set on this related node.

        """
        self._raise_if_not_loaded()
        if not self.id or not self.typename:
            raise Error("Unable to fetch the peer, id and/or typename are not defined")

        # Pass `only` only when set, so client overrides written before it keep working.
        only_kwargs: dict[str, Any] = {} if only is None else {"only": only}
        self._peer = self._client.get(
            kind=self.typename,
            id=self.id,
            populate_store=True,
            branch=self._branch,
            timeout=timeout,
            priority=priority,
            **only_kwargs,
        )

    @property
    def peer(self) -> PeerTSync:
        """Return the resolved peer node.

        This is a convenience accessor for :meth:`get`; the peer must already have been
        fetched or stored in the client store.

        Returns:
            PeerTSync: The resolved peer node.

        Raises:
            FieldNotLoadedError: The node was queried with ``only`` and the relationship was not fetched.

        """
        return self.get()

    def get(self) -> PeerTSync:
        """Return the resolved peer node from cache or the client store.

        Lookup order:

        1. The peer cached locally after a successful :meth:`fetch`.
        2. The client store keyed by ``id`` and ``typename``.
        3. The client store keyed by ``hfid_str``.

        When resolving via ``hfid_str`` the returned node has a non-None id even when
        this ``RelatedNode``'s ``.id`` is None — that is the case in which ``.peer.id``
        and ``.id`` diverge.

        Returns:
            PeerTSync: The resolved peer node.

        Raises:
            FieldNotLoadedError: The node was queried with ``only`` and the relationship was not fetched.
            ValueError: If neither an ID nor an HFID is available to look up the peer.

        """
        self._raise_if_not_loaded()
        if self._peer:
            return cast("PeerTSync", self._peer)

        if self.id and self.typename:
            return cast("PeerTSync", self._client.store.get(key=self.id, kind=self.typename, branch=self._branch))

        if self.hfid_str:
            return cast("PeerTSync", self._client.store.get(key=self.hfid_str, branch=self._branch))

        raise ValueError("Node must have at least one identifier (ID or HFID) to query it.")


class RelationshipAttribute(Generic[PeerT]):
    """Typing descriptor for a cardinality-one relationship on a generated protocol.

    It reads back as ``RelatedNode[PeerT]`` (so ``.peer`` keeps the peer type) but accepts
    assignment of an id string, an HFID, a peer node, or ``None`` — mirroring the runtime
    ``InfrahubNode.__setattr__`` behaviour, which wraps the assigned value in a ``RelatedNode``.

    This type only appears in generated protocols (it is never instantiated at runtime), so it
    exists purely to give ``node.rel`` separate read and assignment types under a type checker.
    """

    @overload
    def __get__(self, instance: None, owner: Any = None) -> RelationshipAttribute[PeerT]: ...

    @overload
    def __get__(self, instance: object, owner: Any = None) -> RelatedNode[PeerT]: ...

    def __get__(self, instance: object | None, owner: Any = None) -> RelationshipAttribute[PeerT] | RelatedNode[PeerT]:
        raise NotImplementedError  # typing-only descriptor; never invoked at runtime

    def __set__(self, instance: object, value: str | list[str] | PeerT | None) -> None:
        raise NotImplementedError  # typing-only descriptor; never invoked at runtime


class RelationshipAttributeSync(Generic[PeerTSync]):
    """Synchronous counterpart of :class:`RelationshipAttribute`."""

    @overload
    def __get__(self, instance: None, owner: Any = None) -> RelationshipAttributeSync[PeerTSync]: ...

    @overload
    def __get__(self, instance: object, owner: Any = None) -> RelatedNodeSync[PeerTSync]: ...

    def __get__(
        self, instance: object | None, owner: Any = None
    ) -> RelationshipAttributeSync[PeerTSync] | RelatedNodeSync[PeerTSync]:
        raise NotImplementedError  # typing-only descriptor; never invoked at runtime

    def __set__(self, instance: object, value: str | list[str] | PeerTSync | None) -> None:
        raise NotImplementedError  # typing-only descriptor; never invoked at runtime
