from __future__ import annotations

import asyncio
import copy
import logging
import shutil
import tempfile
from collections.abc import AsyncGenerator, Callable, Coroutine, Generator, Iterable, Mapping, MutableMapping
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager, contextmanager, suppress
from datetime import datetime
from enum import Enum
from functools import wraps
from typing import TYPE_CHECKING, Any, BinaryIO, Literal, Self, TypedDict, TypeVar, cast, overload
from urllib.parse import quote, urlencode

import httpx
import ujson

from .batch import InfrahubBatch, InfrahubBatchSync
from .branch import MUTATION_QUERY_TASK, BranchData, InfrahubBranchManager, InfrahubBranchManagerSync
from .config import Config
from .constants import InfrahubClientMode, Priority
from .convert_object_type import CONVERT_OBJECT_MUTATION, ConversionFieldInput
from .data import RepositoryBranchInfo, RepositoryData, ServerInfo
from .diff import DiffTreeData, NodeDiff, diff_tree_node_to_node_diff, get_diff_summary_query, get_diff_tree_query
from .exceptions import (
    Error,
    GraphQLError,
    NodeNotFoundError,
    NodeNotSavedError,
    ServerNotReachableError,
    ServerNotResponsiveError,
    URLNotFoundError,
    VersionNotSupportedError,
    authentication_error_from_response,
    graphql_error_from_response,
)
from .exceptions.factory import token_expired_in
from .graph_traversal.models import PathTraversalResult, ReachableNodesResult
from .graph_traversal.query import (
    PATH_TRAVERSAL_QUERY,
    REACHABLE_NODES_QUERY,
    build_path_traversal_input,
    build_reachable_nodes_input,
    is_unknown_field_error,
)
from .graphql import MultipartBuilder, Mutation, Query
from .node import InfrahubNode, InfrahubNodeSync
from .node._only import check_only_conflict, only_peer_relationships, only_query_fields
from .object_store import ObjectStore, ObjectStoreSync
from .protocols_base import CoreNode, CoreNodeSync
from .queries import QUERY_RELATIONSHIP_INPUT, QUERY_USER, get_commit_update_mutation, relationship_input_is_object
from .query_groups import InfrahubGroupContext, InfrahubGroupContextSync
from .rate_limit import RateLimitRetryHandler
from .retry import CONNECTION_LOST_EXCEPTIONS, RetryState, TransientRetryHandler
from .schema import GenericSchemaAPI, InfrahubSchema, InfrahubSchemaSync, NodeSchemaAPI
from .store import NodeStore, NodeStoreSync
from .task.manager import InfrahubTaskManager, InfrahubTaskManagerSync
from .timestamp import Timestamp
from .trace_context import trace_context_headers
from .types import AsyncRequester, HTTPMethod, Order, SyncRequester
from .utils import decode_json, get_user_permissions, is_valid_uuid

if TYPE_CHECKING:
    from types import TracebackType

    from httpx._transports.base import AsyncBaseTransport, BaseTransport
    from httpx._types import ProxyTypes

    from .context import RequestContext
    from .node._only import OnlyPeerRelationships, OnlyQueryFields
    from .schema import MainSchemaTypesAPI


SchemaType = TypeVar("SchemaType", bound=CoreNode)
SchemaTypeSync = TypeVar("SchemaTypeSync", bound=CoreNodeSync)


class ProcessRelationsNode(TypedDict):
    nodes: list[InfrahubNode]
    related_nodes: list[InfrahubNode]


class _QueryBuilderArgs(TypedDict):
    """The arguments that the default query builder and the builder for `only` share."""

    offset: int | str | None
    limit: int | str | None
    filters: dict[str, Any] | None
    prefetch_relationships: bool
    partial_match: bool
    property: bool
    order: Order | None
    include_metadata: bool
    include_owners: bool


class ProxyConfig(TypedDict):
    proxy: ProxyTypes | None
    mounts: Mapping[str, AsyncBaseTransport | None] | None


def _is_rewindable(file_content: BinaryIO) -> bool:
    """Whether ``file_content`` can be rewound, so a retried upload can re-send it from the start."""
    seekable = getattr(file_content, "seekable", None)
    return callable(seekable) and bool(seekable())


@contextmanager
def _seekable_upload(file_content: BinaryIO | None) -> Generator[BinaryIO | None, None, None]:
    """Yield ``file_content`` when it can be rewound, otherwise a seekable copy that is closed afterwards.

    A retried upload re-sends the file from the start, which a pipe, a socket or another non-seekable
    stream cannot do: ``_rewind_multipart_files`` would leave it consumed and the retry would carry an
    empty body. Such a stream is copied once, to a temporary file so the size does not matter, before
    the first attempt.
    """
    if file_content is None or _is_rewindable(file_content):
        yield file_content
        return
    with tempfile.TemporaryFile() as buffer:
        shutil.copyfileobj(file_content, buffer)
        buffer.seek(0)
        # TemporaryFile is typed as IO[bytes]; it offers every call the multipart sender makes.
        yield cast("BinaryIO", buffer)


@asynccontextmanager
async def _aseekable_upload(file_content: BinaryIO | None) -> AsyncGenerator[BinaryIO | None, None]:
    """Async counterpart of :func:`_seekable_upload`.

    The copy runs in a worker thread, so draining a slow or large stream does not block the event loop
    for the other tasks sharing it. A thread cannot be interrupted: a cancellation arriving during the
    copy is honoured at once, and the worker keeps the temporary file until its pending ``read`` returns,
    then closes it, so the file is never closed under a worker still writing to it.

    Yields:
        BinaryIO | None: ``file_content`` itself when it can be rewound, otherwise its seekable copy.

    Raises:
        asyncio.CancelledError: If the caller is cancelled during the copy.

    """
    if file_content is None or _is_rewindable(file_content):
        yield file_content
        return
    source: BinaryIO = file_content
    buffer = tempfile.TemporaryFile()  # noqa: SIM115  # the worker closes it if the caller is cancelled mid-copy

    def copy() -> None:
        shutil.copyfileobj(source, buffer)

    def close_after_copy(task: asyncio.Future[None]) -> None:
        if not task.cancelled():
            task.exception()  # nobody is waiting any more; mark a copy error retrieved so asyncio does not log it
        buffer.close()

    copy_task = asyncio.ensure_future(asyncio.to_thread(copy))
    try:
        await asyncio.shield(copy_task)
    except BaseException:
        if copy_task.done():
            buffer.close()
        else:
            copy_task.add_done_callback(close_after_copy)
        raise
    try:
        buffer.seek(0)
        # TemporaryFile is typed as IO[bytes]; it offers every call the multipart sender makes.
        yield cast("BinaryIO", buffer)
    finally:
        buffer.close()


def _rewind_multipart_files(files: dict[str, Any]) -> None:
    """Rewind seekable file objects in a multipart ``files`` payload to position 0.

    httpx reads file-like objects to EOF on send; rewinding before each attempt lets a retried
    upload (e.g. after a 429) carry the full body rather than an already-consumed stream.
    """
    for value in files.values():
        file_obj = value[1] if isinstance(value, tuple) and len(value) > 1 else value
        seek = getattr(file_obj, "seek", None)
        if callable(seek):
            with suppress(OSError, ValueError):  # non-seekable stream: leave as-is
                seek(0)


class ProxyConfigSync(TypedDict):
    proxy: ProxyTypes | None
    mounts: Mapping[str, BaseTransport | None] | None


class ProcessRelationsNodeSync(TypedDict):
    nodes: list[InfrahubNodeSync]
    related_nodes: list[InfrahubNodeSync]


def _should_refresh_token(response: httpx.Response) -> bool:
    """Decide whether a 401 is a stale token worth one silent refresh and retry.

    The wrapper also sees REST responses, and a proxy can answer with anything at all, so a body that
    is not a JSON object carries no refresh signal rather than raising.
    """
    try:
        body = response.json()
    except ValueError:
        return False

    if not isinstance(body, dict):
        return False

    return token_expired_in(body.get("errors", []))


def _can_refresh_token(client: InfrahubClient | InfrahubClientSync) -> bool:
    """Whether this client has a login it could refresh into a working token.

    `login(refresh=True)` returns without touching the auth header unless the client authenticates
    with a username and password, so retrying an API-token client would replay the same stale token
    and earn a second 401 for nothing.
    """
    return client.config.password_authentication


def handle_relogin(
    func: Callable[..., Coroutine[Any, Any, httpx.Response]],
) -> Callable[..., Coroutine[Any, Any, httpx.Response]]:
    @wraps(func)
    async def wrapper(client: InfrahubClient, *args: Any, **kwargs: Any) -> httpx.Response:
        response = await func(client, *args, **kwargs)
        if response.status_code == 401 and _can_refresh_token(client) and _should_refresh_token(response=response):
            await client.login(refresh=True)
            return await func(client, *args, **kwargs)
        return response

    return wrapper


def handle_relogin_sync(func: Callable[..., httpx.Response]) -> Callable[..., httpx.Response]:
    @wraps(func)
    def wrapper(client: InfrahubClientSync, *args: Any, **kwargs: Any) -> httpx.Response:
        response = func(client, *args, **kwargs)
        if response.status_code == 401 and _can_refresh_token(client) and _should_refresh_token(response=response):
            client.login(refresh=True)
            return func(client, *args, **kwargs)
        return response

    return wrapper


def get_kind_as_string(kind: str | type[SchemaType | SchemaTypeSync]) -> str:
    if isinstance(kind, Enum):
        return str(kind.value)
    if isinstance(kind, str):
        return kind
    return kind.__name__


def _normalize_kinds(
    kinds: Iterable[str | type[CoreNode | CoreNodeSync]] | None,
) -> list[str] | None:
    """Convert a list of kind names and/or protocol classes into kind-name strings."""
    if kinds is None:
        return None
    return [get_kind_as_string(kind) for kind in kinds]


def _resolve_node_id(node: str | InfrahubNode | InfrahubNodeSync) -> str:
    """Return a node UUID from either an id string or an InfrahubNode instance.

    Raises:
        NodeNotSavedError: If a node instance without an id is provided.

    """
    if isinstance(node, str):
        return node
    if node.id is None:
        raise NodeNotSavedError("Cannot resolve the id of a node that has not been saved yet.")
    return node.id


def _resolve_traversal_node_id(node: str | InfrahubNode | InfrahubNodeSync, *, role: str) -> str:
    """Resolve a node id for graph traversal, adding traversal context to unsaved-node errors.

    Raises:
        Error: If a node instance without an id is provided.

    """
    try:
        return _resolve_node_id(node)
    except NodeNotSavedError as exc:
        raise Error(f"Cannot use an unsaved node as the graph traversal {role}; save it first.") from exc


class BaseClient:
    """Base class for InfrahubClient and InfrahubClientSync."""

    def __init__(
        self,
        address: str = "",
        config: Config | dict[str, Any] | None = None,
    ) -> None:
        self.client = None
        self.headers = {"content-type": "application/json"}
        self.access_token: str = ""
        self.refresh_token: str = ""
        if isinstance(config, Config):
            self.config = config
        else:
            config = config or {}
            self.config = Config(**config)

        self.default_branch = self.config.default_infrahub_branch
        self.default_timeout = self.config.timeout
        self.config.address = address or self.config.address
        self.insert_tracker = self.config.insert_tracker
        self.log = self.config.logger or logging.getLogger("infrahub_sdk")
        self._rate_limit_handler = RateLimitRetryHandler(
            max_retries=self.config.rate_limit_max_retries,
            backoff_base=self.config.rate_limit_backoff_base,
            backoff_max=self.config.rate_limit_backoff_max,
            enabled=self.config.rate_limit_retry_enabled,
            log=self.log,
        )
        self.address = self.config.address
        self.mode = self.config.mode
        self.pagination_size = self.config.pagination_size
        self._retry_handler = TransientRetryHandler(
            enabled=self.config.retry_on_failure,
            base_delay=self.config.retry_delay,
            max_delay=self.config.retry_max_delay,
            max_duration=self.config.max_retry_duration,
            status_codes=self.config.retry_status_codes,
            log=self.log,
        )

        if self.config.api_token:
            self.headers["X-INFRAHUB-KEY"] = self.config.api_token

        if self.config.priority is not None:
            self.headers["X-Priority"] = self.config.priority.value

        self.max_concurrent_execution = self.config.max_concurrent_execution

        self.update_group_context = self.config.update_group_context
        self.identifier = self.config.identifier
        self.group_context: InfrahubGroupContext | InfrahubGroupContextSync
        self._initialize()
        self._request_context: RequestContext | None = None
        self._relationship_input_object: bool | None = None
        _ = self.config.tls_context  # Early load of the TLS context to catch errors

    @property
    def retry_on_failure(self) -> bool:
        """Whether transient failures are retried. Can be toggled at runtime, e.g. by a long-running generator."""
        return self._retry_handler.enabled

    @retry_on_failure.setter
    def retry_on_failure(self, value: bool) -> None:
        self._retry_handler.enabled = value

    @property
    def retry_delay(self) -> float:
        """Base delay in seconds between retries of a transient failure; doubles per attempt up to retry_max_delay."""
        return self._retry_handler.base_delay

    @retry_delay.setter
    def retry_delay(self, value: float) -> None:
        self._retry_handler.base_delay = value

    def _is_retried_stream_status(self, status_code: int, retry_state: RetryState) -> bool:
        """Whether a streamed response with this status will be retried, so its body is read and closed first.

        A transient status that the handler will not retry, because retries are disabled or the budget is
        spent, is handed to the caller open like any other response.
        """
        if status_code == 429:
            return True
        return self._retry_handler.is_transient_status(status_code) and self._retry_handler.should_retry(retry_state)

    def _initialize(self) -> None:
        """Sets the properties for each version of the client."""

    def _record(self, response: httpx.Response) -> None:
        self.config.custom_recorder.record(response)

    def _echo(self, url: str, query: str, variables: dict | None = None) -> None:
        if self.config.echo_graphql_queries:
            print(f"URL: {url}")
            print(f"QUERY:\n{query}")
            if variables:
                print(f"VARIABLES:\n{ujson.dumps(variables, indent=4)}\n")

    def _request_headers(self, tracker: str | None = None, priority: Priority | None = None) -> dict:
        """Build the per-request header delta to layer over the client's base headers.

        Returns only the request-specific entries (tracker, ``X-Priority``); the base headers
        (auth, ``content-type``, and any client-wide default priority) are merged in per request
        by the transport helpers. Keeping this a delta means the freshest ``self.headers`` — e.g.
        an auth token refreshed during a relogin retry — always applies, while a caller can still
        override any header, including auth, for a single request.
        """
        headers: dict = {}
        if self.insert_tracker and tracker:
            headers["X-Infrahub-Tracker"] = tracker
        effective_priority = priority
        if effective_priority is None and self._request_context is not None:
            effective_priority = self._request_context.priority
        if effective_priority is not None:
            headers["X-Priority"] = effective_priority.value
        return headers

    def _merge_request_headers(self, headers: dict | None) -> dict:
        """Merge a per-request header delta over the client's current base headers and the active trace context.

        Per-request entries take precedence over the client-wide base headers, so a caller may
        override any header (including auth) for a single request, and a token refreshed mid-flight
        during the automatic relogin retry is picked up from the freshly-copied ``self.headers``.
        """
        merged = copy.copy(self.headers or {})
        merged.update(trace_context_headers())
        if headers:
            merged.update(headers)
        return merged

    def _build_timeout(self, timeout: int) -> httpx.Timeout:
        """Build the httpx timeout for a single request.

        ``timeout`` bounds the read, write and pool phases. The connect phase (TCP and TLS
        handshake) is bounded by ``config.connect_timeout`` instead, so an unreachable address
        fails fast rather than consuming the whole request budget, and the caller's ``timeout``
        remains an upper bound for it.
        """
        return httpx.Timeout(timeout=timeout, connect=min(self.config.connect_timeout, timeout))

    @property
    def request_context(self) -> RequestContext | None:
        return self._request_context

    @request_context.setter
    def request_context(self, request_context: RequestContext) -> None:
        self._request_context = request_context

    def start_tracking(
        self,
        identifier: str | None = None,
        params: dict[str, Any] | None = None,
        delete_unused_nodes: bool = False,
        group_type: str | None = None,
        group_params: dict[str, Any] | None = None,
        branch: str | None = None,
    ) -> Self:
        self.mode = InfrahubClientMode.TRACKING
        identifier = identifier or self.identifier or "python-sdk"
        self.set_context_properties(
            identifier=identifier,
            params=params,
            delete_unused_nodes=delete_unused_nodes,
            group_type=group_type,
            group_params=group_params,
            branch=branch,
        )
        return self

    def set_context_properties(
        self,
        identifier: str,
        params: dict[str, str] | None = None,
        delete_unused_nodes: bool = True,
        reset: bool = True,
        group_type: str | None = None,
        group_params: dict[str, Any] | None = None,
        branch: str | None = None,
    ) -> None:
        if reset:
            if isinstance(self, InfrahubClient):
                self.group_context = InfrahubGroupContext(self)
            elif isinstance(self, InfrahubClientSync):
                self.group_context = InfrahubGroupContextSync(self)

        self.group_context.set_properties(
            identifier=identifier,
            params=params,
            delete_unused_nodes=delete_unused_nodes,
            group_type=group_type,
            group_params=group_params,
            branch=branch or self.default_branch,
        )

    def _graphql_url(
        self,
        branch_name: str | None = None,
        at: str | Timestamp | None = None,
    ) -> str:
        url = f"{self.config.address}/graphql"
        if branch_name:
            url += f"/{quote(branch_name, safe='')}"

        url_params = {}
        if at:
            at = Timestamp(at)
            url_params["at"] = at.to_string()
            url += "?" + urlencode(url_params)

        return url

    def _build_ip_address_allocation_query(
        self,
        resource_pool_id: str,
        identifier: str | None = None,
        prefix_length: int | None = None,
        address_type: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> Mutation:
        input_data: dict[str, Any] = {"id": resource_pool_id}

        if identifier:
            input_data["identifier"] = identifier
        if prefix_length:
            input_data["prefix_length"] = prefix_length
        if address_type:
            input_data["prefix_type"] = address_type
        if data:
            input_data["data"] = data

        return Mutation(
            name="AllocateIPAddress",
            mutation="InfrahubIPAddressPoolGetResource",
            query={"ok": None, "node": {"id": None, "kind": None, "identifier": None, "display_label": None}},
            input_data={"data": input_data},
        )

    def _build_ip_prefix_allocation_query(
        self,
        resource_pool_id: str,
        identifier: str | None = None,
        prefix_length: int | None = None,
        member_type: str | None = None,
        prefix_type: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> Mutation:
        input_data: dict[str, Any] = {"id": resource_pool_id}

        if identifier:
            input_data["identifier"] = identifier
        if prefix_length:
            input_data["prefix_length"] = prefix_length
        if member_type:
            if member_type not in {"prefix", "address"}:
                raise ValueError("member_type possible values are 'prefix' or 'address'")
            input_data["member_type"] = member_type
        if prefix_type:
            input_data["prefix_type"] = prefix_type
        if data:
            input_data["data"] = data

        return Mutation(
            name="AllocateIPPrefix",
            mutation="InfrahubIPPrefixPoolGetResource",
            query={"ok": None, "node": {"id": None, "kind": None, "identifier": None, "display_label": None}},
            input_data={"data": input_data},
        )


class InfrahubClient(BaseClient):
    """GraphQL Client to interact with Infrahub."""

    group_context: InfrahubGroupContext

    def _initialize(self) -> None:
        self.schema = InfrahubSchema(self)
        self.branch = InfrahubBranchManager(self)
        self.object_store = ObjectStore(self)
        self.store = NodeStore(default_branch=self.default_branch)
        self.task = InfrahubTaskManager(self)
        self._request_method: AsyncRequester = self.config.requester or self._default_request_method
        self.group_context = InfrahubGroupContext(self)

    async def get_version(self) -> str:
        """Return the Infrahub version."""
        response = await self.execute_graphql(query="query { InfrahubInfo { version }}")
        return response.get("InfrahubInfo", {}).get("version", "")

    async def get_server_information(self) -> ServerInfo:
        """Return the Infrahub server information (version and deployment ID)."""
        response = await self.execute_graphql(
            query="query { InfrahubInfo { version deployment_id }}",
            tracker="query-server-info",
        )
        info = response.get("InfrahubInfo", {})
        return ServerInfo(version=info.get("version", ""), deployment_id=info.get("deployment_id", ""))

    async def _accepts_relationship_input_object(self) -> bool:
        """Tell if the server takes each relationship input as an object with its peers, owners and sources."""
        if self._relationship_input_object is None:
            response = await self.execute_graphql(query=QUERY_RELATIONSHIP_INPUT, tracker="query-relationship-input")
            self._relationship_input_object = relationship_input_is_object(response)
        return self._relationship_input_object

    async def get_user(self) -> dict:
        """Return user information."""
        return await self.execute_graphql(query=QUERY_USER, operation_name="GET_PROFILE_DETAILS")

    async def get_user_permissions(self) -> dict:
        """Return user permissions."""
        user_info = await self.get_user()
        return get_user_permissions(user_info["AccountProfile"]["member_of_groups"]["edges"])

    @overload
    async def create(
        self,
        kind: str,
        data: dict | None = ...,
        branch: str | None = ...,
        **kwargs: Any,
    ) -> InfrahubNode: ...

    @overload
    async def create(
        self,
        kind: type[SchemaType],
        data: dict | None = ...,
        branch: str | None = ...,
        **kwargs: Any,
    ) -> SchemaType: ...

    async def create(
        self,
        kind: str | type[SchemaType],
        data: dict | None = None,
        branch: str | None = None,
        timeout: int | None = None,
        **kwargs: Any,
    ) -> InfrahubNode | SchemaType:
        branch = branch or self.default_branch

        schema = await self.schema.get(kind=kind, branch=branch, timeout=timeout)

        if not data and not kwargs:
            raise ValueError("Either data or a list of keywords but be provided")

        return InfrahubNode(client=self, schema=schema, branch=branch, data=data or kwargs)

    async def delete(self, kind: str | type[SchemaType], id: str, branch: str | None = None) -> None:
        branch = branch or self.default_branch
        schema = await self.schema.get(kind=kind, branch=branch)

        node = InfrahubNode(client=self, schema=schema, branch=branch, data={"id": id})
        await node.delete()

    @overload
    async def get(
        self,
        kind: type[SchemaType],
        raise_when_missing: Literal[False],
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        id: str | None = ...,
        hfid: list[str] | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        populate_store: bool = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        property: bool = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
        **kwargs: Any,
    ) -> SchemaType | None: ...

    @overload
    async def get(
        self,
        kind: type[SchemaType],
        raise_when_missing: Literal[True],
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        id: str | None = ...,
        hfid: list[str] | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        populate_store: bool = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        property: bool = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
        **kwargs: Any,
    ) -> SchemaType: ...

    @overload
    async def get(
        self,
        kind: type[SchemaType],
        raise_when_missing: bool = ...,
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        id: str | None = ...,
        hfid: list[str] | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        populate_store: bool = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        property: bool = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
        **kwargs: Any,
    ) -> SchemaType: ...

    @overload
    async def get(
        self,
        kind: str,
        raise_when_missing: Literal[False],
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        id: str | None = ...,
        hfid: list[str] | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        populate_store: bool = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        property: bool = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
        **kwargs: Any,
    ) -> InfrahubNode | None: ...

    @overload
    async def get(
        self,
        kind: str,
        raise_when_missing: Literal[True],
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        id: str | None = ...,
        hfid: list[str] | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        populate_store: bool = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        property: bool = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
        **kwargs: Any,
    ) -> InfrahubNode: ...

    @overload
    async def get(
        self,
        kind: str,
        raise_when_missing: bool = ...,
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        id: str | None = ...,
        hfid: list[str] | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        populate_store: bool = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        property: bool = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
        **kwargs: Any,
    ) -> InfrahubNode: ...

    async def get(
        self,
        kind: str | type[SchemaType],
        raise_when_missing: bool = True,
        at: Timestamp | None = None,
        branch: str | None = None,
        timeout: int | None = None,
        id: str | None = None,
        hfid: list[str] | None = None,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        populate_store: bool = True,
        fragment: bool = False,
        prefetch_relationships: bool = False,
        property: bool = False,
        include_metadata: bool = False,
        include_owners: bool = False,
        query_name: str | None = None,
        priority: Priority | None = None,
        only: list[str] | None = None,
        **kwargs: Any,
    ) -> InfrahubNode | SchemaType | None:
        """Retrieve a single node of a given kind, by ID, human-friendly ID or other filters.

        Args:
            kind (str): kind of the node to query
            raise_when_missing (bool, optional): Raise NodeNotFoundError when no node matches, instead of returning
                None. Defaults to True.
            at (Timestamp, optional): Time of the query. Defaults to Now.
            branch (str, optional): Name of the branch to query from. Defaults to default_branch.
            timeout (int, optional): Overrides default timeout used when querying the GraphQL API. Specified in seconds.
            id (str, optional): ID of the node. A value that is not a UUID is matched against the kind's default
                filter when it has one.
            hfid (list[str], optional): Human-friendly ID of the node.
            include (list[str], optional): List of attributes or relationships to include in the query.
            exclude (list[str], optional): List of attributes or relationships to exclude from the query.
            populate_store (bool, optional): Flag to indicate whether to populate the store with the retrieved node.
            fragment (bool, optional): Flag to use GraphQL fragments for generic schemas.
            prefetch_relationships (bool, optional): Flag to indicate whether to pre-fetch related node data.
            property (bool, optional): Flag to include the properties of the attributes and relationships.
            include_owners (bool, optional): If True, includes the owners and the sources of the node,
                of its attributes and of its relationships in the query.
            include_metadata (bool, optional): If True, includes node_metadata and relationship_metadata in the query.
            query_name (str, optional): If provided is used as the GraphQL operation name else Get_<kind> is used.
            priority (Priority, optional): Per-request priority emitted as the X-Priority header, overriding the
                client default for these requests only. When None, the client default (if any) is used.
            only (list[str], optional): Fetch only these attributes and relationships, plus `id`, `display_label`
                and `__typename`; name `hfid` to fetch the HFID the server stores. Reading a field that was not
                fetched raises FieldNotLoadedError. Cannot be combined with `include` or `exclude`.
            **kwargs (Any): Additional filter criteria for the query.

        Returns:
            InfrahubNode | None: The node, or None when no node matches and `raise_when_missing` is False.

        Raises:
            FieldSelectionConflictError: `only` is combined with `include` or `exclude`; raised before any request.
            FieldNotFoundError: A name in `only` is not a field of the kind; raised before the data query.
            TypeError: `only` is a string instead of a list of field names; raised before the data query.
            ValueError: No filter was given, or `hfid` was given for a generic kind or a kind without a
                human-friendly ID.
            NodeNotFoundError: No node matches and `raise_when_missing` is True.
            IndexError: More than one node matches.

        """
        check_only_conflict(only=only, include=include, exclude=exclude)
        branch = branch or self.default_branch
        schema = await self.schema.get(kind=kind, branch=branch)
        if query_name is None:
            query_name = f"Get_{schema.kind}"

        filters: MutableMapping[str, Any] = {}

        if id:
            if not is_valid_uuid(id) and isinstance(schema, NodeSchemaAPI) and schema.default_filter:
                filters[schema.default_filter] = id
            else:
                filters["ids"] = [id]
        if hfid:
            if isinstance(schema, NodeSchemaAPI) and schema.human_friendly_id:
                filters["hfid"] = hfid
            else:
                raise ValueError("Cannot filter by HFID if the node doesn't have an HFID defined")
        if kwargs:
            filters.update(kwargs)
        if len(filters) == 0:
            raise ValueError("At least one filter must be provided to get()")

        results = await self.filters(
            kind=kind,
            at=at,
            branch=branch,
            timeout=timeout,
            populate_store=populate_store,
            include=include,
            exclude=exclude,
            fragment=fragment,
            prefetch_relationships=prefetch_relationships,
            property=property,
            include_metadata=include_metadata,
            include_owners=include_owners,
            query_name=query_name,
            priority=priority,
            only=only,
            **filters,
        )

        if len(results) == 0 and raise_when_missing:
            raise NodeNotFoundError(branch_name=branch, node_type=schema.kind, identifier=filters)
        if len(results) == 0 and not raise_when_missing:
            return None
        if len(results) > 1:
            raise IndexError("More than 1 node returned")

        return results[0]

    async def _build_filters_query(
        self,
        schema: MainSchemaTypesAPI,
        branch: str,
        query_name: str,
        filters: dict[str, Any],
        include: list[str] | None,
        exclude: list[str] | None,
        fragment: bool,
        prefetch_relationships: bool,
        partial_match: bool,
        property: bool,
        order: Order | None,
        include_metadata: bool,
        include_owners: bool,
        only: list[str] | None,
    ) -> tuple[Query, OnlyQueryFields | None]:
        """Build the query for every page of a filters call, and, with `only`, where it requests each field.

        Raises:
            FieldNotFoundError: A name in `only` is not a field of the kind or of any kind implementing it.

        """
        node = InfrahubNode(client=self, schema=schema, branch=branch)
        query_args: _QueryBuilderArgs = {
            # Pagination is passed as GraphQL variables so the rendered query text stays
            # identical across pages and can hit the server-side query cache.
            "offset": "$offset",
            "limit": "$limit",
            "filters": filters,
            "prefetch_relationships": prefetch_relationships,
            "partial_match": partial_match,
            "property": property,
            "order": order,
            "include_metadata": include_metadata,
            "include_owners": include_owners,
        }
        if only is None:
            only_fields = None
            query_data = await node.generate_query_data(
                include=include, exclude=exclude, fragment=fragment, **query_args
            )
        else:
            implementing_schemas = (
                [await self.schema.get(kind=implementing_kind, branch=branch) for implementing_kind in schema.used_by]
                if isinstance(schema, GenericSchemaAPI)
                else []
            )
            only_fields = only_query_fields(only=only, schema=schema, implementing_schemas=implementing_schemas)
            query_data = await node._generate_only_query_data(fields=only_fields, **query_args)
        return Query(query=query_data, name=query_name, variables={"offset": int, "limit": int}), only_fields

    async def _process_nodes_and_relationships(
        self,
        response: dict[str, Any],
        schema_kind: str,
        branch: str,
        prefetch_relationships: bool,
        include: list[str] | None,
        timeout: int | None = None,
        only_fields: OnlyQueryFields | None = None,
    ) -> ProcessRelationsNode:
        """Processes InfrahubNode and their Relationships from the GraphQL query response.

        Args:
            response (dict[str, Any]): The response from the GraphQL query.
            schema_kind (str): The kind of schema being queried.
            branch (str): The branch name.
            prefetch_relationships (bool): Flag to indicate whether to pre-fetch relationship data.
            timeout (int, optional): Overrides default timeout used when querying the GraphQL API. Specified in seconds.
            only_fields (OnlyQueryFields, optional): Where the query with `only` requested each field. When given,
                every node and every peer built with it records the `only` list, and peers are built only for the
                relationships named in `only` when `prefetch_relationships` is set.

        Returns:
            ProcessRelationsNodeSync: A TypedDict containing two lists:
                - 'nodes': A list of InfrahubNode objects representing the nodes processed.
                - 'related_nodes': A list of InfrahubNode objects representing the related nodes

        """
        nodes: list[InfrahubNode] = []
        related_nodes: list[InfrahubNode] = []
        only_plans: dict[str, OnlyPeerRelationships] = {}

        for item in response.get(schema_kind, {}).get("edges", []):
            node = await InfrahubNode.from_graphql(client=self, branch=branch, data=item, timeout=timeout)
            nodes.append(node)

            if only_fields is not None:
                kind = node.get_kind()
                if kind not in only_plans:
                    only_plans[kind] = only_peer_relationships(
                        fields=only_fields, kind=kind, prefetch_relationships=prefetch_relationships
                    )
                peers: dict[str, list[InfrahubNode]] = {}
                for rel_name in only_plans[kind].peer_markers:
                    peers[rel_name] = []
                    await node._process_relationships(
                        node_data=item, branch=branch, related_nodes=peers[rel_name], timeout=timeout, names=[rel_name]
                    )
                node._mark_from_only(plan=only_plans[kind], peers=peers)
                related_nodes.extend(peer for rel_peers in peers.values() for peer in rel_peers)
            elif prefetch_relationships or (include and any(rel in include for rel in node._relationships)):
                await node._process_relationships(
                    node_data=item,
                    branch=branch,
                    related_nodes=related_nodes,
                    timeout=timeout,
                )

        return ProcessRelationsNode(nodes=nodes, related_nodes=related_nodes)

    async def count(
        self,
        kind: str | type[SchemaType],
        at: Timestamp | None = None,
        branch: str | None = None,
        timeout: int | None = None,
        partial_match: bool = False,
        query_name: str | None = None,
        priority: Priority | None = None,
        **kwargs: Any,
    ) -> int:
        """Return the number of nodes of a given kind."""
        filters: dict[str, Any] = dict(kwargs)

        if partial_match:
            filters["partial_match"] = True

        schema = await self.schema.get(kind=kind, branch=branch)
        branch = branch or self.default_branch
        if query_name is None:
            query_name = f"Count_{schema.kind}"
        if at:
            at = Timestamp(at)

        data: dict[str, Any] = {
            "count": None,
            "@filters": filters,
        }

        response = await self.execute_graphql(
            query=Query(query={schema.kind: data}, name=query_name).render(),
            branch_name=branch,
            at=at,
            timeout=timeout,
            operation_name=query_name,
            priority=priority,
        )
        return int(response.get(schema.kind, {}).get("count", 0))

    async def traverse_paths(
        self,
        source: str | InfrahubNode,
        destination: str | InfrahubNode,
        *,
        max_depth: int | None = None,
        max_paths: int | None = None,
        kind_filter: list[str | type[SchemaType]] | None = None,
        relationship_filter: list[str] | None = None,
        excluded_namespaces: list[str] | None = None,
        excluded_kinds: list[str | type[SchemaType]] | None = None,
        included_kinds: list[str | type[SchemaType]] | None = None,
        shortest_paths_only: bool | None = None,
        branch: str | None = None,
        at: Timestamp | str | None = None,
        timeout: int | None = None,
    ) -> PathTraversalResult:
        """Find the shortest path(s) between two nodes in the graph.

        Kind filters (``kind_filter``, ``excluded_kinds``, ``included_kinds``) accept
        kind-name strings and/or generated protocol classes. ``relationship_filter``
        matches schema relationship identifiers (for example ``dcimconnector__dcimendpoint``),
        not the per-side names shown in the result.

        Requires Infrahub 1.10 or later.

        Args:
            source: Node to start from, as a UUID string or an ``InfrahubNode`` instance.
            destination: Node to reach, as a UUID string or an ``InfrahubNode`` instance.
            max_depth: Maximum number of relationship hops to explore.
            max_paths: Maximum number of paths to return.
            kind_filter: Only traverse through nodes of these kinds.
            relationship_filter: Only traverse through these schema relationship identifiers.
            excluded_namespaces: Schema namespaces to exclude from traversal.
            excluded_kinds: Node kinds to exclude from traversal.
            included_kinds: Node kinds to re-include when otherwise excluded by default.
            shortest_paths_only: When True (the server default), only return the shortest
                path(s); when False, return all loopless paths (exhaustive mode).
            branch: Name of the branch to query from. Defaults to default_branch.
            at: Time of the query. Defaults to now.
            timeout: Overrides the default GraphQL timeout, in seconds.

        Raises:
            VersionNotSupportedError: If the server does not support graph traversal (pre-1.10).
            GraphQLError: When the GraphQL response contains errors (e.g. unknown node).

        """
        data = build_path_traversal_input(
            _resolve_traversal_node_id(source, role="source"),
            _resolve_traversal_node_id(destination, role="destination"),
            max_depth=max_depth,
            max_paths=max_paths,
            kind_filter=_normalize_kinds(kind_filter),
            relationship_filter=relationship_filter,
            excluded_namespaces=excluded_namespaces,
            excluded_kinds=_normalize_kinds(excluded_kinds),
            included_kinds=_normalize_kinds(included_kinds),
            shortest_paths_only=shortest_paths_only,
        )
        try:
            response = await self.execute_graphql(
                query=PATH_TRAVERSAL_QUERY,
                variables={"data": data},
                branch_name=branch or self.default_branch,
                at=Timestamp(at) if at else None,
                timeout=timeout,
                tracker="query-path-traversal",
                operation_name="InfrahubPathTraversal",
            )
        except GraphQLError as exc:
            if is_unknown_field_error(exc.errors, "InfrahubPathTraversal"):
                raise VersionNotSupportedError("Graph path traversal", "1.10") from exc
            raise
        result = PathTraversalResult.model_validate(response["InfrahubPathTraversal"])
        return result._bind(self, branch or self.default_branch)

    async def path_exists(
        self,
        source: str | InfrahubNode,
        destination: str | InfrahubNode,
        *,
        max_depth: int | None = None,
        kind_filter: list[str | type[SchemaType]] | None = None,
        relationship_filter: list[str] | None = None,
        excluded_namespaces: list[str] | None = None,
        excluded_kinds: list[str | type[SchemaType]] | None = None,
        included_kinds: list[str | type[SchemaType]] | None = None,
        branch: str | None = None,
        at: Timestamp | str | None = None,
        timeout: int | None = None,
    ) -> bool:
        """Return whether at least one path connects ``source`` to ``destination``.

        Convenience wrapper around :meth:`traverse_paths` for checks: it requests a single
        path (the cheapest way to answer "is there a path?") and returns ``True`` if one was
        found. Accepts the same source/destination and filter arguments as ``traverse_paths``.

        Requires Infrahub 1.10 or later.

        Args:
            source: Node to start from, as a UUID string or an ``InfrahubNode`` instance.
            destination: Node to reach, as a UUID string or an ``InfrahubNode`` instance.
            max_depth: Maximum number of relationship hops to explore.
            kind_filter: Only traverse through nodes of these kinds.
            relationship_filter: Only traverse through these schema relationship identifiers.
            excluded_namespaces: Schema namespaces to exclude from traversal.
            excluded_kinds: Node kinds to exclude from traversal.
            included_kinds: Node kinds to re-include when otherwise excluded by default.
            branch: Name of the branch to query from. Defaults to default_branch.
            at: Time of the query. Defaults to now.
            timeout: Overrides the default GraphQL timeout, in seconds.

        Raises:
            VersionNotSupportedError: If the server does not support graph traversal (pre-1.10).
            GraphQLError: When the GraphQL response contains errors (e.g. unknown node).

        """
        result = await self.traverse_paths(
            source,
            destination,
            max_depth=max_depth,
            max_paths=1,
            kind_filter=kind_filter,
            relationship_filter=relationship_filter,
            excluded_namespaces=excluded_namespaces,
            excluded_kinds=excluded_kinds,
            included_kinds=included_kinds,
            branch=branch,
            at=at,
            timeout=timeout,
        )
        return bool(result.paths)

    async def reachable_nodes(
        self,
        source: str | InfrahubNode,
        target_kinds: list[str | type[SchemaType]],
        *,
        max_depth: int | None = None,
        max_results: int | None = None,
        max_paths: int | None = None,
        shortest_paths_only: bool | None = None,
        branch: str | None = None,
        at: Timestamp | str | None = None,
        timeout: int | None = None,
    ) -> ReachableNodesResult:
        """Find all nodes of the given kinds reachable from a source node.

        ``target_kinds`` accepts kind-name strings and/or generated protocol classes.

        Requires Infrahub 1.10 or later.

        Args:
            source: Node to start from, as a UUID string or an ``InfrahubNode`` instance.
            target_kinds: Kinds of nodes to look for, as kind-name strings or protocol classes.
            max_depth: Maximum number of relationship hops to explore.
            max_results: Maximum number of reachable nodes to return.
            max_paths: Maximum number of paths to compute per reachable node.
            shortest_paths_only: When True, only return the shortest path(s) to each node.
            branch: Name of the branch to query from. Defaults to default_branch.
            at: Time of the query. Defaults to now.
            timeout: Overrides the default GraphQL timeout, in seconds.

        Raises:
            VersionNotSupportedError: If the server does not support graph traversal (pre-1.10).
            GraphQLError: When the GraphQL response contains errors (e.g. unknown node).

        """
        data = build_reachable_nodes_input(
            _resolve_traversal_node_id(source, role="source"),
            _normalize_kinds(target_kinds) or [],
            max_depth=max_depth,
            max_results=max_results,
            max_paths=max_paths,
            shortest_paths_only=shortest_paths_only,
        )
        try:
            response = await self.execute_graphql(
                query=REACHABLE_NODES_QUERY,
                variables={"data": data},
                branch_name=branch or self.default_branch,
                at=Timestamp(at) if at else None,
                timeout=timeout,
                tracker="query-reachable-nodes",
                operation_name="InfrahubReachableNodes",
            )
        except GraphQLError as exc:
            if is_unknown_field_error(exc.errors, "InfrahubReachableNodes"):
                raise VersionNotSupportedError("Graph reachable-nodes traversal", "1.10") from exc
            raise
        result = ReachableNodesResult.model_validate(response["InfrahubReachableNodes"])
        return result._bind(self, branch or self.default_branch)

    @overload
    async def all(
        self,
        kind: type[SchemaType],
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        populate_store: bool = ...,
        offset: int | None = ...,
        limit: int | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        property: bool = ...,
        parallel: bool = ...,
        order: Order | None = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
    ) -> list[SchemaType]: ...

    @overload
    async def all(
        self,
        kind: str,
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        populate_store: bool = ...,
        offset: int | None = ...,
        limit: int | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        property: bool = ...,
        parallel: bool = ...,
        order: Order | None = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
    ) -> list[InfrahubNode]: ...

    async def all(
        self,
        kind: str | type[SchemaType],
        at: Timestamp | None = None,
        branch: str | None = None,
        timeout: int | None = None,
        populate_store: bool = True,
        offset: int | None = None,
        limit: int | None = None,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        fragment: bool = False,
        prefetch_relationships: bool = False,
        property: bool = False,
        parallel: bool = False,
        order: Order | None = None,
        include_metadata: bool = False,
        include_owners: bool = False,
        query_name: str | None = None,
        priority: Priority | None = None,
        only: list[str] | None = None,
    ) -> list[InfrahubNode] | list[SchemaType]:
        """Retrieve all nodes of a given kind.

        Args:
            kind (str): kind of the nodes to query
            at (Timestamp, optional): Time of the query. Defaults to Now.
            branch (str, optional): Name of the branch to query from. Defaults to default_branch.
            populate_store (bool, optional): Flag to indicate whether to populate the store with the retrieved nodes.
            timeout (int, optional): Overrides default timeout used when querying the GraphQL API. Specified in seconds.
            offset (int, optional): The offset for pagination.
            limit (int, optional): The limit for pagination.
            include (list[str], optional): List of attributes or relationships to include in the query.
            exclude (list[str], optional): List of attributes or relationships to exclude from the query.
            only (list[str], optional): Fetch only these attributes and relationships, plus `id`, `display_label`
                and `__typename`; name `hfid` to fetch the HFID the server stores. Reading a field that was not
                fetched raises FieldNotLoadedError. Cannot be combined with `include` or `exclude`.
            fragment (bool, optional): Flag to use GraphQL fragments for generic schemas.
            prefetch_relationships (bool, optional): Flag to indicate whether to pre-fetch related node data.
            parallel (bool, optional): Whether to use parallel processing for the query.
            order (Order, optional): Ordering related options. Setting `disable=True` enhances performances.
            include_owners (bool, optional): If True, includes the owners and the sources of the node,
                of its attributes and of its relationships in the query.
            include_metadata (bool, optional): If True, includes node_metadata and relationship_metadata in the query.
            query_name (str, optional): If provided is used as the GraphQL operation name else All_<kind> is used.
            priority (Priority, optional): Per-request priority emitted as the X-Priority header, overriding the
                client default for these requests only. When None, the client default (if any) is used.

        Returns:
            list[InfrahubNode]: List of Nodes

        Raises:
            FieldSelectionConflictError: `only` is combined with `include` or `exclude`; raised before any request.
            FieldNotFoundError: A name in `only` is not a field of the kind; raised before the data query.
            TypeError: `only` is a string instead of a list of field names; raised before the data query.

        """
        if query_name is None:
            query_name = f"All_{get_kind_as_string(kind=kind)}"
        return await self.filters(
            kind=kind,
            at=at,
            branch=branch,
            timeout=timeout,
            populate_store=populate_store,
            offset=offset,
            limit=limit,
            include=include,
            exclude=exclude,
            fragment=fragment,
            prefetch_relationships=prefetch_relationships,
            property=property,
            parallel=parallel,
            order=order,
            include_metadata=include_metadata,
            include_owners=include_owners,
            query_name=query_name,
            priority=priority,
            only=only,
        )

    @overload
    async def filters(
        self,
        kind: type[SchemaType],
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        populate_store: bool = ...,
        offset: int | None = ...,
        limit: int | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        partial_match: bool = ...,
        property: bool = ...,
        parallel: bool = ...,
        order: Order | None = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
        **kwargs: Any,
    ) -> list[SchemaType]: ...

    @overload
    async def filters(
        self,
        kind: str,
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        populate_store: bool = ...,
        offset: int | None = ...,
        limit: int | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        partial_match: bool = ...,
        property: bool = ...,
        parallel: bool = ...,
        order: Order | None = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
        **kwargs: Any,
    ) -> list[InfrahubNode]: ...

    async def filters(  # noqa: C901
        self,
        kind: str | type[SchemaType],
        at: Timestamp | None = None,
        branch: str | None = None,
        timeout: int | None = None,
        populate_store: bool = True,
        offset: int | None = None,
        limit: int | None = None,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        fragment: bool = False,
        prefetch_relationships: bool = False,
        partial_match: bool = False,
        property: bool = False,
        parallel: bool = False,
        order: Order | None = None,
        include_metadata: bool = False,
        include_owners: bool = False,
        query_name: str | None = None,
        priority: Priority | None = None,
        only: list[str] | None = None,
        **kwargs: Any,
    ) -> list[InfrahubNode] | list[SchemaType]:
        """Retrieve nodes of a given kind based on provided filters.

        Args:
            kind (str): kind of the nodes to query
            at (Timestamp, optional): Time of the query. Defaults to Now.
            branch (str, optional): Name of the branch to query from. Defaults to default_branch.
            timeout (int, optional): Overrides default timeout used when querying the GraphQL API. Specified in seconds.
            populate_store (bool, optional): Flag to indicate whether to populate the store with the retrieved nodes.
            offset (int, optional): The offset for pagination.
            limit (int, optional): The limit for pagination.
            include (list[str], optional): List of attributes or relationships to include in the query.
            exclude (list[str], optional): List of attributes or relationships to exclude from the query.
            only (list[str], optional): Fetch only these attributes and relationships, plus `id`, `display_label`
                and `__typename`; name `hfid` to fetch the HFID the server stores. Reading a field that was not
                fetched raises FieldNotLoadedError. Cannot be combined with `include` or `exclude`.
            fragment (bool, optional): Flag to use GraphQL fragments for generic schemas.
            prefetch_relationships (bool, optional): Flag to indicate whether to pre-fetch related node data.
            partial_match (bool, optional): Allow partial match of filter criteria for the query.
            parallel (bool, optional): Whether to use parallel processing for the query.
            order (Order, optional): Ordering related options. Setting `disable=True` enhances performances.
            include_owners (bool, optional): If True, includes the owners and the sources of the node,
                of its attributes and of its relationships in the query.
            include_metadata (bool, optional): If True, includes node_metadata and relationship_metadata in the query.
            query_name (str, optional): If provided is used as the GraphQL operation name else Filters_<kind> is used.
            priority (Priority, optional): Per-request priority emitted as the X-Priority header, overriding the
                client default for these requests only. When None, the client default (if any) is used.
            **kwargs (Any): Additional filter criteria for the query.

        Returns:
            list[InfrahubNode]: List of Nodes that match the given filters.

        Raises:
            FieldSelectionConflictError: `only` is combined with `include` or `exclude`; raised before any request.
            FieldNotFoundError: A name in `only` is not a field of the kind; raised before the data query.
            TypeError: `only` is a string instead of a list of field names; raised before the data query.

        """
        check_only_conflict(only=only, include=include, exclude=exclude)
        branch = branch or self.default_branch
        schema = await self.schema.get(kind=kind, branch=branch)
        if query_name is None:
            query_name = f"Filters_{schema.kind}"
        if at:
            at = Timestamp(at)

        filters = kwargs
        pagination_size = self.pagination_size

        query, only_fields = await self._build_filters_query(
            schema=schema,
            branch=branch,
            query_name=query_name,
            filters=filters,
            include=include,
            exclude=exclude,
            fragment=fragment,
            prefetch_relationships=prefetch_relationships,
            partial_match=partial_match,
            property=property,
            order=order,
            include_metadata=include_metadata,
            include_owners=include_owners,
            only=only,
        )
        query_str = query.render()

        async def process_page(page_offset: int, page_number: int) -> tuple[dict, ProcessRelationsNode]:
            """Process a single page of results."""
            response = await self.execute_graphql(
                query=query_str,
                variables={
                    "offset": page_offset if offset is None else offset,
                    "limit": limit or pagination_size,
                },
                branch_name=branch,
                at=at,
                tracker=f"query-{str(schema.kind).lower()}-page{page_number}",
                timeout=timeout,
                operation_name=query.name,
                priority=priority,
            )

            process_result: ProcessRelationsNode = await self._process_nodes_and_relationships(
                response=response,
                schema_kind=schema.kind,
                branch=branch,
                prefetch_relationships=prefetch_relationships,
                timeout=timeout,
                include=include,
                only_fields=only_fields,
            )
            return response, process_result

        async def process_batch() -> tuple[list[InfrahubNode], list[InfrahubNode]]:
            """Process queries in parallel mode."""
            nodes = []
            related_nodes = []
            batch_process = await self.create_batch()
            count = await self.count(
                kind=schema.kind, branch=branch, partial_match=partial_match, priority=priority, **filters
            )
            total_pages = (count + pagination_size - 1) // pagination_size

            for page_number in range(1, total_pages + 1):
                page_offset = (page_number - 1) * pagination_size
                batch_process.add(task=process_page, page_offset=page_offset, page_number=page_number)

            async for _, response in batch_process.execute():
                nodes.extend(response[1]["nodes"])
                related_nodes.extend(response[1]["related_nodes"])

            return nodes, related_nodes

        async def process_non_batch() -> tuple[list[InfrahubNode], list[InfrahubNode]]:
            """Process queries without parallel mode."""
            nodes = []
            related_nodes = []
            has_remaining_items = True
            page_number = 1

            while has_remaining_items:
                page_offset = (page_number - 1) * pagination_size
                response, process_result = await process_page(page_offset=page_offset, page_number=page_number)

                nodes.extend(process_result["nodes"])
                related_nodes.extend(process_result["related_nodes"])
                remaining_items = response[schema.kind].get("count", 0) - (page_offset + pagination_size)
                if remaining_items < 0 or offset is not None or limit is not None:
                    has_remaining_items = False
                page_number += 1

            return nodes, related_nodes

        # Select parallel or non-parallel processing
        nodes, related_nodes = await (process_batch() if parallel else process_non_batch())

        if populate_store:
            for node in nodes:
                if node.id:
                    self.store.set(node=node)
            related_nodes = list(set(related_nodes))
            for node in related_nodes:
                if node.id:
                    self.store.set(node=node)
        return nodes

    def clone(self, branch: str | None = None) -> InfrahubClient:
        """Return a new client with a copy of this client's configuration and request context.

        Args:
            branch: Branch that the new client targets by default. When set, it takes
                priority over `default_branch_from_git`, and the new client does not
                read its branch from the local Git repository. When not set, the new
                client finds its default branch the same way this client did.
        """
        clone = InfrahubClient(config=self.config.clone(branch=branch))
        clone._request_context = self._request_context.model_copy(deep=True) if self._request_context else None
        clone._relationship_input_object = self._relationship_input_object
        return clone

    async def execute_graphql(
        self,
        query: str,
        variables: dict | None = None,
        branch_name: str | None = None,
        at: str | Timestamp | None = None,
        timeout: int | None = None,
        tracker: str | None = None,
        operation_name: str | None = None,
        priority: Priority | None = None,
    ) -> dict:
        """Execute a GraphQL query (or mutation).

        If retry_on_failure is True, transient failures (connection errors, timeouts, transient HTTP statuses and
        GraphQL errors the server flags as transient) are retried until max_retry_duration is exhausted, or
        indefinitely when max_retry_duration is 0.

        Args:
            query (_type_): GraphQL Query to execute, can be a query or a mutation
            variables (dict, optional): Variables to pass along with the GraphQL query. Defaults to None.
            branch_name (str, optional): Name of the branch on which the query will be executed. Defaults to None.
            at (str, optional): Time when the query should be executed. Defaults to None.
            timeout (int, optional): Timeout in second for the query. Defaults to None.
            operation_name (str, optional): GraphQL operation name, sent as `operationName` in the request payload
                so tracing/observability tools can identify the operation. Defaults to None.
            priority (Priority, optional): Per-request priority emitted as the X-Priority header. Overrides the
                client-wide default for this request only. When None, the client default (if any) is used.

        Returns:
            dict: The GraphQL data payload (response["data"]).

        Raises:
            GraphQLError: When the GraphQL response contains errors that are not transient, or transient ones
                once the retry budget is exhausted.
            ServerNotReachableError: If the server is not reachable, after exhausting retries when enabled.
            ServerNotResponsiveError: If the server does not answer before the timeout, after exhausting retries.
            AuthenticationError: If the server returns a 401 or 403 response.
            URLNotFoundError: If the server returns a 404 response.

        """  # noqa: DOC501  # raises via a factory, whose name ruff reads as the exception's
        branch_name = branch_name or self.default_branch
        url = self._graphql_url(branch_name=branch_name, at=at)

        payload: dict[str, str | dict] = {"query": query}
        if variables:
            payload["variables"] = variables
        if operation_name:
            payload["operationName"] = operation_name

        headers = self._request_headers(tracker=tracker, priority=priority)

        self._echo(url=url, query=query, variables=variables)

        retry_state = self._retry_handler.new_state()
        while True:
            resp = await self._post(url=url, payload=payload, headers=headers, timeout=timeout, retry_state=retry_state)
            try:
                resp.raise_for_status()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in {401, 403}:
                    raise authentication_error_from_response(response=exc.response) from exc
                if exc.response.status_code == 404:
                    raise URLNotFoundError(url=url) from exc
                # Any other status falls through: the body is expected to carry a GraphQL error envelope.

            response = decode_json(response=resp)

            if "errors" in response:
                errors = response["errors"]
                if self._retry_handler.is_transient_graphql_errors(errors) and self._retry_handler.should_retry(
                    retry_state
                ):
                    await self._retry_handler.asleep_before_retry(
                        state=retry_state, url=url, reason=self._retry_handler.describe_graphql_errors(errors)
                    )
                    continue
                raise graphql_error_from_response(errors=errors, query=query, variables=variables)

            return response["data"]

        # TODO add a special method to execute mutation that will check if the method returned OK

    async def _execute_graphql_with_file(
        self,
        query: str,
        variables: dict | None = None,
        file_content: BinaryIO | None = None,
        file_name: str | None = None,
        branch_name: str | None = None,
        timeout: int | None = None,
        tracker: str | None = None,
        operation_name: str | None = None,
        priority: Priority | None = None,
    ) -> dict:
        """Execute a GraphQL mutation with a file upload using multipart/form-data.

        This method follows the GraphQL Multipart Request Spec for file uploads.
        The file is attached to the 'file' variable in the mutation. Transient failures, including GraphQL
        errors the server flags as transient, are retried like in ``execute_graphql`` when retry_on_failure is
        enabled; the file is rewound before every attempt, and a non-seekable stream is copied once up front so
        every attempt carries the full body.

        Args:
            query: GraphQL mutation query that includes a $file variable of type Upload!
            variables: Variables to pass along with the GraphQL query.
            file_content: The file content as a file-like object (BinaryIO).
            file_name: The name of the file being uploaded.
            branch_name: Name of the branch on which the mutation will be executed.
            timeout: Timeout in seconds for the query.
            tracker: Optional tracker for request tracing.
            priority: Per-request priority emitted as the X-Priority header, overriding the client
                default for this request only. When None, the client default (if any) is used.

        Returns:
            dict: The GraphQL data payload (response["data"]).

        Raises:
            GraphQLError: When the GraphQL response contains errors.
            AuthenticationError: If the server returns a 401 or 403 response.
            httpx.HTTPStatusError: For any other non-2xx response.

        """  # noqa: DOC501  # raises via a factory, whose name ruff reads as the exception's
        branch_name = branch_name or self.default_branch
        url = self._graphql_url(branch_name=branch_name)

        # Prepare variables with file placeholder
        variables = variables or {}
        variables["file"] = None

        # content-type is popped from the base headers by _post_multipart (httpx sets the
        # multipart boundary itself); only the request-specific delta is built here.
        headers = self._request_headers(tracker=tracker, priority=priority)

        self._echo(url=url, query=query, variables=variables)

        retry_state = self._retry_handler.new_state()
        async with _aseekable_upload(file_content) as upload:
            while True:
                resp = await self._post_multipart(
                    url=url,
                    query=query,
                    variables=variables,
                    file_content=upload,
                    file_name=file_name or "upload",
                    headers=headers,
                    timeout=timeout,
                    operation_name=operation_name,
                    retry_state=retry_state,
                )

                try:
                    resp.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code in {401, 403}:
                        raise authentication_error_from_response(response=exc.response) from exc
                    raise
                response = decode_json(response=resp)

                if "errors" in response:
                    errors = response["errors"]
                    if self._retry_handler.is_transient_graphql_errors(errors) and self._retry_handler.should_retry(
                        retry_state
                    ):
                        await self._retry_handler.asleep_before_retry(
                            state=retry_state, url=url, reason=self._retry_handler.describe_graphql_errors(errors)
                        )
                        continue
                    raise graphql_error_from_response(errors=errors, query=query, variables=variables)

                return response["data"]

    @handle_relogin
    async def _post_multipart(
        self,
        url: str,
        query: str,
        variables: dict,
        file_content: BinaryIO | None,
        file_name: str,
        headers: dict | None = None,
        timeout: int | None = None,
        operation_name: str | None = None,
        retry_state: RetryState | None = None,
    ) -> httpx.Response:
        """Execute a HTTP POST with multipart/form-data for GraphQL file uploads.

        The file_content is streamed directly from the file-like object, avoiding loading the entire file into memory for large files.
        """
        await self.login()

        headers = self._merge_request_headers(headers)
        # Remove content-type - httpx sets it (with the multipart boundary) itself
        headers.pop("content-type", None)

        # Build the multipart form data according to GraphQL Multipart Request Spec
        files = MultipartBuilder.build_payload(
            query=query,
            variables=variables,
            file_content=file_content,
            file_name=file_name,
            operation_name=operation_name,
        )

        return await self._request_multipart(
            url=url, headers=headers, timeout=timeout or self.default_timeout, files=files, retry_state=retry_state
        )

    def _build_proxy_config(self) -> ProxyConfig:
        """Build proxy configuration for httpx AsyncClient."""
        proxy_config: ProxyConfig = {"proxy": None, "mounts": None}
        if self.config.proxy:
            proxy_config["proxy"] = self.config.proxy
        elif self.config.proxy_mounts.is_set:
            proxy_config["mounts"] = {
                key: httpx.AsyncHTTPTransport(proxy=value)
                for key, value in self.config.proxy_mounts.model_dump(by_alias=True).items()
            }
        return proxy_config

    async def _request_multipart(
        self,
        url: str,
        headers: dict[str, Any],
        timeout: int,
        files: dict[str, Any],
        retry_state: RetryState | None = None,
    ) -> httpx.Response:
        """Execute a multipart HTTP POST request.

        Raises:
            ServerNotReachableError: If we are not able to connect to the server.
            ServerNotResponsiveError: If the server didn't respond before the timeout expired.

        """

        async def send() -> httpx.Response:
            _rewind_multipart_files(files)
            async with httpx.AsyncClient(**self._build_proxy_config(), verify=self.config.tls_context) as client:
                try:
                    return await client.post(
                        url=url, headers=headers, timeout=self._build_timeout(timeout), files=files
                    )
                except CONNECTION_LOST_EXCEPTIONS as exc:
                    raise ServerNotReachableError(address=self.address) from exc
                except httpx.TimeoutException as exc:
                    raise ServerNotResponsiveError(url=url, timeout=timeout) from exc

        async def send_with_rate_limit() -> httpx.Response:
            return await self._rate_limit_handler.asend(send=send, url=url)

        response = await self._retry_handler.asend(send=send_with_rate_limit, url=url, state=retry_state)
        self._record(response)
        return response

    @handle_relogin
    async def _post(
        self,
        url: str,
        payload: dict,
        headers: dict | None = None,
        timeout: int | None = None,
        retry_state: RetryState | None = None,
    ) -> httpx.Response:
        """Execute a HTTP POST with HTTPX.

        ``retry_state`` lets a caller that retries on its own (``execute_graphql``) share one retry budget
        with the transport-level retries performed by ``_request``.

        Raises:
            ServerNotReachableError: If we are not able to connect to the server.
            ServerNotResponsiveError: If the server didn't respond before the timeout expired.

        """
        await self.login()

        headers = self._merge_request_headers(headers)

        return await self._request(
            url=url,
            method=HTTPMethod.POST,
            headers=headers,
            timeout=timeout or self.default_timeout,
            payload=payload,
            retry_state=retry_state,
        )

    @handle_relogin
    async def _get(self, url: str, headers: dict | None = None, timeout: int | None = None) -> httpx.Response:
        """Execute a HTTP GET with HTTPX.

        Raises:
            ServerNotReachableError: If we are not able to connect to the server.
            ServerNotResponsiveError: If the server didn't respond before the timeout expired.

        """
        await self.login()

        headers = self._merge_request_headers(headers)

        return await self._request(
            url=url,
            method=HTTPMethod.GET,
            headers=headers,
            timeout=timeout or self.default_timeout,
        )

    @handle_relogin
    async def _put(
        self, url: str, payload: dict, headers: dict | None = None, timeout: int | None = None
    ) -> httpx.Response:
        """Execute a HTTP PUT with HTTPX.

        Raises:
            ServerNotReachableError: If we are not able to connect to the server.
            ServerNotResponsiveError: If the server didn't respond before the timeout expired.

        """
        await self.login()

        headers = self._merge_request_headers(headers)

        return await self._request(
            url=url,
            method=HTTPMethod.PUT,
            headers=headers,
            timeout=timeout or self.default_timeout,
            payload=payload,
        )

    @handle_relogin
    async def _delete(self, url: str, headers: dict | None = None, timeout: int | None = None) -> httpx.Response:
        """Execute a HTTP DELETE with HTTPX.

        Raises:
            ServerNotReachableError: If we are not able to connect to the server.
            ServerNotResponsiveError: If the server didn't respond before the timeout expired.

        """
        await self.login()

        headers = self._merge_request_headers(headers)

        return await self._request(
            url=url,
            method=HTTPMethod.DELETE,
            headers=headers,
            timeout=timeout or self.default_timeout,
        )

    @asynccontextmanager
    async def _get_streaming(
        self,
        url: str,
        headers: dict | None = None,
        timeout: int | None = None,
        retry_state: RetryState | None = None,
    ) -> AsyncGenerator[httpx.Response, None]:
        """Execute a streaming HTTP GET with HTTPX.

        Returns an async context manager that yields the streaming response.
        Use this for downloading large files without loading into memory.

        Only the stream initiation is retried here: a transient failure while the caller reads the body is
        raised as ``ServerNotResponsiveError``. Pass ``retry_state`` from an outer loop that restarts the whole
        transfer, such as the file handler's download to disk, so both share one retry budget.

        Yields:
            httpx.Response: The streaming HTTP response.

        Raises:
            ServerNotReachableError: If we are not able to connect to the server.
            ServerNotResponsiveError: If the server didn't respond before the timeout expired, or the
                connection was lost while the caller was reading the body.

        """
        await self.login()

        headers = self._merge_request_headers(headers)

        request_timeout = timeout or self.default_timeout
        async with httpx.AsyncClient(**self._build_proxy_config(), verify=self.config.tls_context) as client:
            open_stream: dict[str, AsyncExitStack] = {}
            retry_state = retry_state or self._retry_handler.new_state()

            async def send() -> httpx.Response:
                # Retry stream initiation only (a 429 or a transient status arrives in the headers
                # before the body): a failed attempt is read and closed here, a successful stream is
                # left open for the caller and closed afterwards.
                stack = AsyncExitStack()
                try:
                    response = await stack.enter_async_context(
                        client.stream(
                            method="GET", url=url, headers=headers, timeout=self._build_timeout(request_timeout)
                        )
                    )
                except CONNECTION_LOST_EXCEPTIONS as exc:
                    raise ServerNotReachableError(address=self.address) from exc
                except httpx.TimeoutException as exc:
                    raise ServerNotResponsiveError(url=url, timeout=request_timeout) from exc
                if self._is_retried_stream_status(response.status_code, retry_state):
                    try:
                        await response.aread()
                    finally:
                        await stack.aclose()
                else:
                    open_stream["stack"] = stack
                return response

            async def send_with_rate_limit() -> httpx.Response:
                return await self._rate_limit_handler.asend(send=send, url=url)

            try:
                response = await self._retry_handler.asend(send=send_with_rate_limit, url=url, state=retry_state)
                try:
                    yield response
                finally:
                    stack = open_stream.get("stack")
                    if stack is not None:
                        await stack.aclose()
            except CONNECTION_LOST_EXCEPTIONS as exc:
                # Stream initiation maps its own failures inside send(); this is the body read breaking off.
                raise ServerNotResponsiveError(
                    url=url, message=f"Connection to '{url}' was lost while reading the response."
                ) from exc
            except httpx.TimeoutException as exc:
                raise ServerNotResponsiveError(url=url, timeout=request_timeout) from exc

    async def _request(
        self,
        url: str,
        method: HTTPMethod,
        headers: dict[str, Any],
        timeout: int,
        payload: dict | None = None,
        retry_state: RetryState | None = None,
    ) -> httpx.Response:
        async def send() -> httpx.Response:
            return await self._request_method(url=url, method=method, headers=headers, timeout=timeout, payload=payload)

        async def send_with_rate_limit() -> httpx.Response:
            return await self._rate_limit_handler.asend(send=send, url=url)

        response = await self._retry_handler.asend(send=send_with_rate_limit, url=url, state=retry_state)
        self._record(response)
        return response

    async def _default_request_method(
        self,
        url: str,
        method: HTTPMethod,
        headers: dict[str, Any],
        timeout: int,
        payload: dict | None = None,
    ) -> httpx.Response:
        params: dict[str, Any] = {}
        if payload:
            params["json"] = payload

        async with httpx.AsyncClient(**self._build_proxy_config(), verify=self.config.tls_context) as client:
            try:
                response = await client.request(
                    method=method.value,
                    url=url,
                    headers=headers,
                    timeout=self._build_timeout(timeout),
                    **params,
                )
            except CONNECTION_LOST_EXCEPTIONS as exc:
                raise ServerNotReachableError(address=self.address) from exc
            except httpx.TimeoutException as exc:
                raise ServerNotResponsiveError(url=url, timeout=timeout) from exc

        return response

    async def refresh_login(self) -> None:
        if not self.refresh_token:
            return

        url = f"{self.address}/api/auth/refresh"
        response = await self._request(
            url=url,
            method=HTTPMethod.POST,
            headers={
                "content-type": "application/json",
                "Authorization": f"Bearer {self.refresh_token}",
            },
            timeout=self.default_timeout,
        )

        response.raise_for_status()
        data = decode_json(response=response)
        self.access_token = data["access_token"]
        self.headers["Authorization"] = f"Bearer {self.access_token}"

    async def login(self, refresh: bool = False) -> None:
        if not self.config.password_authentication:
            return

        if self.access_token and not refresh:
            return

        if self.refresh_token and refresh:
            try:
                await self.refresh_login()
                return
            except httpx.HTTPStatusError as exc:
                # If we got a 401 while trying to refresh a token we must restart the authentication process
                # Other status codes indicate other errors
                if exc.response.status_code != 401:
                    raise authentication_error_from_response(response=exc.response) from exc

        url = f"{self.address}/api/auth/login"
        response = await self._request(
            url=url,
            method=HTTPMethod.POST,
            payload={
                "username": self.config.username,
                "password": self.config.password,
            },
            headers={"content-type": "application/json"},
            timeout=self.default_timeout,
        )

        response.raise_for_status()
        data = decode_json(response=response)
        self.access_token = data["access_token"]
        self.refresh_token = data["refresh_token"]
        self.headers["Authorization"] = f"Bearer {self.access_token}"

    async def query_gql_query(
        self,
        name: str,
        variables: dict | None = None,
        update_group: bool = False,
        subscribers: list[str] | None = None,
        params: dict | None = None,
        branch_name: str | None = None,
        at: str | None = None,
        timeout: int | None = None,
        tracker: str | None = None,
    ) -> dict:
        url = f"{self.address}/api/query/{name}"
        url_params = copy.deepcopy(params or {})
        url_params["branch"] = branch_name or self.default_branch

        headers = self._request_headers(tracker=tracker)

        if at:
            url_params["at"] = at

        if subscribers:
            url_params["subscribers"] = subscribers

        url_params["update_group"] = str(update_group).lower()

        if url_params:
            url_params_str: list[tuple[str, str]] = []
            url_params_dict = {}
            for key, value in url_params.items():
                if isinstance(value, (list)):
                    url_params_str.extend((key, item) for item in value)
                else:
                    url_params_dict[key] = value

            url += "?"
            if url_params_dict:
                url += urlencode(url_params_dict) + "&"
            if url_params_str:
                url += urlencode(url_params_str)

        payload = {}
        if variables:
            payload["variables"] = variables

        resp = await self._post(
            url=url,
            headers=headers,
            payload=payload,
            timeout=timeout or self.default_timeout,
        )

        resp.raise_for_status()

        return decode_json(response=resp)

    async def create_diff(
        self,
        branch: str,
        name: str,
        from_time: datetime,
        to_time: datetime,
        wait_until_completion: bool = True,
        priority: Priority | None = None,
    ) -> bool | str:
        if from_time > to_time:
            raise ValueError("from_time must be <= to_time")
        input_data = {
            "wait_until_completion": wait_until_completion,
            "data": {
                "name": name,
                "branch": branch,
                "from_time": from_time.isoformat(),
                "to_time": to_time.isoformat(),
            },
        }

        mutation_query = MUTATION_QUERY_TASK if not wait_until_completion else {"ok": None}
        query = Mutation(mutation="DiffUpdate", input_data=input_data, query=mutation_query)
        response = await self.execute_graphql(query=query.render(), tracker="mutation-diff-update", priority=priority)

        if not wait_until_completion and "task" in response["DiffUpdate"]:
            return response["DiffUpdate"]["task"]["id"]

        return response["DiffUpdate"]["ok"]

    async def get_diff_summary(
        self,
        branch: str,
        name: str | None = None,
        from_time: datetime | None = None,
        to_time: datetime | None = None,
        timeout: int | None = None,
        tracker: str | None = None,
        priority: Priority | None = None,
    ) -> list[NodeDiff]:
        query = get_diff_summary_query()
        input_data = {"branch_name": branch}
        if name:
            input_data["name"] = name
        if from_time and to_time and from_time > to_time:
            raise ValueError("from_time must be <= to_time")
        if from_time:
            input_data["from_time"] = from_time.isoformat()
        if to_time:
            input_data["to_time"] = to_time.isoformat()
        response = await self.execute_graphql(
            query=query,
            branch_name=branch,
            timeout=timeout,
            tracker=tracker,
            variables=input_data,
            operation_name="GetDiffSummary",
            priority=priority,
        )

        node_diffs: list[NodeDiff] = []
        diff_tree = response["DiffTree"]

        if diff_tree is None or "nodes" not in diff_tree:
            return []
        for node_dict in diff_tree["nodes"]:
            node_diff = diff_tree_node_to_node_diff(node_dict=node_dict, branch_name=branch)
            node_diffs.append(node_diff)

        return node_diffs

    async def get_diff_tree(
        self,
        branch: str,
        name: str | None = None,
        from_time: datetime | None = None,
        to_time: datetime | None = None,
        timeout: int | None = None,
        tracker: str | None = None,
        priority: Priority | None = None,
    ) -> DiffTreeData | None:
        """Get complete diff tree with metadata and nodes.

        Returns None if no diff exists.

        Raises:
            ValueError: If ``from_time`` is later than ``to_time``.

        """
        query = get_diff_tree_query()
        input_data = {"branch_name": branch}
        if name:
            input_data["name"] = name
        if from_time and to_time and from_time > to_time:
            raise ValueError("from_time must be <= to_time")
        if from_time:
            input_data["from_time"] = from_time.isoformat()
        if to_time:
            input_data["to_time"] = to_time.isoformat()

        response = await self.execute_graphql(
            query=query.render(),
            branch_name=branch,
            timeout=timeout,
            tracker=tracker,
            variables=input_data,
            operation_name=query.name,
            priority=priority,
        )

        diff_tree = response["DiffTree"]
        if diff_tree is None:
            return None

        # Convert nodes to NodeDiff objects
        node_diffs: list[NodeDiff] = []
        if "nodes" in diff_tree:
            for node_dict in diff_tree["nodes"]:
                node_diff = diff_tree_node_to_node_diff(node_dict=node_dict, branch_name=branch)
                node_diffs.append(node_diff)

        return DiffTreeData(
            num_added=diff_tree.get("num_added") or 0,
            num_updated=diff_tree.get("num_updated") or 0,
            num_removed=diff_tree.get("num_removed") or 0,
            num_conflicts=diff_tree.get("num_conflicts") or 0,
            to_time=diff_tree["to_time"],
            from_time=diff_tree["from_time"],
            base_branch=diff_tree["base_branch"],
            diff_branch=diff_tree["diff_branch"],
            name=diff_tree.get("name"),
            nodes=node_diffs,
        )

    @overload
    async def allocate_next_ip_address(
        self,
        resource_pool: CoreNode,
        kind: type[SchemaType],
        identifier: str | None = ...,
        prefix_length: int | None = ...,
        address_type: str | None = ...,
        data: dict[str, Any] | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        tracker: str | None = ...,
    ) -> SchemaType | None: ...

    @overload
    async def allocate_next_ip_address(
        self,
        resource_pool: CoreNode,
        kind: None = ...,
        identifier: str | None = ...,
        prefix_length: int | None = ...,
        address_type: str | None = ...,
        data: dict[str, Any] | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        tracker: str | None = ...,
    ) -> CoreNode | None: ...

    async def allocate_next_ip_address(
        self,
        resource_pool: CoreNode,
        kind: type[SchemaType] | None = None,  # noqa: ARG002
        identifier: str | None = None,
        prefix_length: int | None = None,
        address_type: str | None = None,
        data: dict[str, Any] | None = None,
        branch: str | None = None,
        timeout: int | None = None,
        tracker: str | None = None,
    ) -> CoreNode | SchemaType | None:
        """Allocate a new IP address by using the provided resource pool.

        Args:
            resource_pool (InfrahubNode): Node corresponding to the pool to allocate resources from.
            identifier (str, optional): Value to perform idempotent allocation, the same resource will be returned for a given identifier.
            prefix_length (int, optional): Length of the prefix to set on the address to allocate.
            address_type (str, optional): Kind of the address to allocate.
            data (dict, optional): A key/value map to use to set attributes values on the allocated address.
            branch (str, optional): Name of the branch to allocate from. Defaults to default_branch.
            timeout (int, optional): Flag to indicate whether to populate the store with the retrieved nodes.
            tracker (str, optional): The offset for pagination.

        Returns:
            InfrahubNode: Node corresponding to the allocated resource.

        Raises:
            ValueError: If ``resource_pool`` is not a ``CoreIPAddressPool``.

        """
        if resource_pool.get_kind() != "CoreIPAddressPool":
            raise ValueError("resource_pool is not an IP address pool")

        branch = branch or self.default_branch
        mutation_name = "InfrahubIPAddressPoolGetResource"

        query = self._build_ip_address_allocation_query(
            resource_pool_id=resource_pool.id,
            identifier=identifier,
            prefix_length=prefix_length,
            address_type=address_type,
            data=data,
        )
        response = await self.execute_graphql(
            query=query.render(),
            branch_name=branch,
            timeout=timeout,
            tracker=tracker,
        )

        if response[mutation_name]["ok"]:
            resource_details = response[mutation_name]["node"]
            return await self.get(kind=resource_details["kind"], id=resource_details["id"], branch=branch)
        return None

    @overload
    async def allocate_next_ip_prefix(
        self,
        resource_pool: CoreNode,
        kind: type[SchemaType],
        identifier: str | None = ...,
        prefix_length: int | None = ...,
        member_type: str | None = ...,
        prefix_type: str | None = ...,
        data: dict[str, Any] | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        tracker: str | None = ...,
    ) -> SchemaType | None: ...

    @overload
    async def allocate_next_ip_prefix(
        self,
        resource_pool: CoreNode,
        kind: None = ...,
        identifier: str | None = ...,
        prefix_length: int | None = ...,
        member_type: str | None = ...,
        prefix_type: str | None = ...,
        data: dict[str, Any] | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        tracker: str | None = ...,
    ) -> CoreNode | None: ...

    async def allocate_next_ip_prefix(
        self,
        resource_pool: CoreNode,
        kind: type[SchemaType] | None = None,  # noqa: ARG002
        identifier: str | None = None,
        prefix_length: int | None = None,
        member_type: str | None = None,
        prefix_type: str | None = None,
        data: dict[str, Any] | None = None,
        branch: str | None = None,
        timeout: int | None = None,
        tracker: str | None = None,
    ) -> CoreNode | SchemaType | None:
        """Allocate a new IP prefix by using the provided resource pool.

        Args:
            resource_pool: Node corresponding to the pool to allocate resources from.
            identifier: Value to perform idempotent allocation, the same resource will be returned for a given identifier.
            prefix_length: Length of the prefix to allocate.
            member_type: Member type of the prefix to allocate.
            prefix_type: Kind of the prefix to allocate.
            data: A key/value map to use to set attributes values on the allocated prefix.
            branch: Name of the branch to allocate from. Defaults to default_branch.
            timeout: Flag to indicate whether to populate the store with the retrieved nodes.
            tracker: The offset for pagination.

        Returns:
            InfrahubNode: Node corresponding to the allocated resource.

        Raises:
            ValueError: If ``resource_pool`` is not a ``CoreIPPrefixPool``.

        """
        if resource_pool.get_kind() != "CoreIPPrefixPool":
            raise ValueError("resource_pool is not an IP prefix pool")

        branch = branch or self.default_branch
        mutation_name = "InfrahubIPPrefixPoolGetResource"

        query = self._build_ip_prefix_allocation_query(
            resource_pool_id=resource_pool.id,
            identifier=identifier,
            prefix_length=prefix_length,
            member_type=member_type,
            prefix_type=prefix_type,
            data=data,
        )
        response = await self.execute_graphql(
            query=query.render(),
            branch_name=branch,
            timeout=timeout,
            tracker=tracker,
        )

        if response[mutation_name]["ok"]:
            resource_details = response[mutation_name]["node"]
            return await self.get(kind=resource_details["kind"], id=resource_details["id"], branch=branch)
        return None

    async def create_batch(self, return_exceptions: bool = False) -> InfrahubBatch:
        return InfrahubBatch(
            max_concurrent_execution=self.max_concurrent_execution, return_exceptions=return_exceptions
        )

    async def get_list_repositories(
        self,
        branches: dict[str, BranchData] | None = None,
        kind: str = "CoreGenericRepository",
    ) -> dict[str, RepositoryData]:
        branches = branches or await self.branch.all()

        batch = await self.create_batch()
        for branch_name, branch in branches.items():
            batch.add(
                task=self.all,
                node=branch,
                kind=kind,
                branch=branch_name,
                fragment=True,
                include=["id", "name", "location", "commit", "ref", "internal_status"],
            )

        responses: dict[str, Any] = {}
        async for branch, response in batch.execute():
            responses[branch.name] = response

        repositories: dict[str, RepositoryData] = {}

        for branch_name, response in responses.items():
            for repository in response:
                repo_name = repository.name.value
                if repo_name not in repositories:
                    repositories[repo_name] = RepositoryData(
                        repository=repository,
                        branches={},
                    )

                repositories[repo_name].branches[branch_name] = repository.commit.value
                repositories[repo_name].branch_info[branch_name] = RepositoryBranchInfo(
                    internal_status=repository.internal_status.value
                )

        return repositories

    async def repository_update_commit(
        self,
        branch_name: str,
        repository_id: str,
        commit: str,
        is_read_only: bool = False,
    ) -> bool:
        variables = {"repository_id": str(repository_id), "commit": str(commit)}
        await self.execute_graphql(
            query=get_commit_update_mutation(is_read_only=is_read_only),
            variables=variables,
            branch_name=branch_name,
            tracker="mutation-repository-update-commit",
        )

        return True

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        try:
            if exc_type is None and self.mode == InfrahubClientMode.TRACKING:
                await self.group_context.update_group()
        finally:
            # update_group() can raise, and leaving the client in tracking mode would
            # silently enroll every later save into the stale context.
            self.mode = InfrahubClientMode.DEFAULT

    async def convert_object_type(
        self,
        node_id: str,
        target_kind: str,
        branch: str | None = None,
        fields_mapping: dict[str, ConversionFieldInput] | None = None,
    ) -> InfrahubNode:
        """Convert a given node to another kind on a given branch.

        `fields_mapping` keys are target fields names and its values indicate how to fill in these fields.
        Any mandatory field not having an equivalent field in the source kind should be specified in this
        mapping. See https://docs.infrahub.app/guides/object-conversion for more information.
        """
        mapping_dict = (
            {}
            if fields_mapping is None
            else {field_name: model.model_dump(mode="json") for field_name, model in fields_mapping.items()}
        )

        branch_name = branch or self.default_branch
        response = await self.execute_graphql(
            query=CONVERT_OBJECT_MUTATION,
            variables={
                "node_id": node_id,
                "fields_mapping": mapping_dict,
                "target_kind": target_kind,
            },
            branch_name=branch_name,
        )
        return await InfrahubNode.from_graphql(client=self, branch=branch_name, data=response["ConvertObjectType"])


class InfrahubClientSync(BaseClient):
    schema: InfrahubSchemaSync
    branch: InfrahubBranchManagerSync
    object_store: ObjectStoreSync
    store: NodeStoreSync
    task: InfrahubTaskManagerSync
    group_context: InfrahubGroupContextSync

    def _initialize(self) -> None:
        self.schema = InfrahubSchemaSync(self)
        self.branch = InfrahubBranchManagerSync(self)
        self.object_store = ObjectStoreSync(self)
        self.store = NodeStoreSync(default_branch=self.default_branch)
        self.task = InfrahubTaskManagerSync(self)
        self._request_method: SyncRequester = self.config.sync_requester or self._default_request_method
        self.group_context = InfrahubGroupContextSync(self)

    def get_version(self) -> str:
        """Return the Infrahub version."""
        response = self.execute_graphql(query="query { InfrahubInfo { version }}")
        return response.get("InfrahubInfo", {}).get("version", "")

    def get_server_information(self) -> ServerInfo:
        """Return the Infrahub server information (version and deployment ID)."""
        response = self.execute_graphql(
            query="query { InfrahubInfo { version deployment_id }}",
            tracker="query-server-info",
        )
        info = response.get("InfrahubInfo", {})
        return ServerInfo(version=info.get("version", ""), deployment_id=info.get("deployment_id", ""))

    def _accepts_relationship_input_object(self) -> bool:
        """Tell if the server takes each relationship input as an object with its peers, owners and sources."""
        if self._relationship_input_object is None:
            response = self.execute_graphql(query=QUERY_RELATIONSHIP_INPUT, tracker="query-relationship-input")
            self._relationship_input_object = relationship_input_is_object(response)
        return self._relationship_input_object

    def get_user(self) -> dict:
        """Return user information."""
        return self.execute_graphql(query=QUERY_USER, operation_name="GET_PROFILE_DETAILS")

    def get_user_permissions(self) -> dict:
        """Return user permissions."""
        user_info = self.get_user()
        return get_user_permissions(user_info["AccountProfile"]["member_of_groups"]["edges"])

    @overload
    def create(
        self,
        kind: str,
        data: dict | None = ...,
        branch: str | None = ...,
        **kwargs: Any,
    ) -> InfrahubNodeSync: ...

    @overload
    def create(
        self,
        kind: type[SchemaTypeSync],
        data: dict | None = ...,
        branch: str | None = ...,
        **kwargs: Any,
    ) -> SchemaTypeSync: ...

    def create(
        self,
        kind: str | type[SchemaTypeSync],
        data: dict | None = None,
        branch: str | None = None,
        timeout: int | None = None,
        **kwargs: Any,
    ) -> InfrahubNodeSync | SchemaTypeSync:
        branch = branch or self.default_branch
        schema = self.schema.get(kind=kind, branch=branch, timeout=timeout)

        if not data and not kwargs:
            raise ValueError("Either data or a list of keywords but be provided")

        return InfrahubNodeSync(client=self, schema=schema, branch=branch, data=data or kwargs)

    def delete(self, kind: str | type[SchemaTypeSync], id: str, branch: str | None = None) -> None:
        branch = branch or self.default_branch
        schema = self.schema.get(kind=kind, branch=branch)

        node = InfrahubNodeSync(client=self, schema=schema, branch=branch, data={"id": id})
        node.delete()

    def clone(self, branch: str | None = None) -> InfrahubClientSync:
        """Return a new client with a copy of this client's configuration and request context.

        Args:
            branch: Branch that the new client targets by default. When set, it takes
                priority over `default_branch_from_git`, and the new client does not
                read its branch from the local Git repository. When not set, the new
                client finds its default branch the same way this client did.
        """
        clone = InfrahubClientSync(config=self.config.clone(branch=branch))
        clone._request_context = self._request_context.model_copy(deep=True) if self._request_context else None
        clone._relationship_input_object = self._relationship_input_object
        return clone

    def execute_graphql(
        self,
        query: str,
        variables: dict | None = None,
        branch_name: str | None = None,
        at: str | Timestamp | None = None,
        timeout: int | None = None,
        tracker: str | None = None,
        operation_name: str | None = None,
        priority: Priority | None = None,
    ) -> dict:
        """Execute a GraphQL query (or mutation).

        If retry_on_failure is True, transient failures (connection errors, timeouts, transient HTTP statuses and
        GraphQL errors the server flags as transient) are retried until max_retry_duration is exhausted, or
        indefinitely when max_retry_duration is 0.

        Args:
            query (str): GraphQL Query to execute, can be a query or a mutation
            variables (dict, optional): Variables to pass along with the GraphQL query. Defaults to None.
            branch_name (str, optional): Name of the branch on which the query will be executed. Defaults to None.
            at (str, optional): Time when the query should be executed. Defaults to None.
            timeout (int, optional): Timeout in second for the query. Defaults to None.
            operation_name (str, optional): GraphQL operation name, sent as `operationName` in the request payload
                so tracing/observability tools can identify the operation. Defaults to None.
            priority (Priority, optional): Per-request priority emitted as the X-Priority header. Overrides the
                client-wide default for this request only. When None, the client default (if any) is used.

        Returns:
            dict: The GraphQL data payload (`response["data"]`).

        Raises:
            GraphQLError: When the GraphQL response contains errors that are not transient, or transient ones
                once the retry budget is exhausted.
            ServerNotReachableError: If the server is not reachable, after exhausting retries when enabled.
            ServerNotResponsiveError: If the server does not answer before the timeout, after exhausting retries.
            AuthenticationError: If the server returns a 401 or 403 response.
            URLNotFoundError: If the server returns a 404 response.

        """  # noqa: DOC501  # raises via a factory, whose name ruff reads as the exception's
        branch_name = branch_name or self.default_branch
        url = self._graphql_url(branch_name=branch_name, at=at)

        payload: dict[str, str | dict] = {"query": query}
        if variables:
            payload["variables"] = variables
        if operation_name:
            payload["operationName"] = operation_name

        headers = self._request_headers(tracker=tracker, priority=priority)

        self._echo(url=url, query=query, variables=variables)

        retry_state = self._retry_handler.new_state()
        while True:
            resp = self._post(url=url, payload=payload, headers=headers, timeout=timeout, retry_state=retry_state)
            try:
                resp.raise_for_status()
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code in {401, 403}:
                    raise authentication_error_from_response(response=exc.response) from exc
                if exc.response.status_code == 404:
                    raise URLNotFoundError(url=url) from exc
                # Any other status falls through: the body is expected to carry a GraphQL error envelope.

            response = decode_json(response=resp)

            if "errors" in response:
                errors = response["errors"]
                if self._retry_handler.is_transient_graphql_errors(errors) and self._retry_handler.should_retry(
                    retry_state
                ):
                    self._retry_handler.sleep_before_retry(
                        state=retry_state, url=url, reason=self._retry_handler.describe_graphql_errors(errors)
                    )
                    continue
                raise graphql_error_from_response(errors=errors, query=query, variables=variables)

            return response["data"]

        # TODO add a special method to execute mutation that will check if the method returned OK

    def _execute_graphql_with_file(
        self,
        query: str,
        variables: dict | None = None,
        file_content: BinaryIO | None = None,
        file_name: str | None = None,
        branch_name: str | None = None,
        timeout: int | None = None,
        tracker: str | None = None,
        operation_name: str | None = None,
        priority: Priority | None = None,
    ) -> dict:
        """Execute a GraphQL mutation with a file upload using multipart/form-data.

        This method follows the GraphQL Multipart Request Spec for file uploads.
        The file is attached to the 'file' variable in the mutation. Transient failures, including GraphQL
        errors the server flags as transient, are retried like in ``execute_graphql`` when retry_on_failure is
        enabled; the file is rewound before every attempt, and a non-seekable stream is copied once up front so
        every attempt carries the full body.

        Args:
            query: GraphQL mutation query that includes a $file variable of type Upload!
            variables: Variables to pass along with the GraphQL query.
            file_content: The file content as a file-like object (BinaryIO).
            file_name: The name of the file being uploaded.
            branch_name: Name of the branch on which the mutation will be executed.
            timeout: Timeout in seconds for the query.
            tracker: Optional tracker for request tracing.
            priority: Per-request priority emitted as the X-Priority header, overriding the client
                default for this request only. When None, the client default (if any) is used.

        Returns:
            dict: The GraphQL data payload (response["data"]).

        Raises:
            GraphQLError: When the GraphQL response contains errors.
            AuthenticationError: If the server returns a 401 or 403 response.
            httpx.HTTPStatusError: For any other non-2xx response.

        """  # noqa: DOC501  # raises via a factory, whose name ruff reads as the exception's
        branch_name = branch_name or self.default_branch
        url = self._graphql_url(branch_name=branch_name)

        # Prepare variables with file placeholder
        variables = variables or {}
        variables["file"] = None

        # content-type is popped from the base headers by _post_multipart (httpx sets the
        # multipart boundary itself); only the request-specific delta is built here.
        headers = self._request_headers(tracker=tracker, priority=priority)

        self._echo(url=url, query=query, variables=variables)

        retry_state = self._retry_handler.new_state()
        with _seekable_upload(file_content) as upload:
            while True:
                resp = self._post_multipart(
                    url=url,
                    query=query,
                    variables=variables,
                    file_content=upload,
                    file_name=file_name or "upload",
                    headers=headers,
                    timeout=timeout,
                    operation_name=operation_name,
                    retry_state=retry_state,
                )

                try:
                    resp.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code in {401, 403}:
                        raise authentication_error_from_response(response=exc.response) from exc
                    raise
                response = decode_json(response=resp)

                if "errors" in response:
                    errors = response["errors"]
                    if self._retry_handler.is_transient_graphql_errors(errors) and self._retry_handler.should_retry(
                        retry_state
                    ):
                        self._retry_handler.sleep_before_retry(
                            state=retry_state, url=url, reason=self._retry_handler.describe_graphql_errors(errors)
                        )
                        continue
                    raise graphql_error_from_response(errors=errors, query=query, variables=variables)

                return response["data"]

    @handle_relogin_sync
    def _post_multipart(
        self,
        url: str,
        query: str,
        variables: dict,
        file_content: BinaryIO | None,
        file_name: str,
        headers: dict | None = None,
        timeout: int | None = None,
        operation_name: str | None = None,
        retry_state: RetryState | None = None,
    ) -> httpx.Response:
        """Execute a HTTP POST with multipart/form-data for GraphQL file uploads.

        The file_content is streamed directly from the file-like object, avoiding loading the entire file into memory for large files.
        """
        self.login()

        headers = self._merge_request_headers(headers)
        # Remove content-type - httpx sets it (with the multipart boundary) itself
        headers.pop("content-type", None)

        # Build the multipart form data according to GraphQL Multipart Request Spec
        files = MultipartBuilder.build_payload(
            query=query,
            variables=variables,
            file_content=file_content,
            file_name=file_name,
            operation_name=operation_name,
        )

        return self._request_multipart(
            url=url, headers=headers, timeout=timeout or self.default_timeout, files=files, retry_state=retry_state
        )

    def _build_proxy_config(self) -> ProxyConfigSync:
        """Build proxy configuration for httpx Client."""
        proxy_config: ProxyConfigSync = {"proxy": None, "mounts": None}
        if self.config.proxy:
            proxy_config["proxy"] = self.config.proxy
        elif self.config.proxy_mounts.is_set:
            proxy_config["mounts"] = {
                key: httpx.HTTPTransport(proxy=value)
                for key, value in self.config.proxy_mounts.model_dump(by_alias=True).items()
            }
        return proxy_config

    def _request_multipart(
        self,
        url: str,
        headers: dict[str, Any],
        timeout: int,
        files: dict[str, Any],
        retry_state: RetryState | None = None,
    ) -> httpx.Response:
        """Execute a multipart HTTP POST request.

        Raises:
            ServerNotReachableError: If we are not able to connect to the server.
            ServerNotResponsiveError: If the server didn't respond before the timeout expired.

        """

        def send() -> httpx.Response:
            _rewind_multipart_files(files)
            with httpx.Client(**self._build_proxy_config(), verify=self.config.tls_context) as client:
                try:
                    return client.post(url=url, headers=headers, timeout=self._build_timeout(timeout), files=files)
                except CONNECTION_LOST_EXCEPTIONS as exc:
                    raise ServerNotReachableError(address=self.address) from exc
                except httpx.TimeoutException as exc:
                    raise ServerNotResponsiveError(url=url, timeout=timeout) from exc

        def send_with_rate_limit() -> httpx.Response:
            return self._rate_limit_handler.send(send=send, url=url)

        response = self._retry_handler.send(send=send_with_rate_limit, url=url, state=retry_state)
        self._record(response)
        return response

    def count(
        self,
        kind: str | type[SchemaType],
        at: Timestamp | None = None,
        branch: str | None = None,
        timeout: int | None = None,
        partial_match: bool = False,
        query_name: str | None = None,
        priority: Priority | None = None,
        **kwargs: Any,
    ) -> int:
        """Return the number of nodes of a given kind."""
        filters: dict[str, Any] = dict(kwargs)

        if partial_match:
            filters["partial_match"] = True

        schema = self.schema.get(kind=kind, branch=branch)
        branch = branch or self.default_branch
        if query_name is None:
            query_name = f"Count_{schema.kind}"
        if at:
            at = Timestamp(at)

        data: dict[str, Any] = {
            "count": None,
            "@filters": filters,
        }

        response = self.execute_graphql(
            query=Query(query={schema.kind: data}, name=query_name).render(),
            branch_name=branch,
            at=at,
            timeout=timeout,
            operation_name=query_name,
            priority=priority,
        )
        return int(response.get(schema.kind, {}).get("count", 0))

    def traverse_paths(
        self,
        source: str | InfrahubNodeSync,
        destination: str | InfrahubNodeSync,
        *,
        max_depth: int | None = None,
        max_paths: int | None = None,
        kind_filter: list[str | type[SchemaTypeSync]] | None = None,
        relationship_filter: list[str] | None = None,
        excluded_namespaces: list[str] | None = None,
        excluded_kinds: list[str | type[SchemaTypeSync]] | None = None,
        included_kinds: list[str | type[SchemaTypeSync]] | None = None,
        shortest_paths_only: bool | None = None,
        branch: str | None = None,
        at: Timestamp | str | None = None,
        timeout: int | None = None,
    ) -> PathTraversalResult:
        """Find the shortest path(s) between two nodes in the graph.

        Kind filters (``kind_filter``, ``excluded_kinds``, ``included_kinds``) accept
        kind-name strings and/or generated protocol classes. ``relationship_filter``
        matches schema relationship identifiers (for example ``dcimconnector__dcimendpoint``),
        not the per-side names shown in the result.

        Requires Infrahub 1.10 or later.

        Args:
            source: Node to start from, as a UUID string or an ``InfrahubNode`` instance.
            destination: Node to reach, as a UUID string or an ``InfrahubNode`` instance.
            max_depth: Maximum number of relationship hops to explore.
            max_paths: Maximum number of paths to return.
            kind_filter: Only traverse through nodes of these kinds.
            relationship_filter: Only traverse through these schema relationship identifiers.
            excluded_namespaces: Schema namespaces to exclude from traversal.
            excluded_kinds: Node kinds to exclude from traversal.
            included_kinds: Node kinds to re-include when otherwise excluded by default.
            shortest_paths_only: When True (the server default), only return the shortest
                path(s); when False, return all loopless paths (exhaustive mode).
            branch: Name of the branch to query from. Defaults to default_branch.
            at: Time of the query. Defaults to now.
            timeout: Overrides the default GraphQL timeout, in seconds.

        Raises:
            VersionNotSupportedError: If the server does not support graph traversal (pre-1.10).
            GraphQLError: When the GraphQL response contains errors (e.g. unknown node).

        """
        data = build_path_traversal_input(
            _resolve_traversal_node_id(source, role="source"),
            _resolve_traversal_node_id(destination, role="destination"),
            max_depth=max_depth,
            max_paths=max_paths,
            kind_filter=_normalize_kinds(kind_filter),
            relationship_filter=relationship_filter,
            excluded_namespaces=excluded_namespaces,
            excluded_kinds=_normalize_kinds(excluded_kinds),
            included_kinds=_normalize_kinds(included_kinds),
            shortest_paths_only=shortest_paths_only,
        )
        try:
            response = self.execute_graphql(
                query=PATH_TRAVERSAL_QUERY,
                variables={"data": data},
                branch_name=branch or self.default_branch,
                at=Timestamp(at) if at else None,
                timeout=timeout,
                tracker="query-path-traversal",
                operation_name="InfrahubPathTraversal",
            )
        except GraphQLError as exc:
            if is_unknown_field_error(exc.errors, "InfrahubPathTraversal"):
                raise VersionNotSupportedError("Graph path traversal", "1.10") from exc
            raise
        result = PathTraversalResult.model_validate(response["InfrahubPathTraversal"])
        return result._bind(self, branch or self.default_branch)

    def path_exists(
        self,
        source: str | InfrahubNodeSync,
        destination: str | InfrahubNodeSync,
        *,
        max_depth: int | None = None,
        kind_filter: list[str | type[SchemaTypeSync]] | None = None,
        relationship_filter: list[str] | None = None,
        excluded_namespaces: list[str] | None = None,
        excluded_kinds: list[str | type[SchemaTypeSync]] | None = None,
        included_kinds: list[str | type[SchemaTypeSync]] | None = None,
        branch: str | None = None,
        at: Timestamp | str | None = None,
        timeout: int | None = None,
    ) -> bool:
        """Return whether at least one path connects ``source`` to ``destination``.

        Convenience wrapper around :meth:`traverse_paths` for checks: it requests a single
        path (the cheapest way to answer "is there a path?") and returns ``True`` if one was
        found. Accepts the same source/destination and filter arguments as ``traverse_paths``.

        Requires Infrahub 1.10 or later.

        Args:
            source: Node to start from, as a UUID string or an ``InfrahubNode`` instance.
            destination: Node to reach, as a UUID string or an ``InfrahubNode`` instance.
            max_depth: Maximum number of relationship hops to explore.
            kind_filter: Only traverse through nodes of these kinds.
            relationship_filter: Only traverse through these schema relationship identifiers.
            excluded_namespaces: Schema namespaces to exclude from traversal.
            excluded_kinds: Node kinds to exclude from traversal.
            included_kinds: Node kinds to re-include when otherwise excluded by default.
            branch: Name of the branch to query from. Defaults to default_branch.
            at: Time of the query. Defaults to now.
            timeout: Overrides the default GraphQL timeout, in seconds.

        Raises:
            VersionNotSupportedError: If the server does not support graph traversal (pre-1.10).
            GraphQLError: When the GraphQL response contains errors (e.g. unknown node).

        """
        result = self.traverse_paths(
            source,
            destination,
            max_depth=max_depth,
            max_paths=1,
            kind_filter=kind_filter,
            relationship_filter=relationship_filter,
            excluded_namespaces=excluded_namespaces,
            excluded_kinds=excluded_kinds,
            included_kinds=included_kinds,
            branch=branch,
            at=at,
            timeout=timeout,
        )
        return bool(result.paths)

    def reachable_nodes(
        self,
        source: str | InfrahubNodeSync,
        target_kinds: list[str | type[SchemaTypeSync]],
        *,
        max_depth: int | None = None,
        max_results: int | None = None,
        max_paths: int | None = None,
        shortest_paths_only: bool | None = None,
        branch: str | None = None,
        at: Timestamp | str | None = None,
        timeout: int | None = None,
    ) -> ReachableNodesResult:
        """Find all nodes of the given kinds reachable from a source node.

        ``target_kinds`` accepts kind-name strings and/or generated protocol classes.

        Requires Infrahub 1.10 or later.

        Args:
            source: Node to start from, as a UUID string or an ``InfrahubNode`` instance.
            target_kinds: Kinds of nodes to look for, as kind-name strings or protocol classes.
            max_depth: Maximum number of relationship hops to explore.
            max_results: Maximum number of reachable nodes to return.
            max_paths: Maximum number of paths to compute per reachable node.
            shortest_paths_only: When True, only return the shortest path(s) to each node.
            branch: Name of the branch to query from. Defaults to default_branch.
            at: Time of the query. Defaults to now.
            timeout: Overrides the default GraphQL timeout, in seconds.

        Raises:
            VersionNotSupportedError: If the server does not support graph traversal (pre-1.10).
            GraphQLError: When the GraphQL response contains errors (e.g. unknown node).

        """
        data = build_reachable_nodes_input(
            _resolve_traversal_node_id(source, role="source"),
            _normalize_kinds(target_kinds) or [],
            max_depth=max_depth,
            max_results=max_results,
            max_paths=max_paths,
            shortest_paths_only=shortest_paths_only,
        )
        try:
            response = self.execute_graphql(
                query=REACHABLE_NODES_QUERY,
                variables={"data": data},
                branch_name=branch or self.default_branch,
                at=Timestamp(at) if at else None,
                timeout=timeout,
                tracker="query-reachable-nodes",
                operation_name="InfrahubReachableNodes",
            )
        except GraphQLError as exc:
            if is_unknown_field_error(exc.errors, "InfrahubReachableNodes"):
                raise VersionNotSupportedError("Graph reachable-nodes traversal", "1.10") from exc
            raise
        result = ReachableNodesResult.model_validate(response["InfrahubReachableNodes"])
        return result._bind(self, branch or self.default_branch)

    @overload
    def all(
        self,
        kind: type[SchemaTypeSync],
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        populate_store: bool = ...,
        offset: int | None = ...,
        limit: int | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        property: bool = ...,
        parallel: bool = ...,
        order: Order | None = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
    ) -> list[SchemaTypeSync]: ...

    @overload
    def all(
        self,
        kind: str,
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        populate_store: bool = ...,
        offset: int | None = ...,
        limit: int | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        property: bool = ...,
        parallel: bool = ...,
        order: Order | None = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
    ) -> list[InfrahubNodeSync]: ...

    def all(
        self,
        kind: str | type[SchemaTypeSync],
        at: Timestamp | None = None,
        branch: str | None = None,
        timeout: int | None = None,
        populate_store: bool = True,
        offset: int | None = None,
        limit: int | None = None,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        fragment: bool = False,
        prefetch_relationships: bool = False,
        property: bool = False,
        parallel: bool = False,
        order: Order | None = None,
        include_metadata: bool = False,
        include_owners: bool = False,
        query_name: str | None = None,
        priority: Priority | None = None,
        only: list[str] | None = None,
    ) -> list[InfrahubNodeSync] | list[SchemaTypeSync]:
        """Retrieve all nodes of a given kind.

        Args:
            kind (str): kind of the nodes to query
            at (Timestamp, optional): Time of the query. Defaults to Now.
            branch (str, optional): Name of the branch to query from. Defaults to default_branch.
            timeout (int, optional): Overrides default timeout used when querying the GraphQL API. Specified in seconds.
            populate_store (bool, optional): Flag to indicate whether to populate the store with the retrieved nodes.
            offset (int, optional): The offset for pagination.
            limit (int, optional): The limit for pagination.
            include (list[str], optional): List of attributes or relationships to include in the query.
            exclude (list[str], optional): List of attributes or relationships to exclude from the query.
            only (list[str], optional): Fetch only these attributes and relationships, plus `id`, `display_label`
                and `__typename`; name `hfid` to fetch the HFID the server stores. Reading a field that was not
                fetched raises FieldNotLoadedError. Cannot be combined with `include` or `exclude`.
            fragment (bool, optional): Flag to use GraphQL fragments for generic schemas.
            prefetch_relationships (bool, optional): Flag to indicate whether to pre-fetch related node data.
            parallel (bool, optional): Whether to use parallel processing for the query.
            order (Order, optional): Ordering related options. Setting `disable=True` enhances performances.
            include_owners (bool, optional): If True, includes the owners and the sources of the node,
                of its attributes and of its relationships in the query.
            include_metadata (bool, optional): If True, includes node_metadata and relationship_metadata in the query.
            query_name (str, optional): If provided is used as the GraphQL operation name else All_<kind> is used.
            priority (Priority, optional): Per-request priority emitted as the X-Priority header, overriding the
                client default for these requests only. When None, the client default (if any) is used.

        Returns:
            list[InfrahubNodeSync]: List of Nodes

        Raises:
            FieldSelectionConflictError: `only` is combined with `include` or `exclude`; raised before any request.
            FieldNotFoundError: A name in `only` is not a field of the kind; raised before the data query.
            TypeError: `only` is a string instead of a list of field names; raised before the data query.

        """
        if query_name is None:
            query_name = f"All_{get_kind_as_string(kind=kind)}"
        return self.filters(
            kind=kind,
            at=at,
            branch=branch,
            timeout=timeout,
            populate_store=populate_store,
            offset=offset,
            limit=limit,
            include=include,
            exclude=exclude,
            fragment=fragment,
            prefetch_relationships=prefetch_relationships,
            property=property,
            parallel=parallel,
            order=order,
            include_metadata=include_metadata,
            include_owners=include_owners,
            query_name=query_name,
            priority=priority,
            only=only,
        )

    def _build_filters_query(
        self,
        schema: MainSchemaTypesAPI,
        branch: str,
        query_name: str,
        filters: dict[str, Any],
        include: list[str] | None,
        exclude: list[str] | None,
        fragment: bool,
        prefetch_relationships: bool,
        partial_match: bool,
        property: bool,
        order: Order | None,
        include_metadata: bool,
        include_owners: bool,
        only: list[str] | None,
    ) -> tuple[Query, OnlyQueryFields | None]:
        """Build the query for every page of a filters call, and, with `only`, where it requests each field.

        Raises:
            FieldNotFoundError: A name in `only` is not a field of the kind or of any kind implementing it.

        """
        node = InfrahubNodeSync(client=self, schema=schema, branch=branch)
        query_args: _QueryBuilderArgs = {
            # Pagination is passed as GraphQL variables so the rendered query text stays
            # identical across pages and can hit the server-side query cache.
            "offset": "$offset",
            "limit": "$limit",
            "filters": filters,
            "prefetch_relationships": prefetch_relationships,
            "partial_match": partial_match,
            "property": property,
            "order": order,
            "include_metadata": include_metadata,
            "include_owners": include_owners,
        }
        if only is None:
            only_fields = None
            query_data = node.generate_query_data(include=include, exclude=exclude, fragment=fragment, **query_args)
        else:
            implementing_schemas = (
                [self.schema.get(kind=implementing_kind, branch=branch) for implementing_kind in schema.used_by]
                if isinstance(schema, GenericSchemaAPI)
                else []
            )
            only_fields = only_query_fields(only=only, schema=schema, implementing_schemas=implementing_schemas)
            query_data = node._generate_only_query_data(fields=only_fields, **query_args)
        return Query(query=query_data, name=query_name, variables={"offset": int, "limit": int}), only_fields

    def _process_nodes_and_relationships(
        self,
        response: dict[str, Any],
        schema_kind: str,
        branch: str,
        prefetch_relationships: bool,
        include: list[str] | None,
        timeout: int | None = None,
        only_fields: OnlyQueryFields | None = None,
    ) -> ProcessRelationsNodeSync:
        """Processes InfrahubNodeSync and their Relationships from the GraphQL query response.

        Args:
            response (dict[str, Any]): The response from the GraphQL query.
            schema_kind (str): The kind of schema being queried.
            branch (str): The branch name.
            prefetch_relationships (bool): Flag to indicate whether to pre-fetch relationship data.
            timeout (int, optional): Overrides default timeout used when querying the GraphQL API. Specified in seconds.
            only_fields (OnlyQueryFields, optional): Where the query with `only` requested each field. When given,
                every node and every peer built with it records the `only` list, and peers are built only for the
                relationships named in `only` when `prefetch_relationships` is set.

        Returns:
            ProcessRelationsNodeSync: A TypedDict containing two lists:
                - 'nodes': A list of InfrahubNodeSync objects representing the nodes processed.
                - 'related_nodes': A list of InfrahubNodeSync objects representing the related nodes

        """
        nodes: list[InfrahubNodeSync] = []
        related_nodes: list[InfrahubNodeSync] = []
        only_plans: dict[str, OnlyPeerRelationships] = {}

        for item in response.get(schema_kind, {}).get("edges", []):
            node = InfrahubNodeSync.from_graphql(client=self, branch=branch, data=item, timeout=timeout)
            nodes.append(node)

            if only_fields is not None:
                kind = node.get_kind()
                if kind not in only_plans:
                    only_plans[kind] = only_peer_relationships(
                        fields=only_fields, kind=kind, prefetch_relationships=prefetch_relationships
                    )
                peers: dict[str, list[InfrahubNodeSync]] = {}
                for rel_name in only_plans[kind].peer_markers:
                    peers[rel_name] = []
                    node._process_relationships(
                        node_data=item, branch=branch, related_nodes=peers[rel_name], timeout=timeout, names=[rel_name]
                    )
                node._mark_from_only(plan=only_plans[kind], peers=peers)
                related_nodes.extend(peer for rel_peers in peers.values() for peer in rel_peers)
            elif prefetch_relationships or (include and any(rel in include for rel in node._relationships)):
                node._process_relationships(
                    node_data=item,
                    branch=branch,
                    related_nodes=related_nodes,
                    timeout=timeout,
                )

        return ProcessRelationsNodeSync(nodes=nodes, related_nodes=related_nodes)

    @overload
    def filters(
        self,
        kind: type[SchemaTypeSync],
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        populate_store: bool = ...,
        offset: int | None = ...,
        limit: int | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        partial_match: bool = ...,
        property: bool = ...,
        parallel: bool = ...,
        order: Order | None = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
        **kwargs: Any,
    ) -> list[SchemaTypeSync]: ...

    @overload
    def filters(
        self,
        kind: str,
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        populate_store: bool = ...,
        offset: int | None = ...,
        limit: int | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        partial_match: bool = ...,
        property: bool = ...,
        parallel: bool = ...,
        order: Order | None = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
        **kwargs: Any,
    ) -> list[InfrahubNodeSync]: ...

    def filters(  # noqa: C901
        self,
        kind: str | type[SchemaTypeSync],
        at: Timestamp | None = None,
        branch: str | None = None,
        timeout: int | None = None,
        populate_store: bool = True,
        offset: int | None = None,
        limit: int | None = None,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        fragment: bool = False,
        prefetch_relationships: bool = False,
        partial_match: bool = False,
        property: bool = False,
        parallel: bool = False,
        order: Order | None = None,
        include_metadata: bool = False,
        include_owners: bool = False,
        query_name: str | None = None,
        priority: Priority | None = None,
        only: list[str] | None = None,
        **kwargs: Any,
    ) -> list[InfrahubNodeSync] | list[SchemaTypeSync]:
        """Retrieve nodes of a given kind based on provided filters.

        Args:
            kind (str): kind of the nodes to query
            at (Timestamp, optional): Time of the query. Defaults to Now.
            branch (str, optional): Name of the branch to query from. Defaults to default_branch.
            timeout (int, optional): Overrides default timeout used when querying the GraphQL API. Specified in seconds.
            populate_store (bool, optional): Flag to indicate whether to populate the store with the retrieved nodes.
            offset (int, optional): The offset for pagination.
            limit (int, optional): The limit for pagination.
            include (list[str], optional): List of attributes or relationships to include in the query.
            exclude (list[str], optional): List of attributes or relationships to exclude from the query.
            only (list[str], optional): Fetch only these attributes and relationships, plus `id`, `display_label`
                and `__typename`; name `hfid` to fetch the HFID the server stores. Reading a field that was not
                fetched raises FieldNotLoadedError. Cannot be combined with `include` or `exclude`.
            fragment (bool, optional): Flag to use GraphQL fragments for generic schemas.
            prefetch_relationships (bool, optional): Flag to indicate whether to pre-fetch related node data.
            partial_match (bool, optional): Allow partial match of filter criteria for the query.
            parallel (bool, optional): Whether to use parallel processing for the query.
            order (Order, optional): Ordering related options. Setting `disable=True` enhances performances.
            include_owners (bool, optional): If True, includes the owners and the sources of the node,
                of its attributes and of its relationships in the query.
            include_metadata (bool, optional): If True, includes node_metadata and relationship_metadata in the query.
            query_name (str, optional): If provided is used as the GraphQL operation name else Filters_<kind> is used.
            priority (Priority, optional): Per-request priority emitted as the X-Priority header, overriding the
                client default for these requests only. When None, the client default (if any) is used.
            **kwargs (Any): Additional filter criteria for the query.

        Returns:
            list[InfrahubNodeSync]: List of Nodes that match the given filters.

        Raises:
            FieldSelectionConflictError: `only` is combined with `include` or `exclude`; raised before any request.
            FieldNotFoundError: A name in `only` is not a field of the kind; raised before the data query.
            TypeError: `only` is a string instead of a list of field names; raised before the data query.

        """
        check_only_conflict(only=only, include=include, exclude=exclude)
        branch = branch or self.default_branch
        schema = self.schema.get(kind=kind, branch=branch)
        if query_name is None:
            query_name = f"Filters_{schema.kind}"
        if at:
            at = Timestamp(at)

        filters = kwargs
        pagination_size = self.pagination_size

        query, only_fields = self._build_filters_query(
            schema=schema,
            branch=branch,
            query_name=query_name,
            filters=filters,
            include=include,
            exclude=exclude,
            fragment=fragment,
            prefetch_relationships=prefetch_relationships,
            partial_match=partial_match,
            property=property,
            order=order,
            include_metadata=include_metadata,
            include_owners=include_owners,
            only=only,
        )
        query_str = query.render()

        def process_page(page_offset: int, page_number: int) -> tuple[dict, ProcessRelationsNodeSync]:
            """Process a single page of results."""
            response = self.execute_graphql(
                query=query_str,
                variables={
                    "offset": page_offset if offset is None else offset,
                    "limit": limit or pagination_size,
                },
                branch_name=branch,
                at=at,
                timeout=timeout,
                tracker=f"query-{str(schema.kind).lower()}-page{page_number}",
                operation_name=query.name,
                priority=priority,
            )

            process_result: ProcessRelationsNodeSync = self._process_nodes_and_relationships(
                response=response,
                schema_kind=schema.kind,
                branch=branch,
                prefetch_relationships=prefetch_relationships,
                timeout=timeout,
                include=include,
                only_fields=only_fields,
            )
            return response, process_result

        def process_batch() -> tuple[list[InfrahubNodeSync], list[InfrahubNodeSync]]:
            """Process queries in parallel mode."""
            nodes = []
            related_nodes = []
            batch_process = self.create_batch()

            count = self.count(
                kind=schema.kind, branch=branch, partial_match=partial_match, priority=priority, **filters
            )
            total_pages = (count + pagination_size - 1) // pagination_size

            for page_number in range(1, total_pages + 1):
                page_offset = (page_number - 1) * pagination_size
                batch_process.add(task=process_page, page_offset=page_offset, page_number=page_number)

            for _, response in batch_process.execute():
                nodes.extend(response[1]["nodes"])
                related_nodes.extend(response[1]["related_nodes"])

            return nodes, related_nodes

        def process_non_batch() -> tuple[list[InfrahubNodeSync], list[InfrahubNodeSync]]:
            """Process queries without parallel mode."""
            nodes = []
            related_nodes = []
            has_remaining_items = True
            page_number = 1

            while has_remaining_items:
                page_offset = (page_number - 1) * pagination_size
                response, process_result = process_page(page_offset=page_offset, page_number=page_number)

                nodes.extend(process_result["nodes"])
                related_nodes.extend(process_result["related_nodes"])

                remaining_items = response[schema.kind].get("count", 0) - (page_offset + pagination_size)
                if remaining_items < 0 or offset is not None or limit is not None:
                    has_remaining_items = False
                page_number += 1

            return nodes, related_nodes

        # Select parallel or non-parallel processing
        nodes, related_nodes = process_batch() if parallel else process_non_batch()

        if populate_store:
            for node in nodes:
                if node.id:
                    self.store.set(node=node)
            related_nodes = list(set(related_nodes))
            for node in related_nodes:
                if node.id:
                    self.store.set(node=node)
        return nodes

    @overload
    def get(
        self,
        kind: type[SchemaTypeSync],
        raise_when_missing: Literal[False],
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        id: str | None = ...,
        hfid: list[str] | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        populate_store: bool = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        property: bool = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
        **kwargs: Any,
    ) -> SchemaTypeSync | None: ...

    @overload
    def get(
        self,
        kind: type[SchemaTypeSync],
        raise_when_missing: Literal[True],
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        id: str | None = ...,
        hfid: list[str] | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        populate_store: bool = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        property: bool = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
        **kwargs: Any,
    ) -> SchemaTypeSync: ...

    @overload
    def get(
        self,
        kind: type[SchemaTypeSync],
        raise_when_missing: bool = ...,
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        id: str | None = ...,
        hfid: list[str] | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        populate_store: bool = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        property: bool = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
        **kwargs: Any,
    ) -> SchemaTypeSync: ...

    @overload
    def get(
        self,
        kind: str,
        raise_when_missing: Literal[False],
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        id: str | None = ...,
        hfid: list[str] | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        populate_store: bool = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        property: bool = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
        **kwargs: Any,
    ) -> InfrahubNodeSync | None: ...

    @overload
    def get(
        self,
        kind: str,
        raise_when_missing: Literal[True],
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        id: str | None = ...,
        hfid: list[str] | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        populate_store: bool = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        property: bool = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
        **kwargs: Any,
    ) -> InfrahubNodeSync: ...

    @overload
    def get(
        self,
        kind: str,
        raise_when_missing: bool = ...,
        at: Timestamp | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        id: str | None = ...,
        hfid: list[str] | None = ...,
        include: list[str] | None = ...,
        exclude: list[str] | None = ...,
        populate_store: bool = ...,
        fragment: bool = ...,
        prefetch_relationships: bool = ...,
        property: bool = ...,
        include_metadata: bool = ...,
        include_owners: bool = ...,
        query_name: str | None = ...,
        priority: Priority | None = ...,
        only: list[str] | None = ...,
        **kwargs: Any,
    ) -> InfrahubNodeSync: ...

    def get(
        self,
        kind: str | type[SchemaTypeSync],
        raise_when_missing: bool = True,
        at: Timestamp | None = None,
        branch: str | None = None,
        timeout: int | None = None,
        id: str | None = None,
        hfid: list[str] | None = None,
        include: list[str] | None = None,
        exclude: list[str] | None = None,
        populate_store: bool = True,
        fragment: bool = False,
        prefetch_relationships: bool = False,
        property: bool = False,
        include_metadata: bool = False,
        include_owners: bool = False,
        query_name: str | None = None,
        priority: Priority | None = None,
        only: list[str] | None = None,
        **kwargs: Any,
    ) -> InfrahubNodeSync | SchemaTypeSync | None:
        """Retrieve a single node of a given kind, by ID, human-friendly ID or other filters.

        Args:
            kind (str): kind of the node to query
            raise_when_missing (bool, optional): Raise NodeNotFoundError when no node matches, instead of returning
                None. Defaults to True.
            at (Timestamp, optional): Time of the query. Defaults to Now.
            branch (str, optional): Name of the branch to query from. Defaults to default_branch.
            timeout (int, optional): Overrides default timeout used when querying the GraphQL API. Specified in seconds.
            id (str, optional): ID of the node. A value that is not a UUID is matched against the kind's default
                filter when it has one.
            hfid (list[str], optional): Human-friendly ID of the node.
            include (list[str], optional): List of attributes or relationships to include in the query.
            exclude (list[str], optional): List of attributes or relationships to exclude from the query.
            populate_store (bool, optional): Flag to indicate whether to populate the store with the retrieved node.
            fragment (bool, optional): Flag to use GraphQL fragments for generic schemas.
            prefetch_relationships (bool, optional): Flag to indicate whether to pre-fetch related node data.
            property (bool, optional): Flag to include the properties of the attributes and relationships.
            include_owners (bool, optional): If True, includes the owners and the sources of the node,
                of its attributes and of its relationships in the query.
            include_metadata (bool, optional): If True, includes node_metadata and relationship_metadata in the query.
            query_name (str, optional): If provided is used as the GraphQL operation name else Get_<kind> is used.
            priority (Priority, optional): Per-request priority emitted as the X-Priority header, overriding the
                client default for these requests only. When None, the client default (if any) is used.
            only (list[str], optional): Fetch only these attributes and relationships, plus `id`, `display_label`
                and `__typename`; name `hfid` to fetch the HFID the server stores. Reading a field that was not
                fetched raises FieldNotLoadedError. Cannot be combined with `include` or `exclude`.
            **kwargs (Any): Additional filter criteria for the query.

        Returns:
            InfrahubNodeSync | None: The node, or None when no node matches and `raise_when_missing` is False.

        Raises:
            FieldSelectionConflictError: `only` is combined with `include` or `exclude`; raised before any request.
            FieldNotFoundError: A name in `only` is not a field of the kind; raised before the data query.
            TypeError: `only` is a string instead of a list of field names; raised before the data query.
            ValueError: No filter was given, or `hfid` was given for a generic kind or a kind without a
                human-friendly ID.
            NodeNotFoundError: No node matches and `raise_when_missing` is True.
            IndexError: More than one node matches.

        """
        check_only_conflict(only=only, include=include, exclude=exclude)
        branch = branch or self.default_branch
        schema = self.schema.get(kind=kind, branch=branch)
        if query_name is None:
            query_name = f"Get_{schema.kind}"

        filters: MutableMapping[str, Any] = {}

        if id:
            if not is_valid_uuid(id) and isinstance(schema, NodeSchemaAPI) and schema.default_filter:
                filters[schema.default_filter] = id
            else:
                filters["ids"] = [id]
        if hfid:
            if isinstance(schema, NodeSchemaAPI) and schema.human_friendly_id:
                filters["hfid"] = hfid
            else:
                raise ValueError("Cannot filter by HFID if the node doesn't have an HFID defined")
        if kwargs:
            filters.update(kwargs)
        if len(filters) == 0:
            raise ValueError("At least one filter must be provided to get()")

        results = self.filters(
            kind=kind,
            at=at,
            branch=branch,
            timeout=timeout,
            populate_store=populate_store,
            include=include,
            exclude=exclude,
            fragment=fragment,
            prefetch_relationships=prefetch_relationships,
            property=property,
            include_metadata=include_metadata,
            include_owners=include_owners,
            query_name=query_name,
            priority=priority,
            only=only,
            **filters,
        )

        if len(results) == 0 and raise_when_missing:
            raise NodeNotFoundError(branch_name=branch, node_type=schema.kind, identifier=filters)
        if len(results) == 0 and not raise_when_missing:
            return None
        if len(results) > 1:
            raise IndexError("More than 1 node returned")

        return results[0]

    def create_batch(self, return_exceptions: bool = False) -> InfrahubBatchSync:
        """Create a batch to execute multiple queries concurrently.

        Executing the batch will be performed using a thread pool, meaning it cannot guarantee the execution order. It is not recommended to use such
        batch to manipulate objects that depend on each others.
        """
        return InfrahubBatchSync(
            max_concurrent_execution=self.max_concurrent_execution,
            return_exceptions=return_exceptions,
        )

    def get_list_repositories(
        self,
        branches: dict[str, BranchData] | None = None,
        kind: str = "CoreGenericRepository",
    ) -> dict[str, RepositoryData]:
        raise NotImplementedError(
            "This method is deprecated in the async client and won't be implemented in the sync client."
        )

    def query_gql_query(
        self,
        name: str,
        variables: dict | None = None,
        update_group: bool = False,
        subscribers: list[str] | None = None,
        params: dict | None = None,
        branch_name: str | None = None,
        at: str | None = None,
        timeout: int | None = None,
        tracker: str | None = None,
    ) -> dict:
        url = f"{self.address}/api/query/{name}"
        url_params = copy.deepcopy(params or {})
        url_params["branch"] = branch_name or self.default_branch

        headers = self._request_headers(tracker=tracker)

        if at:
            url_params["at"] = at
        if subscribers:
            url_params["subscribers"] = subscribers

        url_params["update_group"] = str(update_group).lower()

        if url_params:
            url_params_str: list[tuple[str, str]] = []
            url_params_dict = {}
            for key, value in url_params.items():
                if isinstance(value, (list)):
                    url_params_str.extend((key, item) for item in value)
                else:
                    url_params_dict[key] = value

            url += "?"
            if url_params_dict:
                url += urlencode(url_params_dict) + "&"
            if url_params_str:
                url += urlencode(url_params_str)

        payload = {}
        if variables:
            payload["variables"] = variables

        resp = self._post(
            url=url,
            headers=headers,
            payload=payload,
            timeout=timeout or self.default_timeout,
        )

        resp.raise_for_status()

        return decode_json(response=resp)

    def create_diff(
        self,
        branch: str,
        name: str,
        from_time: datetime,
        to_time: datetime,
        wait_until_completion: bool = True,
        priority: Priority | None = None,
    ) -> bool | str:
        if from_time > to_time:
            raise ValueError("from_time must be <= to_time")
        input_data = {
            "wait_until_completion": wait_until_completion,
            "data": {
                "name": name,
                "branch": branch,
                "from_time": from_time.isoformat(),
                "to_time": to_time.isoformat(),
            },
        }

        mutation_query = MUTATION_QUERY_TASK if not wait_until_completion else {"ok": None}
        query = Mutation(mutation="DiffUpdate", input_data=input_data, query=mutation_query)
        response = self.execute_graphql(query=query.render(), tracker="mutation-diff-update", priority=priority)

        if not wait_until_completion and "task" in response["DiffUpdate"]:
            return response["DiffUpdate"]["task"]["id"]

        return response["DiffUpdate"]["ok"]

    def get_diff_summary(
        self,
        branch: str,
        name: str | None = None,
        from_time: datetime | None = None,
        to_time: datetime | None = None,
        timeout: int | None = None,
        tracker: str | None = None,
        priority: Priority | None = None,
    ) -> list[NodeDiff]:
        query = get_diff_summary_query()
        input_data = {"branch_name": branch}
        if name:
            input_data["name"] = name
        if from_time and to_time and from_time > to_time:
            raise ValueError("from_time must be <= to_time")
        if from_time:
            input_data["from_time"] = from_time.isoformat()
        if to_time:
            input_data["to_time"] = to_time.isoformat()
        response = self.execute_graphql(
            query=query,
            branch_name=branch,
            timeout=timeout,
            tracker=tracker,
            variables=input_data,
            operation_name="GetDiffSummary",
            priority=priority,
        )

        node_diffs: list[NodeDiff] = []
        diff_tree = response["DiffTree"]

        if diff_tree is None or "nodes" not in diff_tree:
            return []
        for node_dict in diff_tree["nodes"]:
            node_diff = diff_tree_node_to_node_diff(node_dict=node_dict, branch_name=branch)
            node_diffs.append(node_diff)

        return node_diffs

    def get_diff_tree(
        self,
        branch: str,
        name: str | None = None,
        from_time: datetime | None = None,
        to_time: datetime | None = None,
        timeout: int | None = None,
        tracker: str | None = None,
        priority: Priority | None = None,
    ) -> DiffTreeData | None:
        """Get complete diff tree with metadata and nodes.

        Returns None if no diff exists.

        Raises:
            ValueError: If ``from_time`` is later than ``to_time``.

        """
        query = get_diff_tree_query()
        input_data = {"branch_name": branch}
        if name:
            input_data["name"] = name
        if from_time and to_time and from_time > to_time:
            raise ValueError("from_time must be <= to_time")
        if from_time:
            input_data["from_time"] = from_time.isoformat()
        if to_time:
            input_data["to_time"] = to_time.isoformat()

        response = self.execute_graphql(
            query=query.render(),
            branch_name=branch,
            timeout=timeout,
            tracker=tracker,
            variables=input_data,
            operation_name=query.name,
            priority=priority,
        )

        diff_tree = response["DiffTree"]
        if diff_tree is None:
            return None

        # Convert nodes to NodeDiff objects
        node_diffs: list[NodeDiff] = []
        if "nodes" in diff_tree:
            for node_dict in diff_tree["nodes"]:
                node_diff = diff_tree_node_to_node_diff(node_dict=node_dict, branch_name=branch)
                node_diffs.append(node_diff)

        return DiffTreeData(
            num_added=diff_tree.get("num_added") or 0,
            num_updated=diff_tree.get("num_updated") or 0,
            num_removed=diff_tree.get("num_removed") or 0,
            num_conflicts=diff_tree.get("num_conflicts") or 0,
            to_time=diff_tree["to_time"],
            from_time=diff_tree["from_time"],
            base_branch=diff_tree["base_branch"],
            diff_branch=diff_tree["diff_branch"],
            name=diff_tree.get("name"),
            nodes=node_diffs,
        )

    @overload
    def allocate_next_ip_address(
        self,
        resource_pool: CoreNodeSync,
        kind: type[SchemaTypeSync],
        identifier: str | None = ...,
        prefix_length: int | None = ...,
        address_type: str | None = ...,
        data: dict[str, Any] | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        tracker: str | None = ...,
    ) -> SchemaTypeSync | None: ...

    @overload
    def allocate_next_ip_address(
        self,
        resource_pool: CoreNodeSync,
        kind: None = ...,
        identifier: str | None = ...,
        prefix_length: int | None = ...,
        address_type: str | None = ...,
        data: dict[str, Any] | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        tracker: str | None = ...,
    ) -> CoreNodeSync | None: ...

    def allocate_next_ip_address(
        self,
        resource_pool: CoreNodeSync,
        kind: type[SchemaTypeSync] | None = None,  # noqa: ARG002
        identifier: str | None = None,
        prefix_length: int | None = None,
        address_type: str | None = None,
        data: dict[str, Any] | None = None,
        branch: str | None = None,
        timeout: int | None = None,
        tracker: str | None = None,
    ) -> CoreNodeSync | SchemaTypeSync | None:
        """Allocate a new IP address by using the provided resource pool.

        Args:
            resource_pool (InfrahubNodeSync): Node corresponding to the pool to allocate resources from.
            identifier (str, optional): Value to perform idempotent allocation, the same resource will be returned for a given identifier.
            prefix_length (int, optional): Length of the prefix to set on the address to allocate.
            address_type (str, optional): Kind of the address to allocate.
            data (dict, optional): A key/value map to use to set attributes values on the allocated address.
            branch (str, optional): Name of the branch to allocate from. Defaults to default_branch.
            timeout (int, optional): Flag to indicate whether to populate the store with the retrieved nodes.
            tracker (str, optional): The offset for pagination.

        Returns:
            InfrahubNodeSync: Node corresponding to the allocated resource.

        Raises:
            ValueError: If ``resource_pool`` is not a ``CoreIPAddressPool``.

        """
        if resource_pool.get_kind() != "CoreIPAddressPool":
            raise ValueError("resource_pool is not an IP address pool")

        branch = branch or self.default_branch
        mutation_name = "InfrahubIPAddressPoolGetResource"

        query = self._build_ip_address_allocation_query(
            resource_pool_id=resource_pool.id,
            identifier=identifier,
            prefix_length=prefix_length,
            address_type=address_type,
            data=data,
        )
        response = self.execute_graphql(
            query=query.render(),
            branch_name=branch,
            timeout=timeout,
            tracker=tracker,
        )

        if response[mutation_name]["ok"]:
            resource_details = response[mutation_name]["node"]
            return self.get(kind=resource_details["kind"], id=resource_details["id"], branch=branch)
        return None

    @overload
    def allocate_next_ip_prefix(
        self,
        resource_pool: CoreNodeSync,
        kind: type[SchemaTypeSync],
        identifier: str | None = ...,
        prefix_length: int | None = ...,
        member_type: str | None = ...,
        prefix_type: str | None = ...,
        data: dict[str, Any] | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        tracker: str | None = ...,
    ) -> SchemaTypeSync | None: ...

    @overload
    def allocate_next_ip_prefix(
        self,
        resource_pool: CoreNodeSync,
        kind: None = ...,
        identifier: str | None = ...,
        prefix_length: int | None = ...,
        member_type: str | None = ...,
        prefix_type: str | None = ...,
        data: dict[str, Any] | None = ...,
        branch: str | None = ...,
        timeout: int | None = ...,
        tracker: str | None = ...,
    ) -> CoreNodeSync | None: ...

    def allocate_next_ip_prefix(
        self,
        resource_pool: CoreNodeSync,
        kind: type[SchemaTypeSync] | None = None,  # noqa: ARG002
        identifier: str | None = None,
        prefix_length: int | None = None,
        member_type: str | None = None,
        prefix_type: str | None = None,
        data: dict[str, Any] | None = None,
        branch: str | None = None,
        timeout: int | None = None,
        tracker: str | None = None,
    ) -> CoreNodeSync | SchemaTypeSync | None:
        """Allocate a new IP prefix by using the provided resource pool.

        Args:
            resource_pool (InfrahubNodeSync): Node corresponding to the pool to allocate resources from.
            identifier (str, optional): Value to perform idempotent allocation, the same resource will be returned for a given identifier.
            prefix_length (int, optional): Length of the prefix to allocate.
            member_type (str, optional): Member type of the prefix to allocate.
            prefix_type (str, optional): Kind of the prefix to allocate.
            data (dict, optional): A key/value map to use to set attributes values on the allocated prefix.
            branch (str, optional): Name of the branch to allocate from. Defaults to default_branch.
            timeout (int, optional): Flag to indicate whether to populate the store with the retrieved nodes.
            tracker (str, optional): The offset for pagination.

        Returns:
            InfrahubNodeSync: Node corresponding to the allocated resource.

        Raises:
            ValueError: If ``resource_pool`` is not a ``CoreIPPrefixPool``.

        """
        if resource_pool.get_kind() != "CoreIPPrefixPool":
            raise ValueError("resource_pool is not an IP prefix pool")

        branch = branch or self.default_branch
        mutation_name = "InfrahubIPPrefixPoolGetResource"

        query = self._build_ip_prefix_allocation_query(
            resource_pool_id=resource_pool.id,
            identifier=identifier,
            prefix_length=prefix_length,
            member_type=member_type,
            prefix_type=prefix_type,
            data=data,
        )
        response = self.execute_graphql(
            query=query.render(),
            branch_name=branch,
            timeout=timeout,
            tracker=tracker,
        )

        if response[mutation_name]["ok"]:
            resource_details = response[mutation_name]["node"]
            return self.get(kind=resource_details["kind"], id=resource_details["id"], branch=branch)
        return None

    def repository_update_commit(
        self,
        branch_name: str,
        repository_id: str,
        commit: str,
        is_read_only: bool = False,
    ) -> bool:
        raise NotImplementedError(
            "This method is deprecated in the async client and won't be implemented in the sync client."
        )

    @handle_relogin_sync
    def _get(self, url: str, headers: dict | None = None, timeout: int | None = None) -> httpx.Response:
        """Execute a HTTP GET with HTTPX.

        Raises:
            ServerNotReachableError: If we are not able to connect to the server.
            ServerNotResponsiveError: If the server didn't respond before the timeout expired.

        """
        self.login()

        headers = self._merge_request_headers(headers)

        return self._request(
            url=url,
            method=HTTPMethod.GET,
            headers=headers,
            timeout=timeout or self.default_timeout,
        )

    @handle_relogin_sync
    def _put(self, url: str, payload: dict, headers: dict | None = None, timeout: int | None = None) -> httpx.Response:
        """Execute a HTTP PUT with HTTPX.

        Raises:
            ServerNotReachableError: If we are not able to connect to the server.
            ServerNotResponsiveError: If the server didn't respond before the timeout expired.

        """
        self.login()

        headers = self._merge_request_headers(headers)

        return self._request(
            url=url,
            method=HTTPMethod.PUT,
            headers=headers,
            timeout=timeout or self.default_timeout,
            payload=payload,
        )

    @handle_relogin_sync
    def _delete(self, url: str, headers: dict | None = None, timeout: int | None = None) -> httpx.Response:
        """Execute a HTTP DELETE with HTTPX.

        Raises:
            ServerNotReachableError: If we are not able to connect to the server.
            ServerNotResponsiveError: If the server didn't respond before the timeout expired.

        """
        self.login()

        headers = self._merge_request_headers(headers)

        return self._request(
            url=url,
            method=HTTPMethod.DELETE,
            headers=headers,
            timeout=timeout or self.default_timeout,
        )

    @contextmanager
    def _get_streaming(
        self,
        url: str,
        headers: dict | None = None,
        timeout: int | None = None,
        retry_state: RetryState | None = None,
    ) -> Generator[httpx.Response, None, None]:
        """Execute a streaming HTTP GET with HTTPX.

        Returns a context manager that yields the streaming response.
        Use this for downloading large files without loading into memory.

        Only the stream initiation is retried here: a transient failure while the caller reads the body is
        raised as ``ServerNotResponsiveError``. Pass ``retry_state`` from an outer loop that restarts the whole
        transfer, such as the file handler's download to disk, so both share one retry budget.

        Yields:
            httpx.Response: The streaming HTTP response.

        Raises:
            ServerNotReachableError: If we are not able to connect to the server.
            ServerNotResponsiveError: If the server didn't respond before the timeout expired, or the
                connection was lost while the caller was reading the body.

        """
        self.login()

        headers = self._merge_request_headers(headers)

        request_timeout = timeout or self.default_timeout
        with httpx.Client(**self._build_proxy_config(), verify=self.config.tls_context) as client:
            open_stream: dict[str, ExitStack] = {}
            retry_state = retry_state or self._retry_handler.new_state()

            def send() -> httpx.Response:
                # Retry stream initiation only (a 429 or a transient status arrives in the headers
                # before the body): a failed attempt is read and closed here, a successful stream is
                # left open for the caller and closed afterwards.
                stack = ExitStack()
                try:
                    response = stack.enter_context(
                        client.stream(
                            method="GET", url=url, headers=headers, timeout=self._build_timeout(request_timeout)
                        )
                    )
                except CONNECTION_LOST_EXCEPTIONS as exc:
                    raise ServerNotReachableError(address=self.address) from exc
                except httpx.TimeoutException as exc:
                    raise ServerNotResponsiveError(url=url, timeout=request_timeout) from exc
                if self._is_retried_stream_status(response.status_code, retry_state):
                    try:
                        response.read()
                    finally:
                        stack.close()
                else:
                    open_stream["stack"] = stack
                return response

            def send_with_rate_limit() -> httpx.Response:
                return self._rate_limit_handler.send(send=send, url=url)

            try:
                response = self._retry_handler.send(send=send_with_rate_limit, url=url, state=retry_state)
                try:
                    yield response
                finally:
                    stack = open_stream.get("stack")
                    if stack is not None:
                        stack.close()
            except CONNECTION_LOST_EXCEPTIONS as exc:
                # Stream initiation maps its own failures inside send(); this is the body read breaking off.
                raise ServerNotResponsiveError(
                    url=url, message=f"Connection to '{url}' was lost while reading the response."
                ) from exc
            except httpx.TimeoutException as exc:
                raise ServerNotResponsiveError(url=url, timeout=request_timeout) from exc

    @handle_relogin_sync
    def _post(
        self,
        url: str,
        payload: dict,
        headers: dict | None = None,
        timeout: int | None = None,
        retry_state: RetryState | None = None,
    ) -> httpx.Response:
        """Execute a HTTP POST with HTTPX.

        ``retry_state`` lets a caller that retries on its own (``execute_graphql``) share one retry budget
        with the transport-level retries performed by ``_request``.

        Raises:
            ServerNotReachableError: If we are not able to connect to the server.
            ServerNotResponsiveError: If the server didn't respond before the timeout expired.

        """
        self.login()

        headers = self._merge_request_headers(headers)

        return self._request(
            url=url,
            method=HTTPMethod.POST,
            payload=payload,
            headers=headers,
            timeout=timeout or self.default_timeout,
            retry_state=retry_state,
        )

    def _request(
        self,
        url: str,
        method: HTTPMethod,
        headers: dict[str, Any],
        timeout: int,
        payload: dict | None = None,
        retry_state: RetryState | None = None,
    ) -> httpx.Response:
        def send() -> httpx.Response:
            return self._request_method(url=url, method=method, headers=headers, timeout=timeout, payload=payload)

        def send_with_rate_limit() -> httpx.Response:
            return self._rate_limit_handler.send(send=send, url=url)

        response = self._retry_handler.send(send=send_with_rate_limit, url=url, state=retry_state)
        self._record(response)
        return response

    def _default_request_method(
        self,
        url: str,
        method: HTTPMethod,
        headers: dict[str, Any],
        timeout: int,
        payload: dict | None = None,
    ) -> httpx.Response:
        params: dict[str, Any] = {}
        if payload:
            params["json"] = payload

        with httpx.Client(**self._build_proxy_config(), verify=self.config.tls_context) as client:
            try:
                response = client.request(
                    method=method.value,
                    url=url,
                    headers=headers,
                    timeout=self._build_timeout(timeout),
                    **params,
                )
            except CONNECTION_LOST_EXCEPTIONS as exc:
                raise ServerNotReachableError(address=self.address) from exc
            except httpx.TimeoutException as exc:
                raise ServerNotResponsiveError(url=url, timeout=timeout) from exc

        return response

    def refresh_login(self) -> None:
        if not self.refresh_token:
            return

        url = f"{self.address}/api/auth/refresh"
        response = self._request(
            url=url,
            method=HTTPMethod.POST,
            headers={
                "content-type": "application/json",
                "Authorization": f"Bearer {self.refresh_token}",
            },
            timeout=self.default_timeout,
        )

        response.raise_for_status()
        data = decode_json(response=response)
        self.access_token = data["access_token"]
        self.headers["Authorization"] = f"Bearer {self.access_token}"

    def login(self, refresh: bool = False) -> None:
        if not self.config.password_authentication:
            return

        if self.access_token and not refresh:
            return

        if self.refresh_token and refresh:
            try:
                self.refresh_login()
                return
            except httpx.HTTPStatusError as exc:
                # If we got a 401 while trying to refresh a token we must restart the authentication process
                # Other status codes indicate other errors
                if exc.response.status_code != 401:
                    raise authentication_error_from_response(response=exc.response) from exc

        url = f"{self.address}/api/auth/login"
        response = self._request(
            url=url,
            method=HTTPMethod.POST,
            payload={
                "username": self.config.username,
                "password": self.config.password,
            },
            headers={"content-type": "application/json"},
            timeout=self.default_timeout,
        )

        response.raise_for_status()
        data = decode_json(response=response)
        self.access_token = data["access_token"]
        self.refresh_token = data["refresh_token"]
        self.headers["Authorization"] = f"Bearer {self.access_token}"

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        try:
            if exc_type is None and self.mode == InfrahubClientMode.TRACKING:
                self.group_context.update_group()
        finally:
            # update_group() can raise, and leaving the client in tracking mode would
            # silently enroll every later save into the stale context.
            self.mode = InfrahubClientMode.DEFAULT

    def convert_object_type(
        self,
        node_id: str,
        target_kind: str,
        branch: str | None = None,
        fields_mapping: dict[str, ConversionFieldInput] | None = None,
    ) -> InfrahubNodeSync:
        """Convert a given node to another kind on a given branch.

        `fields_mapping` keys are target fields names and its values indicate how to fill in these fields.
        Any mandatory field not having an equivalent field in the source kind should be specified in this
        mapping. See https://docs.infrahub.app/guides/object-conversion for more information.
        """
        mapping_dict = (
            {}
            if fields_mapping is None
            else {field_name: model.model_dump(mode="json") for field_name, model in fields_mapping.items()}
        )

        branch_name = branch or self.default_branch
        response = self.execute_graphql(
            query=CONVERT_OBJECT_MUTATION,
            variables={
                "node_id": node_id,
                "fields_mapping": mapping_dict,
                "target_kind": target_kind,
            },
            branch_name=branch_name,
        )
        return InfrahubNodeSync.from_graphql(client=self, branch=branch_name, data=response["ConvertObjectType"])
