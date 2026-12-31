from __future__ import annotations

import ipaddress
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any, NamedTuple, get_args

from ..uuidt import UUIDT
from .constants import (
    ATTRIBUTE_METADATA_OBJECT,
    IP_ADDRESS_TYPES,
    IP_TYPES,
    PROPERTIES_FLAG,
    PROPERTIES_OBJECT,
    SAFE_VALUE,
)
from .ownership import MetadataNode, NoOwnersField, OwnersAndSources, Ownership, owners_query_data
from .property import NodeProperty

if TYPE_CHECKING:
    from ..protocols_base import CoreNodeBase
    from ..schema import AttributeSchemaAPI
    from .node import InfrahubNodeBase


class _GraphQLPayloadAttribute(NamedTuple):
    """Result of resolving an attribute value for a GraphQL mutation.

    Attributes:
        payload: Key/value entries to include in the mutation payload
            (e.g. ``{"value": ...}`` or ``{"from_pool": ...}``).
        variables: GraphQL variable bindings for unsafe string values.
        needs_metadata: When ``True``, the payload needs to append property flags/objects

    """

    payload: dict[str, Any]
    variables: dict[str, Any]
    needs_metadata: bool

    def to_dict(self) -> dict[str, Any]:
        return {"data": self.payload, "variables": self.variables}

    def add_properties(self, properties_flag: dict[str, Any], properties_object: dict[str, str | None]) -> None:
        if not self.needs_metadata:
            return
        for prop_name, prop in properties_flag.items():
            self.payload[prop_name] = prop

        for prop_name, prop in properties_object.items():
            self.payload[prop_name] = prop


class Attribute:
    """Represents an attribute of a Node, including its schema, value, and properties.

    An ``Attribute`` wraps a single attribute on an :class:`InfrahubNode`. It tracks the
    current value, the metadata properties (``source``, ``owner``, ``is_protected``, ...),
    and whether the value has been mutated since the node was loaded. Mutation tracking is
    used by ``InfrahubNode.update()`` to send only the changed fields to the API.

    Attributes:
        name (str): The name of the attribute.
        id (str | None): The unique identifier of the attribute, when known.
        value (Any): The current attribute value. Setting this marks the attribute as mutated.
        value_has_been_mutated (bool): True when ``value`` has been assigned after construction.
        is_loaded (bool): True when the node's data contained the attribute, a value was assigned since,
            the attribute does not belong to a node, or the node has no ``id`` yet.
        is_default (bool | None): True when the value comes from the schema default.
        is_from_profile (bool | None): True when the value is inherited from a profile.
        is_protected (bool | None): True when the attribute is protected from modification.
        updated_at (str | None): ISO-8601 timestamp of the most recent update.
        source (NodeProperty | None): The node that supplied this attribute value.
        owner (NodeProperty | None): The node that owns this attribute.
        sources (tuple[MetadataNode, ...] | None): The sources set with ``set_sources``, else the sources when the
            query asked for them with ``include_owners=True``.
        ownership (Ownership | None): The owners that apply and where they come from, when the query asked for
            them with ``include_owners=True``.
        updated_by (NodeProperty | None): The account that performed the most recent update.

    """

    def __init__(self, name: str, schema: AttributeSchemaAPI, data: Any | dict) -> None:
        """Build an ``Attribute`` from raw GraphQL data.

        IP-typed attributes (``IPHost``, ``IPNetwork``, ``IPAddress``) are parsed via the standard
        ``ipaddress`` module so the in-memory value is an interface, network or address object.

        Args:
            name (str): The name of the attribute.
            schema (AttributeSchemaAPI): The schema defining the attribute.
            data (Any | dict): The data for the attribute. Either a scalar value, a dict
                with a ``value`` key (and optional metadata properties, ``owners`` and ``sources``), or a dict with a
                ``from_pool`` key to allocate the value from a resource pool when saving.
                A dict with both ``value`` and ``from_pool`` attaches that value to the pool.

        """
        self.name = name
        self._schema = schema
        self._from_pool: dict[str, Any] | None = None
        self._pool_write_pending = False
        self._node: InfrahubNodeBase | None = None
        self._has_data = False

        if isinstance(data, dict) and "from_pool" in data:
            self._from_pool = data.pop("from_pool")
            self._pool_write_pending = self._from_pool is not None
            data.setdefault("value", None)
        elif not isinstance(data, dict) or "value" not in data:
            data = {"value": data}

        self._properties_flag = PROPERTIES_FLAG
        self._properties_object = PROPERTIES_OBJECT
        self._properties = self._properties_flag + self._properties_object

        self.id: str | None = data.get("id")

        self._value: Any = data.get("value")
        self.value_has_been_mutated = False
        self.is_default: bool | None = data.get("is_default")
        self.is_from_profile: bool | None = data.get("is_from_profile")

        if self._value:
            value_mapper: dict[str, Callable] = {
                "IPHost": ipaddress.ip_interface,
                "IPNetwork": ipaddress.ip_network,
                "IPAddress": ipaddress.ip_address,
            }
            mapper = value_mapper.get(schema.kind, lambda value: value)
            self._value = mapper(data.get("value"))

        self.updated_at: str | None = data.get("updated_at")

        self.is_protected: bool | None = data.get("is_protected")

        self.source: NodeProperty | None = None
        self.owner: NodeProperty | None = None
        self.updated_by: NodeProperty | None = None

        for prop_name in self._properties_object:
            if prop_data := data.get(prop_name):
                setattr(self, prop_name, NodeProperty(data=prop_data))

        for prop_name in ATTRIBUTE_METADATA_OBJECT:
            if prop_data := data.get(prop_name):
                setattr(self, prop_name, NodeProperty(data=prop_data))

        self._owners_and_sources = OwnersAndSources()
        self._owners_and_sources.load(data)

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
        """Set the owners of this attribute, which the next save of the node sends.

        Args:
            owners (Sequence[Any] | None): A list of nodes, IDs or ``{"hfid": ..., "kind": ...}`` dictionaries gives
                own owners. An empty list gives no owner. ``None`` lets the attribute inherit its owners, and so do
                the inherited owners of ``ownership.owners`` when they are given back unchanged.

        Raises:
            TypeError: If ``owners`` is neither ``None`` nor a list or a tuple.
            ValueError: If an owner has no ID, and no human-friendly ID with a kind, or if a list holds an
                inherited owner.

        """
        self._owners_and_sources.set_owners(owners)

    def set_sources(self, sources: Sequence[Any]) -> None:
        """Set the sources of this attribute, which the next save of the node sends.

        Args:
            sources (Sequence[Any]): A list of nodes, IDs or ``{"hfid": ..., "kind": ...}`` dictionaries. An empty
                list gives no source.

        Raises:
            TypeError: If ``sources`` is not a list or a tuple.
            ValueError: If ``sources`` is ``None``, or if a source has no ID, and no human-friendly ID with a kind.

        """
        self._owners_and_sources.set_sources(sources)

    @property
    def value(self) -> Any:
        """Return the attribute value.

        Raises:
            FieldNotLoadedError: The node was queried with ``only`` and the attribute was not fetched.

        """
        self._raise_if_not_loaded()
        return self._value

    @value.setter
    def value(self, value: Any) -> None:
        self._value = value
        self.value_has_been_mutated = True
        self._has_data = True

    @property
    def is_loaded(self) -> bool:
        """Return whether this attribute holds a value from its node's data or from an assignment.

        Never raises and sends no request.

        Returns:
            bool: ``True`` when the data the node was built from contained the attribute, when a value
            was assigned since, when the attribute does not belong to a node, or when its node has no
            ``id`` yet. ``False`` otherwise.

        """
        return self._has_data or self._node is None or not self._node.id

    def _bind(self, node: InfrahubNodeBase, present: bool) -> None:
        self._node = node
        self._has_data = present

    def _raise_if_not_loaded(self) -> None:
        if not self.is_loaded and self._node is not None and self._node._only_marker is not None:
            raise self._node._only_marker.not_loaded_error(kind=self._node.get_kind(), field=self.name)

    def attach_to_pool(self, pool: CoreNodeBase | str) -> None:
        """Attach the number this attribute holds to a number pool when the node is next saved.

        The pool then tracks the number as one a user provided, without allocating a new one.

        Args:
            pool (CoreNodeBase | str): The number pool node, or its ID.

        Raises:
            ValueError: If the attribute holds no number, or if ``pool`` is a node that is not a resource pool or
                has not been saved.

        """
        if self.value is None or self.is_unresolved_pool_attribute():
            raise ValueError(
                f"Attribute '{self.name}' holds no number to attach; "
                "assign the pool to the attribute instead to allocate a number from it."
            )
        if isinstance(pool, str):
            pool_id = pool
        elif not pool.is_resource_pool():
            raise ValueError(f"{pool.get_kind()} is not a resource pool.")
        elif not pool.id:
            raise ValueError(f"Save the {pool.get_kind()} before attaching a number to it.")
        else:
            pool_id = pool.id
        self._from_pool = {"id": pool_id}
        self._pool_write_pending = True
        self._has_data = True

    def detach_from_pool(self) -> None:
        """Detach the number this attribute holds from its number pool when the node is next saved.

        The attribute keeps its number, and the pool stops tracking it.
        """
        self._from_pool = None
        self._pool_write_pending = True
        self._has_data = True

    def _mark_pool_write_sent(self) -> None:
        self._pool_write_pending = False

    def _initialize_graphql_payload(self) -> _GraphQLPayloadAttribute:
        """Resolve the attribute value into a GraphQL mutation payload object."""
        if self._pool_write_pending:
            return self._pool_write_payload()
        if hasattr(self._value, "is_resource_pool") and self._value.is_resource_pool():
            return _GraphQLPayloadAttribute(
                payload={"from_pool": {"id": self._value.id}}, variables={}, needs_metadata=True
            )
        return self._value_payload()

    def _pool_write_payload(self) -> _GraphQLPayloadAttribute:
        # A pending write that names no pool is a detach.
        if self._from_pool is None:
            if not self.value_has_been_mutated and self._node is not None and self._node.id:
                return _GraphQLPayloadAttribute(payload={"from_pool": None}, variables={}, needs_metadata=True)
            # A changed number, or the number of a node that is not saved yet, must still be sent.
            value_payload = self._value_payload()
            return _GraphQLPayloadAttribute(
                payload={**value_payload.payload, "from_pool": None},
                variables=value_payload.variables,
                needs_metadata=True,
            )

        if self._value is None:
            return _GraphQLPayloadAttribute(payload={"from_pool": self._from_pool}, variables={}, needs_metadata=True)

        value_payload = self._value_payload()
        return _GraphQLPayloadAttribute(
            payload={**value_payload.payload, "from_pool": self._from_pool},
            variables=value_payload.variables,
            needs_metadata=True,
        )

    def _value_payload(self) -> _GraphQLPayloadAttribute:
        # Null value
        if self._value is None:
            data = {"value": None} if (self._schema.optional and self.value_has_been_mutated) else {}
            return _GraphQLPayloadAttribute(payload=data, variables={}, needs_metadata=False)

        # Unsafe strings need a variable binding to avoid injection
        if isinstance(self._value, str) and not SAFE_VALUE.match(self._value):
            var_name = f"value_{UUIDT.new().hex}"
            return _GraphQLPayloadAttribute(
                payload={"value": f"${var_name}"},
                variables={var_name: self._value},
                needs_metadata=True,
            )

        # Safe strings, IP types, and everything else
        if isinstance(self._value, get_args(IP_TYPES)):
            value = self._value.with_prefixlen
        elif isinstance(self._value, get_args(IP_ADDRESS_TYPES)):
            # bare addresses have no prefix; serialize their canonical string form
            value = str(self._value)
        else:
            value = self._value
        return _GraphQLPayloadAttribute(payload={"value": value}, variables={}, needs_metadata=True)

    def _generate_input_data(self) -> _GraphQLPayloadAttribute:
        """Build the input payload for a GraphQL mutation on this attribute.

        Returns a ResolvedValue object, which contains all the data required.
        """
        graphql_payload = self._initialize_graphql_payload()

        properties_flag: dict[str, Any] = {
            property_name: getattr(self, property_name)
            for property_name in self._properties_flag
            if getattr(self, property_name) is not None
        }
        properties_object: dict[str, str | None] = {
            property_name: getattr(self, property_name)._generate_input_data()
            for property_name in self._properties_object
            if getattr(self, property_name) is not None
        }
        graphql_payload.add_properties(properties_flag, properties_object)

        return graphql_payload

    def _generate_query_data(
        self, property: bool = False, include_metadata: bool = False, include_owners: bool = False
    ) -> dict | None:
        data: dict[str, Any] = {"value": None}

        if property:
            data.update({"is_default": None, "is_from_profile": None})

            for prop_name in self._properties_flag:
                data[prop_name] = None
            for prop_name in self._properties_object:
                data[prop_name] = {"id": None, "display_label": None, "__typename": None}

        if include_metadata:
            data["updated_at"] = None
            for prop_name in ATTRIBUTE_METADATA_OBJECT:
                data[prop_name] = {"id": None, "display_label": None, "__typename": None}

        if include_owners:
            data.update(owners_query_data())

        return data

    def _generate_mutation_query(self) -> dict[str, Any]:
        if self.is_from_pool_attribute():
            # If it points to a pool, ask for the value of the pool allocated resource
            return {self.name: {"value": None}}
        return {}

    def is_from_pool_attribute(self) -> bool:
        """Check whether this attribute's value is sourced from a resource pool.

        This reflects only the pool requests made through this object. For a node fetched from the server, query it
        with ``property=True`` and read the attribute's ``source``, which is the number pool tracking the value.

        Returns:
            True if the attribute value is a resource pool node or was explicitly allocated from a pool.

        """
        return (
            hasattr(self._value, "is_resource_pool") and self._value.is_resource_pool()
        ) or self._from_pool is not None

    def is_unresolved_pool_attribute(self) -> bool:
        """Return True when pool-backed but no concrete scalar value is available yet.

        A pool-backed attribute is unresolved when:
        - its value is a pool node object (the pool reference itself, not an allocated scalar), or
        - its value is None and the from_pool allocation dict is set.

        An attribute whose _from_pool dict is set but which holds a number, either the one allocated by a
        prior save or one given to attach to the pool, is considered resolved.
        """
        if hasattr(self._value, "is_resource_pool") and self._value.is_resource_pool():
            return True
        return self._from_pool is not None and self._value is None
