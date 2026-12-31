from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, Protocol, overload, runtime_checkable

if TYPE_CHECKING:
    import ipaddress
    from collections.abc import Sequence

    from .context import RequestContext
    from .node.metadata import NodeMetadata
    from .node.mutation_result import DeleteResult, SaveResult
    from .node.ownership import MetadataNode, Ownership
    from .schema import MainSchemaTypesAPI


@runtime_checkable
class RelatedNodeBase(Protocol):
    @property
    def id(self) -> str | None: ...

    @property
    def hfid(self) -> list[Any] | None: ...

    @property
    def hfid_str(self) -> str | None: ...

    @property
    def is_resource_pool(self) -> bool: ...

    @property
    def initialized(self) -> bool: ...

    @property
    def is_loaded(self) -> bool: ...

    @property
    def display_label(self) -> str | None: ...

    @property
    def typename(self) -> str | None: ...

    def _generate_input_data(self, allocate_from_pool: bool = False) -> dict[str, Any]: ...

    def _generate_mutation_query(self) -> dict[str, Any]: ...

    @classmethod
    def _generate_query_data(cls, peer_data: dict[str, Any] | None = None, property: bool = False) -> dict: ...


@runtime_checkable
class RelatedNode(RelatedNodeBase, Protocol): ...


@runtime_checkable
class RelatedNodeSync(RelatedNodeBase, Protocol): ...


@runtime_checkable
class Attribute(Protocol):
    name: str
    id: str | None
    is_default: bool | None
    is_from_profile: bool | None
    updated_at: str | None
    is_protected: bool | None

    @property
    def is_loaded(self) -> bool: ...

    @property
    def ownership(self) -> Ownership | None: ...

    @property
    def sources(self) -> tuple[MetadataNode, ...] | None: ...

    def set_owners(self, owners: Sequence[Any] | None) -> None: ...

    def set_sources(self, sources: Sequence[Any]) -> None: ...


class String(Attribute):
    value: str


class StringOptional(Attribute):
    value: str | None


class DateTime(Attribute):
    value: str


class DateTimeOptional(Attribute):
    value: str | None


class HashedPassword(Attribute):
    value: str


class HashedPasswordOptional(Attribute):
    value: Any


class URL(Attribute):
    value: str


class URLOptional(Attribute):
    value: str | None


class MacAddress(Attribute):
    value: str


class MacAddressOptional(Attribute):
    value: str | None


class Dropdown(Attribute):
    value: str


class DropdownOptional(Attribute):
    value: str | None


class Enum(Attribute):
    value: str


class EnumOptional(Attribute):
    value: str | None


class Integer(Attribute):
    value: int

    def attach_to_pool(self, pool: CoreNodeBase | str) -> None: ...

    def detach_from_pool(self) -> None: ...


class IntegerOptional(Attribute):
    value: int | None

    def attach_to_pool(self, pool: CoreNodeBase | str) -> None: ...

    def detach_from_pool(self) -> None: ...


class IPHost(Attribute):
    value: ipaddress.IPv4Interface | ipaddress.IPv6Interface


class IPHostOptional(Attribute):
    value: ipaddress.IPv4Interface | ipaddress.IPv6Interface | None


class IPNetwork(Attribute):
    value: ipaddress.IPv4Network | ipaddress.IPv6Network


class IPNetworkOptional(Attribute):
    value: ipaddress.IPv4Network | ipaddress.IPv6Network | None


class IPAddress(Attribute):
    value: ipaddress.IPv4Address | ipaddress.IPv6Address


class IPAddressOptional(Attribute):
    value: ipaddress.IPv4Address | ipaddress.IPv6Address | None


class Boolean(Attribute):
    value: bool


class BooleanOptional(Attribute):
    value: bool | None


class ListAttribute(Attribute):
    value: list[Any]


class ListAttributeOptional(Attribute):
    value: list[Any] | None


class JSONAttribute(Attribute):
    value: Any


class JSONAttributeOptional(Attribute):
    value: Any | None


class AnyAttribute(Attribute):
    value: float


class AnyAttributeOptional(Attribute):
    value: float | None


class CoreNodeBase:
    _schema: MainSchemaTypesAPI
    _internal_id: str
    id: str  # NOTE this is incorrect, should be str | None
    display_label: str | None
    typename: str | None

    @property
    def hfid(self) -> list[str] | None: ...

    @property
    def hfid_str(self) -> str | None: ...

    def get_human_friendly_id(self) -> list[str] | None: ...

    def get_human_friendly_id_as_string(self, include_kind: bool = False) -> str | None: ...

    def get_kind(self) -> str:
        raise NotImplementedError

    def get_all_kinds(self) -> list[str]:
        raise NotImplementedError

    def get_branch(self) -> str:
        raise NotImplementedError

    def is_ip_prefix(self) -> bool:
        raise NotImplementedError

    def is_ip_address(self) -> bool:
        raise NotImplementedError

    def is_resource_pool(self) -> bool:
        raise NotImplementedError

    def get_raw_graphql_data(self) -> dict | None: ...

    def get_node_metadata(self) -> NodeMetadata | None: ...

    def set_owners(self, owners: Sequence[Any] | None) -> None: ...

    def set_sources(self, sources: Sequence[Any] | None) -> None: ...


class CoreNode(CoreNodeBase):
    @overload
    async def save(
        self,
        allow_upsert: bool = False,
        update_group_context: bool | None = None,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: Literal[False] = False,
    ) -> None: ...

    @overload
    async def save(
        self,
        allow_upsert: bool = False,
        update_group_context: bool | None = None,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: Literal[True],
    ) -> SaveResult: ...

    @overload
    async def save(
        self,
        allow_upsert: bool = False,
        update_group_context: bool | None = None,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: bool,
    ) -> SaveResult | None: ...

    async def save(
        self,
        allow_upsert: bool = False,
        update_group_context: bool | None = None,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: bool = False,
    ) -> SaveResult | None: ...

    @overload
    async def delete(
        self,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: Literal[False] = False,
    ) -> None: ...

    @overload
    async def delete(
        self,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: Literal[True],
    ) -> DeleteResult: ...

    @overload
    async def delete(
        self,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: bool,
    ) -> DeleteResult | None: ...

    async def delete(
        self,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: bool = False,
    ) -> DeleteResult | None: ...

    @overload
    async def update(
        self,
        do_full_update: bool,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: Literal[False] = False,
    ) -> None: ...

    @overload
    async def update(
        self,
        do_full_update: bool,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: Literal[True],
    ) -> SaveResult: ...

    @overload
    async def update(
        self,
        do_full_update: bool,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: bool,
    ) -> SaveResult | None: ...

    async def update(
        self,
        do_full_update: bool,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: bool = False,
    ) -> SaveResult | None: ...

    @overload
    async def create(
        self,
        allow_upsert: bool = False,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: Literal[False] = False,
    ) -> None: ...

    @overload
    async def create(
        self,
        allow_upsert: bool = False,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: Literal[True],
    ) -> SaveResult: ...

    @overload
    async def create(
        self,
        allow_upsert: bool = False,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: bool,
    ) -> SaveResult | None: ...

    async def create(
        self,
        allow_upsert: bool = False,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: bool = False,
    ) -> SaveResult | None: ...

    async def add_relationships(self, relation_to_update: str, related_nodes: list[str]) -> None: ...

    async def remove_relationships(self, relation_to_update: str, related_nodes: list[str]) -> None: ...

    async def extract(self, params: dict[str, str]) -> dict[str, Any]:
        raise NotImplementedError


class CoreNodeSync(CoreNodeBase):
    @overload
    def save(
        self,
        allow_upsert: bool = False,
        update_group_context: bool | None = None,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: Literal[False] = False,
    ) -> None: ...

    @overload
    def save(
        self,
        allow_upsert: bool = False,
        update_group_context: bool | None = None,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: Literal[True],
    ) -> SaveResult: ...

    @overload
    def save(
        self,
        allow_upsert: bool = False,
        update_group_context: bool | None = None,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: bool,
    ) -> SaveResult | None: ...

    def save(
        self,
        allow_upsert: bool = False,
        update_group_context: bool | None = None,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: bool = False,
    ) -> SaveResult | None: ...

    @overload
    def delete(
        self,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: Literal[False] = False,
    ) -> None: ...

    @overload
    def delete(
        self,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: Literal[True],
    ) -> DeleteResult: ...

    @overload
    def delete(
        self,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: bool,
    ) -> DeleteResult | None: ...

    def delete(
        self,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: bool = False,
    ) -> DeleteResult | None: ...

    @overload
    def update(
        self,
        do_full_update: bool,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: Literal[False] = False,
    ) -> None: ...

    @overload
    def update(
        self,
        do_full_update: bool,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: Literal[True],
    ) -> SaveResult: ...

    @overload
    def update(
        self,
        do_full_update: bool,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: bool,
    ) -> SaveResult | None: ...

    def update(
        self,
        do_full_update: bool,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: bool = False,
    ) -> SaveResult | None: ...

    @overload
    def create(
        self,
        allow_upsert: bool = False,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: Literal[False] = False,
    ) -> None: ...

    @overload
    def create(
        self,
        allow_upsert: bool = False,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: Literal[True],
    ) -> SaveResult: ...

    @overload
    def create(
        self,
        allow_upsert: bool = False,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: bool,
    ) -> SaveResult | None: ...

    def create(
        self,
        allow_upsert: bool = False,
        timeout: int | None = None,
        request_context: RequestContext | None = None,
        *,
        report_changes: bool = False,
    ) -> SaveResult | None: ...

    def add_relationships(self, relation_to_update: str, related_nodes: list[str]) -> None: ...

    def remove_relationships(self, relation_to_update: str, related_nodes: list[str]) -> None: ...

    def extract(self, params: dict[str, str]) -> dict[str, Any]:
        raise NotImplementedError
