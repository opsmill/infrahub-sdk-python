from __future__ import annotations

import asyncio
import inspect
import json
import warnings
from collections.abc import MutableMapping
from enum import Enum
from time import sleep
from typing import TYPE_CHECKING, Any, TypeAlias, TypedDict
from urllib.parse import urlencode

import httpx
from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError

from ..exceptions import (
    ApiError,
    BranchNotFoundError,
    InvalidResponseError,
    JsonDecodeError,
    SchemaNamespaceNotFoundError,
    SchemaNotFoundError,
    URLNotFoundError,
    ValidationError,
    VersionNotSupportedError,
    authentication_error_from_response,
)
from ..graphql import Mutation
from ..protocols_base import CoreNodeBase
from ..queries import SCHEMA_HASH_SYNC_STATUS
from ..utils import decode_json
from .export import SchemaExportDocument, SchemaExportMode, split_by_namespace
from .generated.read import InfrahubSchemaRead
from .generated.write import InfrahubSchemaWrite
from .main import (
    AttributeSchema,
    AttributeSchemaAPI,
    BranchSchema,
    BranchSupportType,
    GenericSchema,
    GenericSchemaAPI,
    NodeSchema,
    NodeSchemaAPI,
    ProfileSchemaAPI,
    RelationshipCardinality,
    RelationshipKind,
    RelationshipSchema,
    RelationshipSchemaAPI,
    SchemaRoot,
    SchemaRootAPI,
    TemplateSchemaAPI,
)
from .validate import (
    SchemaValidationErrorDetail,
    SchemaValidationResult,
    SchemaValidationWarningDetail,
    validate_schema,
)

if TYPE_CHECKING:
    from ..client import InfrahubClient, InfrahubClientSync, SchemaType, SchemaTypeSync
    from ..node import InfrahubNode, InfrahubNodeSync

    InfrahubNodeTypes: TypeAlias = InfrahubNode | InfrahubNodeSync


__all__ = [
    "AttributeSchema",
    "AttributeSchemaAPI",
    "BranchSupportType",
    "GenericSchema",
    "GenericSchemaAPI",
    "InfrahubSchemaRead",
    "InfrahubSchemaWrite",
    "NodeSchema",
    "NodeSchemaAPI",
    "ProfileSchemaAPI",
    "RelationshipCardinality",
    "RelationshipKind",
    "RelationshipSchema",
    "RelationshipSchemaAPI",
    "SchemaExportDocument",
    "SchemaExportMode",
    "SchemaRoot",
    "SchemaRootAPI",
    "SchemaValidationErrorDetail",
    "SchemaValidationResult",
    "SchemaValidationWarningDetail",
    "TemplateSchemaAPI",
    "split_by_namespace",
    "validate_schema",
]

SCHEMA_EXPORT_MIN_INFRAHUB_VERSION = "1.13.0"
"""First Infrahub release that serves the schema export endpoint."""

SCHEMA_STAGE_MIN_INFRAHUB_VERSION = "1.13.0"
"""First Infrahub release that can stage a schema change."""

SCHEMA_REQUEST_MIN_TIMEOUT_SECONDS = 120

_SCHEMA_REFUSAL_STATUS_CODES = frozenset(
    {
        httpx.codes.BAD_REQUEST,
        httpx.codes.UNPROCESSABLE_ENTITY,
        httpx.codes.UNAUTHORIZED,
        httpx.codes.FORBIDDEN,
    }
)

# An older server routes the export URL as a request for a schema kind named "export".
_SCHEMA_EXPORT_MISSING_MESSAGE = "Unable to find the schema 'export' in the registry"

# An older server answers any unknown API path with this message.
_SCHEMA_STAGE_MISSING_MESSAGE = "The requested endpoint /api/schema/stage does not exist"


def _response_errors(response: httpx.Response) -> list[dict[str, Any]]:
    try:
        body = response.json()
    except json.decoder.JSONDecodeError:
        return []
    errors = body.get("errors") if isinstance(body, dict) else None
    return [error for error in errors if isinstance(error, dict)] if isinstance(errors, list) else []


def _error_namespace(error: dict[str, Any]) -> str | None:
    """Return the namespace a schema export error names in its extensions, if any."""
    extensions = error.get("extensions")
    namespace = extensions.get("namespace") if isinstance(extensions, dict) else None
    return namespace if isinstance(namespace, str) else None


class DropdownMutationOptionalArgs(TypedDict):
    color: str | None
    description: str | None
    label: str | None


class DropdownMutation(str, Enum):
    add = "SchemaDropdownAdd"
    remove = "SchemaDropdownRemove"


class EnumMutation(str, Enum):
    add = "SchemaEnumAdd"
    remove = "SchemaEnumRemove"


MainSchemaTypes: TypeAlias = NodeSchema | GenericSchema
MainSchemaTypesAPI: TypeAlias = NodeSchemaAPI | GenericSchemaAPI | ProfileSchemaAPI | TemplateSchemaAPI
MainSchemaTypesAll: TypeAlias = (
    NodeSchema | GenericSchema | NodeSchemaAPI | GenericSchemaAPI | ProfileSchemaAPI | TemplateSchemaAPI
)


class SchemaWarningType(Enum):
    DEPRECATION = "deprecation"
    IGNORED_VALUE = "ignored_value"
    KEPT_VALUE = "kept_value"
    RENAMED = "renamed"
    MIGRATE_NOT_FOUND = "migrate_not_found"


class SchemaWarningKind(BaseModel):
    kind: str = Field(..., description="The kind impacted by the warning")
    field: str | None = Field(default=None, description="The attribute or relationship impacted by the warning")

    @property
    def display(self) -> str:
        suffix = f".{self.field}" if self.field else ""
        return f"{self.kind}{suffix}"


class SchemaWarning(BaseModel):
    # Left to right so a known type becomes the enum member, while a type added by a newer server stays a string.
    type: SchemaWarningType | str = Field(..., description="The type of warning", union_mode="left_to_right")
    kinds: list[SchemaWarningKind] = Field(default_factory=list, description="The kinds impacted by the warning")
    message: str = Field(..., description="The message that describes the warning")


class InfrahubSchemaBase:
    client: InfrahubClient | InfrahubClientSync
    cache: dict[str, BranchSchema]

    def __init__(self, client: InfrahubClient | InfrahubClientSync) -> None:
        self.client = client
        self.cache = {}

    def _load_url(self, branch: str, force: bool) -> str:
        url_parts = [("branch", branch)]
        if force:
            url_parts.append(("force", "true"))
        return f"{self.client.address}/api/schema/load?{urlencode(url_parts)}"

    def _stage_url(self, branch: str) -> str:
        return f"{self.client.address}/api/schema/stage?{urlencode({'branch': branch})}"

    def _export_url(self, branch: str, namespaces: list[str] | None, mode: SchemaExportMode) -> str:
        url_parts = [("branch", branch)]
        if namespaces:
            url_parts.extend([("namespaces", ns) for ns in namespaces])
        url_parts.append(("mode", SchemaExportMode(mode).value))
        return f"{self.client.address}/api/schema/export?{urlencode(url_parts)}"

    @staticmethod
    def _parse_export_response(response: httpx.Response, branch: str) -> tuple[dict[str, Any], SchemaExportDocument]:
        """Read the schema export endpoint's response.

        Returns the JSON body as the server sent it and the document checked against the write models. The write
        models of this SDK version drop the fields they do not declare, so only the JSON body holds every field.

        Raises:
            AuthenticationError: When the server rejects the credentials (401) or the permissions (403).
            BranchNotFoundError: When the branch does not exist on the server.
            VersionNotSupportedError: When the server is older than the first release with the endpoint.
            SchemaNamespaceNotFoundError: When a requested namespace does not exist on the branch or cannot be
                exported, with one message per namespace.
            URLNotFoundError: When the server returns a 404 that does not name a namespace.
            ApiError: When the server returns any other error, with the messages the server returned.
            JsonDecodeError: When the server returns a body that is not JSON.
            InvalidResponseError: When the document holds a value this SDK version cannot read.

        """  # noqa: DOC501  # raises via a factory, whose name ruff reads as the exception's
        if response.status_code == httpx.codes.OK:
            try:
                payload = response.json()
                return payload, SchemaExportDocument.model_validate(payload)
            except json.decoder.JSONDecodeError as exc:
                raise JsonDecodeError(
                    message=f"Invalid schema export response received from the server at {response.url}: {response.text} [{response.status_code}]",
                    content=response.text,
                    url=str(response.url),
                ) from exc
            except PydanticValidationError as exc:
                raise InvalidResponseError(
                    f"The schema export from {response.url} holds a value this version of the SDK cannot read; "
                    f"use an SDK version that matches the Infrahub server. {exc}"
                ) from exc

        if response.status_code in {httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN}:
            raise authentication_error_from_response(response=response)

        if response.status_code == httpx.codes.BAD_REQUEST:
            raise BranchNotFoundError(
                identifier=branch, message=f"The requested branch was not found on the server [{branch}]"
            )

        error_list = _response_errors(response=response)
        messages = [error["message"] for error in error_list if isinstance(error.get("message"), str)]

        if response.status_code == httpx.codes.UNPROCESSABLE_ENTITY and _SCHEMA_EXPORT_MISSING_MESSAGE in messages:
            raise VersionNotSupportedError(
                feature="The schema export", required_version=SCHEMA_EXPORT_MIN_INFRAHUB_VERSION
            )

        if response.status_code == httpx.codes.NOT_FOUND:
            named_errors = [(error, _error_namespace(error)) for error in error_list]
            if not named_errors or any(namespace is None for _, namespace in named_errors):
                raise URLNotFoundError(url=str(response.url))
            namespaces = [namespace for _, namespace in named_errors if namespace is not None]
            namespace_messages = [
                message
                if isinstance(message := error.get("message"), str)
                else f"The namespace '{namespace}' cannot be exported"
                for error, namespace in named_errors
            ]
            namespace_error = SchemaNamespaceNotFoundError(namespaces=namespaces, messages=namespace_messages)
            namespace_error.http_status = response.status_code
            namespace_error.errors = error_list
            raise namespace_error

        details = " | ".join(messages) if messages else response.text
        api_error = ApiError(message=f"HTTP {response.status_code}: {details}")
        api_error.http_status = response.status_code
        api_error.errors = error_list
        raise api_error

    def validate(self, data: dict[str, Any]) -> SchemaValidationResult:
        """Validate a schema payload against the generated write contract.

        Returns:
            The verdict, carrying a warning for every read-only field the payload sets.

        Raises:
            ValueError: When the payload is invalid, joining every field-level message.

        """
        # Delegating to the offline validator keeps this verdict identical to the one
        # /api/schema/load reaches, since the server runs the same models.
        return validate_schema(schema=data, raise_on_error=True)

    def validate_data_against_schema(self, schema: MainSchemaTypesAPI, data: dict) -> None:
        for key in data:
            if key not in schema.relationship_names + schema.attribute_names:
                identifier = f"{schema.kind}"
                raise ValidationError(
                    identifier=identifier,
                    message=f"{key} is not a valid value for {identifier}",
                )

    def set_cache(self, schema: dict[str, Any] | SchemaRootAPI | BranchSchema, branch: str | None = None) -> None:
        """Set the cache manually (primarily for unit testing).

        Args:
            schema: The schema to set the cache as provided by the /api/schema endpoint either in dict or SchemaRootAPI format
            branch: The name of the branch to set the cache for.

        """
        branch = branch or self.client.default_branch

        if isinstance(schema, SchemaRootAPI):
            schema = BranchSchema.from_schema_root_api(data=schema)
        elif isinstance(schema, dict):
            schema = BranchSchema.from_api_response(data=schema)

        self.cache[branch] = schema

    def generate_payload_create(
        self,
        schema: MainSchemaTypesAPI,
        data: dict,
        source: str | None = None,
        owner: str | None = None,
        is_protected: bool | None = None,
    ) -> dict[str, Any]:
        obj_data: dict[str, Any] = {}
        item_metadata: dict[str, Any] = {}
        if source:
            item_metadata["source"] = str(source)
        if owner:
            item_metadata["owner"] = str(owner)
        if is_protected is not None:
            item_metadata["is_protected"] = is_protected

        for key, value in data.items():
            obj_data[key] = {}
            if key in schema.attribute_names:
                obj_data[key] = {"value": value}
                obj_data[key].update(item_metadata)
            elif key in schema.relationship_names:
                rel = schema.get_relationship(name=key)
                if rel:
                    if rel.cardinality == RelationshipCardinality.ONE:
                        obj_data[key] = {"id": str(value)}
                        obj_data[key].update(item_metadata)
                    elif rel.cardinality == RelationshipCardinality.MANY:
                        obj_data[key] = [{"id": str(item)} for item in value]
                        for item in obj_data[key]:
                            item.update(item_metadata)

        return obj_data

    @staticmethod
    def _validate_load_schema_response(response: httpx.Response) -> SchemaLoadResponse:
        if response.status_code == httpx.codes.OK:
            status = response.json()
            return SchemaLoadResponse(
                hash=status["hash"], previous_hash=status["previous_hash"], warnings=status.get("warnings") or []
            )

        if response.status_code in _SCHEMA_REFUSAL_STATUS_CODES:
            return SchemaLoadResponse(errors=response.json())

        response.raise_for_status()

        raise InvalidResponseError(message=f"Invalid response received from server HTTP {response.status_code}")

    def _parse_stage_response(self, response: httpx.Response) -> SchemaStageResponse:
        if response.status_code == httpx.codes.ACCEPTED:
            body = decode_json(response=response)
            return SchemaStageResponse(
                schema_change_id=body["schema_change_id"],
                task_id=body["task_id"],
                diff=body["diff"],
                warnings=body.get("warnings") or [],
            )

        if response.status_code in _SCHEMA_REFUSAL_STATUS_CODES:
            return SchemaStageResponse(errors=decode_json(response=response))

        if response.status_code == httpx.codes.NOT_FOUND and any(
            error.get("message") == _SCHEMA_STAGE_MISSING_MESSAGE for error in _response_errors(response=response)
        ):
            raise VersionNotSupportedError(
                feature="Staging a schema change", required_version=SCHEMA_STAGE_MIN_INFRAHUB_VERSION
            )

        response.raise_for_status()

        raise InvalidResponseError(message=f"Invalid response received from server HTTP {response.status_code}")

    @staticmethod
    def _get_schema_name(schema: type[SchemaType | SchemaTypeSync] | str) -> str:
        if isinstance(schema, str):
            return schema

        if isinstance(schema, type) and issubclass(schema, CoreNodeBase):
            save = getattr(schema, "save", None)
            if save is not None and inspect.iscoroutinefunction(save):
                return schema.__name__
            if schema.__name__[-4:] == "Sync":
                return schema.__name__[:-4]
            return schema.__name__

        raise ValueError("schema must be a CoreNode subclass or a string")

    @staticmethod
    def _parse_schema_response(response: httpx.Response, branch: str) -> MutableMapping[str, Any]:
        if response.status_code == 400:
            raise BranchNotFoundError(
                identifier=branch, message=f"The requested branch was not found on the server [{branch}]"
            )
        response.raise_for_status()

        try:
            data: MutableMapping[str, Any] = response.json()
        except json.decoder.JSONDecodeError as exc:
            raise JsonDecodeError(
                message=f"Invalid Schema response received from the server at {response.url}: {response.text} [{response.status_code}] ",
                content=response.text,
                url=str(response.url),
            ) from exc

        return data

    @staticmethod
    def _deprecated_schema_timeout() -> None:
        warnings.warn(
            "The 'timeout' parameter is deprecated while fetching the schema and will be removed version 2.0.0 of the Infrahub Python SDK. "
            "Use client.default_timeout instead.",
            DeprecationWarning,
            stacklevel=2,
        )


class InfrahubSchema(InfrahubSchemaBase):
    client: InfrahubClient

    async def get(
        self,
        kind: type[SchemaType | SchemaTypeSync] | str,
        branch: str | None = None,
        refresh: bool = False,
        timeout: int | None = None,
    ) -> MainSchemaTypesAPI:
        branch = branch or self.client.default_branch

        kind_str = self._get_schema_name(schema=kind)

        if timeout:
            self._deprecated_schema_timeout()

        if refresh:
            self.cache[branch] = await self._fetch(branch=branch)

        if branch in self.cache and kind_str in self.cache[branch].nodes:
            return self.cache[branch].nodes[kind_str]

        # Fetching the latest schema from the server if we didn't fetch it earlier
        #   because we coulnd't find the object on the local cache
        if not refresh:
            self.cache[branch] = await self._fetch(branch=branch)

        if branch in self.cache and kind_str in self.cache[branch].nodes:
            return self.cache[branch].nodes[kind_str]

        raise SchemaNotFoundError(identifier=kind_str)

    async def all(
        self,
        branch: str | None = None,
        refresh: bool = False,
        namespaces: list[str] | None = None,
        schema_hash: str | None = None,
    ) -> MutableMapping[str, MainSchemaTypesAPI]:
        """Retrieve the entire schema for a given branch.

        if present in cache, the schema will be served from the cache, unless refresh is set to True
        if the schema is not present in the cache, it will be fetched automatically from the server

        Args:
            branch (str, optional): Name of the branch to query. Defaults to default_branch.
            refresh (bool, optional): Force a refresh of the schema. Defaults to False.
            schema_hash (str, optional): Only refresh if the current schema doesn't match this hash.

        Returns:
            dict[str, MainSchemaTypes]: Dictionary of all schema organized by kind

        """
        branch = branch or self.client.default_branch
        if refresh and branch in self.cache and schema_hash and self.cache[branch].hash == schema_hash:
            refresh = False

        if refresh or branch not in self.cache:
            self.cache[branch] = await self._fetch(branch=branch, namespaces=namespaces)

        return self.cache[branch].nodes

    async def load(
        self,
        schemas: list[dict],
        branch: str | None = None,
        wait_until_converged: bool = False,
        force: bool = False,
    ) -> SchemaLoadResponse:
        """Load schemas into a branch.

        Args:
            schemas: the schema documents to load.
            branch: the branch to load them into, the default branch when not set.
            wait_until_converged: wait until every worker uses the new schema.
            force: load the schemas even when a schema change is staged on the branch.
        """
        branch = branch or self.client.default_branch
        url = self._load_url(branch=branch, force=force)
        response = await self.client._post(
            url=url,
            timeout=max(SCHEMA_REQUEST_MIN_TIMEOUT_SECONDS, self.client.default_timeout),
            payload={"schemas": schemas},
        )

        if wait_until_converged:
            await self.wait_until_converged(branch=branch)

        return self._validate_load_schema_response(response=response)

    async def stage(self, schemas: list[dict], branch: str | None = None) -> SchemaStageResponse:
        """Stage schemas on a branch, without changing its schema or its data.

        Infrahub stores the change and calculates its impact. A schema change already staged on the branch is
        replaced, unless the schemas change nothing.

        Args:
            branch: the branch to stage them on, the default branch when not set.

        Returns:
            The staged schema change. When Infrahub refuses the schemas, only `errors` is set.

        Raises:
            VersionNotSupportedError: When the server is older than the first release that can stage a schema change.

        """
        branch = branch or self.client.default_branch
        response = await self.client._post(
            url=self._stage_url(branch=branch),
            timeout=max(SCHEMA_REQUEST_MIN_TIMEOUT_SECONDS, self.client.default_timeout),
            payload={"schemas": schemas},
        )
        return self._parse_stage_response(response=response)

    async def wait_until_converged(self, branch: str | None = None) -> None:
        """Wait until the schema has converged on the selected branch or the timeout has been reached."""
        waited = 0
        while True:
            if await self.in_sync(branch=branch):
                self.client.log.info(f"Schema successfully converged after {waited} seconds")
                return

            if waited >= self.client.config.schema_converge_timeout:
                self.client.log.warning(f"Schema not converged after {waited} seconds, proceeding regardless")
                return

            waited += 1
            await asyncio.sleep(delay=1)

    async def in_sync(self, branch: str | None = None) -> bool:
        """Indicate if the schema is in sync across all workers for the provided branch."""
        response = await self.client.execute_graphql(query=SCHEMA_HASH_SYNC_STATUS, branch_name=branch)
        return response["InfrahubStatus"]["summary"]["schema_hash_synced"]

    async def check(self, schemas: list[dict], branch: str | None = None) -> tuple[bool, dict | None]:
        branch = branch or self.client.default_branch
        url = f"{self.client.address}/api/schema/check?branch={branch}"
        response = await self.client._post(
            url=url,
            timeout=max(SCHEMA_REQUEST_MIN_TIMEOUT_SECONDS, self.client.default_timeout),
            payload={"schemas": schemas},
        )

        if response.status_code == httpx.codes.ACCEPTED:
            return True, response.json()

        if response.status_code == httpx.codes.UNPROCESSABLE_ENTITY:
            return False, response.json()

        response.raise_for_status()
        return False, None

    async def _get_kind_and_attribute_schema(
        self, kind: str | InfrahubNodeTypes, attribute: str, branch: str | None = None
    ) -> tuple[str, AttributeSchemaAPI]:
        node_kind: str = kind._schema.kind if not isinstance(kind, str) else kind
        node_schema = await self.client.schema.get(kind=node_kind, branch=branch)
        schema_attr = node_schema.get_attribute(name=attribute)

        if schema_attr is None:
            raise ValueError(f"Unable to find attribute {attribute}")

        return node_kind, schema_attr

    async def _mutate_enum_attribute(
        self,
        mutation: EnumMutation,
        kind: str | InfrahubNodeTypes,
        attribute: str,
        option: str | int,
        branch: str | None = None,
    ) -> None:
        node_kind, schema_attr = await self._get_kind_and_attribute_schema(
            kind=kind, attribute=attribute, branch=branch
        )

        if schema_attr.enum is None:
            raise ValueError(f"Attribute '{schema_attr.name}' is not of kind Enum")

        input_data = {"data": {"kind": node_kind, "attribute": schema_attr.name, "enum": option}}

        query = Mutation(mutation=mutation.value, input_data=input_data, query={"ok": None})
        await self.client.execute_graphql(
            query=query.render(),
            branch_name=branch,
            tracker=f"mutation-{mutation.name}-add",
            timeout=max(60, self.client.default_timeout),
        )

    async def add_enum_option(
        self, kind: str | InfrahubNodeTypes, attribute: str, option: str | int, branch: str | None = None
    ) -> None:
        await self._mutate_enum_attribute(
            mutation=EnumMutation.add, kind=kind, attribute=attribute, option=option, branch=branch
        )

    async def remove_enum_option(
        self, kind: str | InfrahubNodeTypes, attribute: str, option: str | int, branch: str | None = None
    ) -> None:
        await self._mutate_enum_attribute(
            mutation=EnumMutation.remove, kind=kind, attribute=attribute, option=option, branch=branch
        )

    async def _mutate_dropdown_attribute(
        self,
        mutation: DropdownMutation,
        kind: str | InfrahubNodeTypes,
        attribute: str,
        option: str,
        branch: str | None = None,
        dropdown_optional_args: DropdownMutationOptionalArgs | None = None,
    ) -> None:
        dropdown_optional_args = dropdown_optional_args or DropdownMutationOptionalArgs(
            color="", description="", label=""
        )

        node_kind, schema_attr = await self._get_kind_and_attribute_schema(
            kind=kind, attribute=attribute, branch=branch
        )

        if schema_attr.kind != "Dropdown":
            raise ValueError(f"Attribute '{schema_attr.name}' is not of kind Dropdown")

        input_data: dict[str, dict[str, Any]] = {
            "data": {
                "kind": node_kind,
                "attribute": schema_attr.name,
                "dropdown": option,
            }
        }
        if mutation == DropdownMutation.add:
            input_data["data"].update(dropdown_optional_args)

        query = Mutation(mutation=mutation.value, input_data=input_data, query={"ok": None})
        await self.client.execute_graphql(
            query=query.render(),
            branch_name=branch,
            tracker=f"mutation-{mutation.name}-remove",
            timeout=max(60, self.client.default_timeout),
        )

    async def remove_dropdown_option(
        self, kind: str | InfrahubNodeTypes, attribute: str, option: str, branch: str | None = None
    ) -> None:
        await self._mutate_dropdown_attribute(
            mutation=DropdownMutation.remove, kind=kind, attribute=attribute, option=option, branch=branch
        )

    async def add_dropdown_option(
        self,
        kind: str | InfrahubNodeTypes,
        attribute: str,
        option: str,
        color: str | None = "",
        description: str | None = "",
        label: str | None = "",
        branch: str | None = None,
    ) -> None:
        dropdown_optional_args = DropdownMutationOptionalArgs(color=color, description=description, label=label)
        await self._mutate_dropdown_attribute(
            mutation=DropdownMutation.add,
            kind=kind,
            attribute=attribute,
            option=option,
            branch=branch,
            dropdown_optional_args=dropdown_optional_args,
        )

    async def fetch(
        self, branch: str, namespaces: list[str] | None = None, timeout: int | None = None, populate_cache: bool = True
    ) -> MutableMapping[str, MainSchemaTypesAPI]:
        """Fetch the schema from the server for a given branch.

        Args:
            branch: Name of the branch to fetch the schema for.
            timeout: Overrides default timeout used when querying the schema. deprecated.
            populate_cache: Whether to populate the cache with the fetched schema. Defaults to True.

        Returns:
            dict[str, MainSchemaTypes]: Dictionary of all schema organized by kind

        """
        if timeout:
            self._deprecated_schema_timeout()

        branch_schema = await self._fetch(branch=branch, namespaces=namespaces)

        if populate_cache:
            self.cache[branch] = branch_schema

        return branch_schema.nodes

    async def export(
        self,
        branch: str | None = None,
        namespaces: list[str] | None = None,
        mode: SchemaExportMode = SchemaExportMode.BRIEF,
    ) -> SchemaExportDocument:
        """Export the user-defined schema of a branch as one schema file, built by the server.

        Args:
            branch: Branch to export from. Defaults to default_branch.
            namespaces: Namespaces to export. If empty or None, the server exports all user-defined namespaces.
            mode: BRIEF leaves out the values Infrahub derives when the file is loaded; FULL writes every value.

        Returns:
            The server's document, holding only the fields the server returned.

        Raises:
            BranchNotFoundError: When the branch does not exist on the server.
            VersionNotSupportedError: When the server is older than the first release with the export endpoint.
            SchemaNamespaceNotFoundError: When a namespace does not exist on the branch or cannot be exported.
            URLNotFoundError: When the server returns a 404 that does not name a namespace.
            ApiError: When the server returns any other error, with the messages the server returned.
            JsonDecodeError: When the server returns a body that is not JSON.
            InvalidResponseError: When the document holds a value this SDK version cannot read.

        """
        branch = branch or self.client.default_branch
        response = await self.client._get(url=self._export_url(branch=branch, namespaces=namespaces, mode=mode))
        _, document = self._parse_export_response(response=response, branch=branch)
        return document

    async def _export_payload(
        self,
        branch: str | None = None,
        namespaces: list[str] | None = None,
        mode: SchemaExportMode = SchemaExportMode.BRIEF,
    ) -> dict[str, Any]:
        """Export the user-defined schema of a branch and return the server's document with every field it holds."""
        branch = branch or self.client.default_branch
        response = await self.client._get(url=self._export_url(branch=branch, namespaces=namespaces, mode=mode))
        payload, _ = self._parse_export_response(response=response, branch=branch)
        return payload

    async def get_graphql_schema(self, branch: str | None = None) -> str:
        """Get the GraphQL schema as a string.

        Args:
            branch: The branch to get the schema for. Defaults to default_branch.

        Returns:
            The GraphQL schema as a string.

        Raises:
            ValueError: If the server returns a non-200 response when fetching the schema.

        """
        branch = branch or self.client.default_branch
        url = f"{self.client.address}/schema.graphql?branch={branch}"

        response = await self.client._get(url=url)

        if response.status_code != 200:
            raise ValueError(f"Failed to fetch GraphQL schema: HTTP {response.status_code} - {response.text}")

        return response.text

    async def _fetch(self, branch: str, namespaces: list[str] | None = None) -> BranchSchema:
        url_parts = [("branch", branch)]
        if namespaces:
            url_parts.extend([("namespaces", ns) for ns in namespaces])
        query_params = urlencode(url_parts)
        url = f"{self.client.address}/api/schema?{query_params}"

        response = await self.client._get(url=url)

        data = self._parse_schema_response(response=response, branch=branch)

        return BranchSchema.from_api_response(data=data)


class InfrahubSchemaSync(InfrahubSchemaBase):
    client: InfrahubClientSync

    def all(
        self,
        branch: str | None = None,
        refresh: bool = False,
        namespaces: list[str] | None = None,
        schema_hash: str | None = None,
    ) -> MutableMapping[str, MainSchemaTypesAPI]:
        """Retrieve the entire schema for a given branch.

        if present in cache, the schema will be served from the cache, unless refresh is set to True
        if the schema is not present in the cache, it will be fetched automatically from the server

        Args:
            branch (str, optional): Name of the branch to query. Defaults to default_branch.
            refresh (bool, optional): Force a refresh of the schema. Defaults to False.
            schema_hash (str, optional): Only refresh if the current schema doesn't match this hash.

        Returns:
            dict[str, MainSchemaTypes]: Dictionary of all schema organized by kind

        """
        branch = branch or self.client.default_branch
        if refresh and branch in self.cache and schema_hash and self.cache[branch].hash == schema_hash:
            refresh = False

        if refresh or branch not in self.cache:
            self.cache[branch] = self._fetch(branch=branch, namespaces=namespaces)

        return self.cache[branch].nodes

    def get(
        self,
        kind: type[SchemaType | SchemaTypeSync] | str,
        branch: str | None = None,
        refresh: bool = False,
        timeout: int | None = None,
    ) -> MainSchemaTypesAPI:
        """Retrieve a specific schema object from the server.

        Args:
            kind: The kind of schema object to retrieve.
            branch: The branch to retrieve the schema from.
            refresh: Whether to refresh the schema.
            timeout: Overrides default timeout used when querying the GraphQL API. Specified in seconds (deprecated).

        Returns:
            MainSchemaTypes: The schema object.

        Raises:
            SchemaNotFoundError: If the requested schema kind is not present on the branch.

        """
        branch = branch or self.client.default_branch

        kind_str = self._get_schema_name(schema=kind)

        if timeout:
            self._deprecated_schema_timeout()

        if refresh:
            self.cache[branch] = self._fetch(branch=branch)

        if branch in self.cache and kind_str in self.cache[branch].nodes:
            return self.cache[branch].nodes[kind_str]

        # Fetching the latest schema from the server if we didn't fetch it earlier
        #   because we coulnd't find the object on the local cache
        if not refresh:
            self.cache[branch] = self._fetch(branch=branch)

        if branch in self.cache and kind_str in self.cache[branch].nodes:
            return self.cache[branch].nodes[kind_str]

        raise SchemaNotFoundError(identifier=kind_str)

    def _get_kind_and_attribute_schema(
        self, kind: str | InfrahubNodeTypes, attribute: str, branch: str | None = None
    ) -> tuple[str, AttributeSchemaAPI]:
        node_kind: str = kind._schema.kind if not isinstance(kind, str) else kind
        node_schema = self.client.schema.get(kind=node_kind, branch=branch)
        schema_attr = node_schema.get_attribute(name=attribute)

        if schema_attr is None:
            raise ValueError(f"Unable to find attribute {attribute}")

        return node_kind, schema_attr

    def _mutate_enum_attribute(
        self,
        mutation: EnumMutation,
        kind: str | InfrahubNodeTypes,
        attribute: str,
        option: str | int,
        branch: str | None = None,
    ) -> None:
        node_kind, schema_attr = self._get_kind_and_attribute_schema(kind=kind, attribute=attribute, branch=branch)

        if schema_attr.enum is None:
            raise ValueError(f"Attribute '{schema_attr.name}' is not of kind Enum")

        input_data = {"data": {"kind": node_kind, "attribute": schema_attr.name, "enum": option}}

        query = Mutation(mutation=mutation.value, input_data=input_data, query={"ok": None})
        self.client.execute_graphql(
            query=query.render(),
            branch_name=branch,
            tracker=f"mutation-{mutation.name}-add",
            timeout=max(60, self.client.default_timeout),
        )

    def add_enum_option(
        self, kind: str | InfrahubNodeTypes, attribute: str, option: str | int, branch: str | None = None
    ) -> None:
        self._mutate_enum_attribute(
            mutation=EnumMutation.add, kind=kind, attribute=attribute, option=option, branch=branch
        )

    def remove_enum_option(
        self, kind: str | InfrahubNodeTypes, attribute: str, option: str | int, branch: str | None = None
    ) -> None:
        self._mutate_enum_attribute(
            mutation=EnumMutation.remove, kind=kind, attribute=attribute, option=option, branch=branch
        )

    def _mutate_dropdown_attribute(
        self,
        mutation: DropdownMutation,
        kind: str | InfrahubNodeTypes,
        attribute: str,
        option: str,
        branch: str | None = None,
        dropdown_optional_args: DropdownMutationOptionalArgs | None = None,
    ) -> None:
        dropdown_optional_args = dropdown_optional_args or DropdownMutationOptionalArgs(
            color="", description="", label=""
        )
        node_kind, schema_attr = self._get_kind_and_attribute_schema(kind=kind, attribute=attribute, branch=branch)

        if schema_attr.kind != "Dropdown":
            raise ValueError(f"Attribute '{schema_attr.name}' is not of kind Dropdown")

        input_data: dict[str, dict[str, Any]] = {
            "data": {
                "kind": node_kind,
                "attribute": schema_attr.name,
                "dropdown": option,
            }
        }

        if mutation == DropdownMutation.add:
            input_data["data"].update(dropdown_optional_args)

        query = Mutation(mutation=mutation.value, input_data=input_data, query={"ok": None})
        self.client.execute_graphql(
            query=query.render(),
            branch_name=branch,
            tracker=f"mutation-{mutation.name}-remove",
            timeout=max(60, self.client.default_timeout),
        )

    def remove_dropdown_option(
        self, kind: str | InfrahubNodeTypes, attribute: str, option: str, branch: str | None = None
    ) -> None:
        self._mutate_dropdown_attribute(
            mutation=DropdownMutation.remove, kind=kind, attribute=attribute, option=option, branch=branch
        )

    def add_dropdown_option(
        self,
        kind: str | InfrahubNodeTypes,
        attribute: str,
        option: str,
        color: str | None = "",
        description: str | None = "",
        label: str | None = "",
        branch: str | None = None,
    ) -> None:
        dropdown_optional_args = DropdownMutationOptionalArgs(color=color, description=description, label=label)
        self._mutate_dropdown_attribute(
            mutation=DropdownMutation.add,
            kind=kind,
            attribute=attribute,
            option=option,
            branch=branch,
            dropdown_optional_args=dropdown_optional_args,
        )

    def fetch(
        self, branch: str, namespaces: list[str] | None = None, timeout: int | None = None, populate_cache: bool = True
    ) -> MutableMapping[str, MainSchemaTypesAPI]:
        """Fetch the schema from the server for a given branch.

        Args:
            branch: Name of the branch to fetch the schema for.
            timeout: Overrides default timeout used when querying the GraphQL API. Specified in seconds (deprecated).
            populate_cache: Whether to populate the cache with the fetched schema. Defaults to True.

        Returns:
            dict[str, MainSchemaTypes]: Dictionary of all schema organized by kind

        """
        if timeout:
            self._deprecated_schema_timeout()

        branch_schema = self._fetch(branch=branch, namespaces=namespaces)

        if populate_cache:
            self.cache[branch] = branch_schema

        return branch_schema.nodes

    def export(
        self,
        branch: str | None = None,
        namespaces: list[str] | None = None,
        mode: SchemaExportMode = SchemaExportMode.BRIEF,
    ) -> SchemaExportDocument:
        """Export the user-defined schema of a branch as one schema file, built by the server.

        Args:
            branch: Branch to export from. Defaults to default_branch.
            namespaces: Namespaces to export. If empty or None, the server exports all user-defined namespaces.
            mode: BRIEF leaves out the values Infrahub derives when the file is loaded; FULL writes every value.

        Returns:
            The server's document, holding only the fields the server returned.

        Raises:
            BranchNotFoundError: When the branch does not exist on the server.
            VersionNotSupportedError: When the server is older than the first release with the export endpoint.
            SchemaNamespaceNotFoundError: When a namespace does not exist on the branch or cannot be exported.
            URLNotFoundError: When the server returns a 404 that does not name a namespace.
            ApiError: When the server returns any other error, with the messages the server returned.
            JsonDecodeError: When the server returns a body that is not JSON.
            InvalidResponseError: When the document holds a value this SDK version cannot read.

        """
        branch = branch or self.client.default_branch
        response = self.client._get(url=self._export_url(branch=branch, namespaces=namespaces, mode=mode))
        _, document = self._parse_export_response(response=response, branch=branch)
        return document

    def _export_payload(
        self,
        branch: str | None = None,
        namespaces: list[str] | None = None,
        mode: SchemaExportMode = SchemaExportMode.BRIEF,
    ) -> dict[str, Any]:
        """Export the user-defined schema of a branch and return the server's document with every field it holds."""
        branch = branch or self.client.default_branch
        response = self.client._get(url=self._export_url(branch=branch, namespaces=namespaces, mode=mode))
        payload, _ = self._parse_export_response(response=response, branch=branch)
        return payload

    def get_graphql_schema(self, branch: str | None = None) -> str:
        """Get the GraphQL schema as a string.

        Args:
            branch: The branch to get the schema for. Defaults to default_branch.

        Returns:
            The GraphQL schema as a string.

        Raises:
            ValueError: If the server returns a non-200 response when fetching the schema.

        """
        branch = branch or self.client.default_branch
        url = f"{self.client.address}/schema.graphql?branch={branch}"

        response = self.client._get(url=url)

        if response.status_code != 200:
            raise ValueError(f"Failed to fetch GraphQL schema: HTTP {response.status_code} - {response.text}")

        return response.text

    def _fetch(self, branch: str, namespaces: list[str] | None = None) -> BranchSchema:
        url_parts = [("branch", branch)]
        if namespaces:
            url_parts.extend([("namespaces", ns) for ns in namespaces])
        query_params = urlencode(url_parts)
        url = f"{self.client.address}/api/schema?{query_params}"
        response = self.client._get(url=url)

        data = self._parse_schema_response(response=response, branch=branch)

        return BranchSchema.from_api_response(data=data)

    def load(
        self,
        schemas: list[dict],
        branch: str | None = None,
        wait_until_converged: bool = False,
        force: bool = False,
    ) -> SchemaLoadResponse:
        """Load schemas into a branch.

        Args:
            schemas: the schema documents to load.
            branch: the branch to load them into, the default branch when not set.
            wait_until_converged: wait until every worker uses the new schema.
            force: load the schemas even when a schema change is staged on the branch.
        """
        branch = branch or self.client.default_branch
        url = self._load_url(branch=branch, force=force)
        response = self.client._post(
            url=url,
            timeout=max(SCHEMA_REQUEST_MIN_TIMEOUT_SECONDS, self.client.default_timeout),
            payload={"schemas": schemas},
        )

        if wait_until_converged:
            self.wait_until_converged(branch=branch)

        return self._validate_load_schema_response(response=response)

    def stage(self, schemas: list[dict], branch: str | None = None) -> SchemaStageResponse:
        """Stage schemas on a branch, without changing its schema or its data.

        Infrahub stores the change and calculates its impact. A schema change already staged on the branch is
        replaced, unless the schemas change nothing.

        Args:
            branch: the branch to stage them on, the default branch when not set.

        Returns:
            The staged schema change. When Infrahub refuses the schemas, only `errors` is set.

        Raises:
            VersionNotSupportedError: When the server is older than the first release that can stage a schema change.

        """
        branch = branch or self.client.default_branch
        response = self.client._post(
            url=self._stage_url(branch=branch),
            timeout=max(SCHEMA_REQUEST_MIN_TIMEOUT_SECONDS, self.client.default_timeout),
            payload={"schemas": schemas},
        )
        return self._parse_stage_response(response=response)

    def wait_until_converged(self, branch: str | None = None) -> None:
        """Wait until the schema has converged on the selected branch or the timeout has been reached."""
        waited = 0
        while True:
            if self.in_sync(branch=branch):
                self.client.log.info(f"Schema successfully converged after {waited} seconds")
                return

            if waited >= self.client.config.schema_converge_timeout:
                self.client.log.warning(f"Schema not converged after {waited} seconds, proceeding regardless")
                return

            waited += 1
            sleep(1)

    def in_sync(self, branch: str | None = None) -> bool:
        """Indicate if the schema is in sync across all workers for the provided branch."""
        response = self.client.execute_graphql(query=SCHEMA_HASH_SYNC_STATUS, branch_name=branch)
        return response["InfrahubStatus"]["summary"]["schema_hash_synced"]

    def check(self, schemas: list[dict], branch: str | None = None) -> tuple[bool, dict | None]:
        branch = branch or self.client.default_branch
        url = f"{self.client.address}/api/schema/check?branch={branch}"
        response = self.client._post(
            url=url,
            timeout=max(SCHEMA_REQUEST_MIN_TIMEOUT_SECONDS, self.client.default_timeout),
            payload={"schemas": schemas},
        )

        if response.status_code == httpx.codes.ACCEPTED:
            return True, response.json()

        if response.status_code == httpx.codes.UNPROCESSABLE_ENTITY:
            return False, response.json()

        response.raise_for_status()
        return False, None


class SchemaLoadResponse(BaseModel):
    hash: str = Field(default="", description="The new hash for the entire schema")
    previous_hash: str = Field(default="", description="The previous hash for the entire schema")
    errors: dict = Field(default_factory=dict, description="Errors reported by the server")
    warnings: list[SchemaWarning] = Field(default_factory=list, description="Warnings reported by the server")

    @property
    def schema_updated(self) -> bool:
        return bool(self.hash and self.previous_hash and self.hash != self.previous_hash)


class SchemaDiff(BaseModel):
    added: dict[str, SchemaDiff | None] = Field(default_factory=dict, description="What the change adds, by name")
    changed: dict[str, SchemaDiff | None] = Field(default_factory=dict, description="What the change edits, by name")
    removed: dict[str, SchemaDiff | None] = Field(default_factory=dict, description="What the change removes, by name")


class SchemaStageResponse(BaseModel):
    schema_change_id: str | None = Field(
        default=None, description="The ID of the staged schema change; empty when the schemas change nothing"
    )
    task_id: str | None = Field(
        default=None,
        description=(
            "The ID of the task that calculates the impact; empty when the schemas change nothing, and when Infrahub "
            "staged the change but could not start the calculation"
        ),
    )
    diff: SchemaDiff = Field(default_factory=SchemaDiff, description="What the schemas change on the branch")
    warnings: list[SchemaWarning] = Field(default_factory=list, description="Warnings reported by the server")
    errors: dict[str, Any] = Field(default_factory=dict, description="Errors reported by the server")

    @property
    def is_schema_staged(self) -> bool:
        return self.schema_change_id is not None
