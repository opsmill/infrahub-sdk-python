from __future__ import annotations

import contextlib
from enum import Enum
from typing import TYPE_CHECKING, Any, TypeGuard

from pydantic import BaseModel, Field
from pydantic import ValidationError as PydanticValidationError

from ..exceptions import ObjectValidationError, ValidationError
from ..node.inline_peers import peers_are_inline_input
from ..schema import (
    GenericSchemaAPI,
    NodeSchemaAPI,
    ProfileSchemaAPI,
    RelationshipCardinality,
    RelationshipKind,
    RelationshipSchemaAPI,
    TemplateSchemaAPI,
)
from ..utils import is_valid_uuid
from ..yaml import InfrahubFile, InfrahubFileKind
from .models import InfrahubObjectParameters
from .processors.factory import DataProcessorFactory

if TYPE_CHECKING:
    from ..client import InfrahubClient
    from ..node import InfrahubNode
    from ..schema import MainSchemaTypesAPI


def validate_list_of_scalars(value: list[Any]) -> bool:
    return all(isinstance(item, (str, int, float, bool)) for item in value)


def is_hfid_reference_dict(value: Any) -> TypeGuard[dict[str, Any]]:
    return isinstance(value, dict) and ("hfid" in value or "kind" in value) and "data" not in value


def validate_list_of_hfids(value: list[Any]) -> bool:
    return all(isinstance(item, (str, list)) or is_hfid_reference_dict(item) for item in value)


def validate_list_of_data_dicts(value: list[Any]) -> bool:
    return all(isinstance(item, dict) and "data" in item for item in value)


def validate_list_of_objects(value: list[Any]) -> bool:
    return all(isinstance(item, dict) for item in value)


def normalize_hfid_reference(value: str | list[str]) -> str | list[str]:
    """Normalize a reference value to HFID format.

    Only call this function when the peer schema has human_friendly_id defined.

    Args:
        value: Either a string (ID or single-component HFID) or a list of strings (multi-component HFID).

    Returns:
        - If value is already a list: returns it unchanged as list[str]
        - If value is a valid UUID string: returns it unchanged as str (will be treated as an ID)
        - If value is a non-UUID string: wraps it in a list as list[str] (single-component HFID)

    """
    if isinstance(value, list):
        return value
    if is_valid_uuid(value):
        return value
    return [value]


def normalize_kind_hfid_reference(value: dict[str, Any]) -> dict[str, Any]:
    """Normalize a ``{"kind": ..., "hfid": ...}`` reference so that ``hfid`` is always a list."""
    hfid = value["hfid"]
    return {"hfid": hfid if isinstance(hfid, list) else [hfid], "kind": value["kind"]}


NODE_METADATA_KEY = "node_metadata"
NODE_METADATA_KEYS = ("owners", "sources", "target_owners", "target_sources")
TARGET_METADATA_KEYS = ("target_owners", "target_sources")
OWNERS_KEY = "owners"
SOURCES_KEY = "sources"
PLAIN_NAME_KIND = "CoreAccountGroup"
ATTRIBUTE_VALUE_KEYS = {"value", "from_pool"}


def is_metadata_node_reference(value: Any) -> bool:
    """Return whether ``value`` is an owner or a source: a name, or a ``{"kind": ..., "hfid": ...}`` reference."""
    if isinstance(value, str):
        return bool(value)
    if not isinstance(value, dict) or set(value) != {"kind", "hfid"}:
        return False
    hfid = value["hfid"]
    parts = hfid if isinstance(hfid, list) else [hfid]
    return bool(parts) and all(isinstance(part, str) and part for part in [value["kind"], *parts])


def validate_metadata_nodes(value: Any, position: list[int | str], key: str) -> list[ObjectValidationError]:
    """Check a list of owners or sources. ``None`` is valid: it gives inherit for owners, and no sources."""
    if value is None:
        return []
    if not isinstance(value, list):
        return [ObjectValidationError(position=position, message=f"{key} must be a list or null")]
    return [
        ObjectValidationError(
            position=[*position, idx + 1],
            message="an owner or a source must be a name or a dict with only kind and hfid",
        )
        for idx, item in enumerate(value)
        if not is_metadata_node_reference(item)
    ]


def normalize_metadata_nodes(value: list[Any] | None) -> list[dict[str, Any]] | None:
    """Convert owners or sources to the form of the mutation input. A plain name is an account group."""
    if value is None:
        return None
    return [
        {"hfid": [item], "kind": PLAIN_NAME_KIND} if isinstance(item, str) else normalize_kind_hfid_reference(item)
        for item in value
    ]


def gives_owners_to_nodes(schema: MainSchemaTypesAPI) -> bool:
    return isinstance(schema, (ProfileSchemaAPI, TemplateSchemaAPI))


def field_metadata_keys(schema: MainSchemaTypesAPI) -> set[str]:
    """Return the keys of a field that give its owners, and on a profile or an object template, its sources."""
    return {OWNERS_KEY, SOURCES_KEY} if gives_owners_to_nodes(schema) else {OWNERS_KEY}


def has_field_metadata(schema: MainSchemaTypesAPI, name: str, value: Any) -> bool:
    """Return whether the value of an attribute or a relationship gives the owners or the sources of that field."""
    keys = field_metadata_keys(schema)
    if not isinstance(value, dict) or not keys & set(value):
        return False
    if name in schema.relationship_names:
        return True
    # Without `value`, a dict is the value of a JSON attribute, not its owners.
    return name in schema.attribute_names and ("value" in value or schema.get_attribute(name).kind != "JSON")


def has_misplaced_sources(schema: MainSchemaTypesAPI, name: str, value: Any) -> bool:
    """Return whether a field gives `sources` without a value or peers, on a kind that takes no sources on a field."""
    if gives_owners_to_nodes(schema) or not isinstance(value, dict) or SOURCES_KEY not in value:
        return False
    if not set(value) <= {OWNERS_KEY, SOURCES_KEY}:
        return False
    if name in schema.relationship_names:
        return True
    # A dict without `value` is the value of a JSON attribute, so `sources` is a key of that value.
    return name in schema.attribute_names and schema.get_attribute(name).kind != "JSON"


def gives_field(schema: MainSchemaTypesAPI, name: str, data: dict[str, Any]) -> bool:
    """Return whether the data gives a field. An attribute given only its owners or its sources has no value."""
    if name not in data:
        return False
    is_metadata_only = (
        name in schema.attribute_names
        and has_field_metadata(schema=schema, name=name, value=data[name])
        and set(data[name]) <= field_metadata_keys(schema)
    )
    return not is_metadata_only


def validate_field_metadata(
    schema: MainSchemaTypesAPI, name: str, value: Any, position: list[int | str]
) -> tuple[list[ObjectValidationError], bool]:
    """Check the owners and the sources of a field.

    Returns:
        The errors, and whether the field needs no other check: it gives only owners or sources, or is refused.

    """
    if has_misplaced_sources(schema=schema, name=name, value=value):
        message = f"{SOURCES_KEY} is valid only on a profile or an object template"
        return [ObjectValidationError(position=position, message=message)], True
    if not has_field_metadata(schema=schema, name=name, value=value):
        return [], False

    field_schema = schema.get_attribute(name) if name in schema.attribute_names else schema.get_relationship(name)
    if field_schema.read_only:
        given_keys = " and ".join(sorted(field_metadata_keys(schema) & set(value)))
        message = f"{given_keys} cannot be set on {name}, which is read-only"
        return [ObjectValidationError(position=position, message=message)], True

    errors: list[ObjectValidationError] = []
    given = sorted(field_metadata_keys(schema) & set(value))
    for given_key in given:
        errors.extend(validate_metadata_nodes(value[given_key], position=[*position, given_key], key=given_key))
    other_keys = set(value) - set(given)
    if name in schema.relationship_names:
        if other_keys:
            message = f"{' and '.join(given)} cannot be next to the peers of a relationship"
            errors.append(ObjectValidationError(position=position, message=message))
        return errors, True
    if other_keys and not other_keys & ATTRIBUTE_VALUE_KEYS:
        message = f"{' and '.join(given)} next to {', '.join(sorted(other_keys))} needs value or from_pool"
        errors.append(ObjectValidationError(position=position, message=message))
    return errors, False


def split_field_metadata(
    schema: MainSchemaTypesAPI, data: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]] | None], dict[str, list[dict[str, Any]] | None]]:
    """Separate the owners and the sources of the fields from the data.

    A field that gives only owners or sources has no value left.
    """
    keys = field_metadata_keys(schema)
    fields: dict[str, Any] = {}
    field_owners: dict[str, list[dict[str, Any]] | None] = {}
    field_sources: dict[str, list[dict[str, Any]] | None] = {}
    for key, value in data.items():
        if not has_field_metadata(schema=schema, name=key, value=value):
            fields[key] = value
            continue
        if OWNERS_KEY in value:
            field_owners[key] = normalize_metadata_nodes(value[OWNERS_KEY])
        if SOURCES_KEY in keys and SOURCES_KEY in value:
            field_sources[key] = normalize_metadata_nodes(value[SOURCES_KEY])
        if rest := {k: v for k, v in value.items() if k not in keys}:
            fields[key] = rest
    return fields, field_owners, field_sources


def validate_node_metadata(
    schema: MainSchemaTypesAPI, value: Any, position: list[int | str]
) -> list[ObjectValidationError]:
    if not isinstance(value, dict):
        return [ObjectValidationError(position=position, message=f"{NODE_METADATA_KEY} must be a dict")]

    errors: list[ObjectValidationError] = []
    for key, nodes in value.items():
        if key not in NODE_METADATA_KEYS:
            message = (
                f"{key} is not a valid key of {NODE_METADATA_KEY}, use owners, sources, target_owners or target_sources"
            )
            errors.append(ObjectValidationError(position=[*position, key], message=message))
        elif key in TARGET_METADATA_KEYS and not gives_owners_to_nodes(schema):
            message = f"{key} is valid only on a profile or an object template"
            errors.append(ObjectValidationError(position=[*position, key], message=message))
        else:
            errors.extend(validate_metadata_nodes(nodes, position=[*position, key], key=key))
    return errors


def set_owners_input(
    node: InfrahubNode,
    schema: MainSchemaTypesAPI,
    value: dict[str, Any] | None,
    field_owners: dict[str, list[dict[str, Any]] | None],
    field_sources: dict[str, list[dict[str, Any]] | None],
) -> None:
    """Give the node the owners and the sources of the file, which its next mutation sends."""
    node_metadata: dict[str, Any] = {key: normalize_metadata_nodes(nodes) for key, nodes in (value or {}).items()}
    if not gives_owners_to_nodes(schema):
        for name, owners in field_owners.items():
            getattr(node, name).set_owners(owners)
    else:
        # On a profile or an object template, the owners and the sources of a field go to that field of its nodes.
        if field_owners:
            node_metadata["target_field_owners"] = [
                {"field": name, "owners": owners} for name, owners in field_owners.items()
            ]
        if field_sources:
            node_metadata["target_field_sources"] = [
                {"field": name, "sources": sources} for name, sources in field_sources.items()
            ]
    node._node_metadata_input = node_metadata


class RelationshipDataFormat(str, Enum):
    UNKNOWN = "unknown"

    ONE_REF = "one_ref"
    ONE_OBJ = "one_obj"

    MANY_OBJ_DICT_LIST = "many_obj_dict_list"
    MANY_OBJ_LIST_DICT = "many_obj_list_dict"
    MANY_REF = "many_ref_list"


class RelationshipInfo(BaseModel):
    name: str
    rel_schema: RelationshipSchemaAPI
    peer_kind: str
    peer_rel: RelationshipSchemaAPI | None = None
    reason_relationship_not_valid: str | None = None
    format: RelationshipDataFormat = RelationshipDataFormat.UNKNOWN
    peer_human_friendly_id: list[str] | None = None
    peer_is_generic_without_hfid: bool = False
    peer_has_default_filter: bool = False
    peer_used_by: list[str] = Field(default_factory=list)

    @property
    def peer_has_hfid(self) -> bool:
        """Indicate if the peer schema has a human-friendly ID defined."""
        return bool(self.peer_human_friendly_id)

    @property
    def is_bidirectional(self) -> bool:
        """Indicate if a relationship with the same identifier exists on the other side."""
        return bool(self.peer_rel)

    @property
    def is_mandatory(self) -> bool:
        if not self.peer_rel:
            return False
        # For hierarchical node, currently the relationship to the parent is always optional in the schema even if it's mandatory
        # In order to build the tree from top to bottom, we need to consider it as mandatory
        # While it should technically work bottom-up, it created some unexpected behavior while loading the menu
        if (
            self.peer_rel.cardinality == RelationshipCardinality.ONE
            and self.peer_rel.kind == RelationshipKind.HIERARCHY
        ):
            return True
        return not self.peer_rel.optional

    @property
    def is_valid(self) -> bool:
        return not self.reason_relationship_not_valid

    @property
    def is_reference(self) -> bool:
        return self.format in {RelationshipDataFormat.ONE_REF, RelationshipDataFormat.MANY_REF}

    @property
    def peers_are_inline_fields(self) -> bool:
        """Indicate whether the mutation takes the peers' fields, which this value declares as objects."""
        return peers_are_inline_input(self.rel_schema) and self.format in {
            RelationshipDataFormat.MANY_OBJ_DICT_LIST,
            RelationshipDataFormat.MANY_OBJ_LIST_DICT,
        }

    async def inline_peer_fields(
        self, value: Any, parameters: InfrahubObjectParameters | None = None
    ) -> list[dict[str, Any]]:
        """Return the fields of every peer, from either form that declares them as objects.

        A list under ``data`` goes through the processors the validation pass runs over it, so both
        passes read the same peers.
        """
        if self.format == RelationshipDataFormat.MANY_OBJ_DICT_LIST:
            return await DataProcessorFactory.process_data(
                kind=value.get("kind") or self.peer_kind,
                data=list(value["data"]),
                parameters=parameters or InfrahubObjectParameters(),
            )
        return [item["data"] for item in value]

    def get_context(self, value: Any) -> dict:
        """Return a dict to insert to the context if the relationship is mandatory."""
        if self.peer_rel and self.is_mandatory and self.peer_rel.cardinality == RelationshipCardinality.ONE:
            return {self.peer_rel.name: value}
        if self.peer_rel and self.is_mandatory and self.peer_rel.cardinality == RelationshipCardinality.MANY:
            return {self.peer_rel.name: [value]}
        return {}

    def find_matching_relationship(
        self, peer_schema: MainSchemaTypesAPI, force: bool = False
    ) -> RelationshipSchemaAPI | None:
        """Find the matching relationship on the other side of the relationship."""
        if self.peer_rel and not force:
            return self.peer_rel

        with contextlib.suppress(ValueError):
            self.peer_rel = peer_schema.get_matching_relationship(
                id=self.rel_schema.identifier or "", direction=self.rel_schema.direction
            )

        return self.peer_rel


async def get_relationship_info(
    client: InfrahubClient, schema: MainSchemaTypesAPI, name: str, value: Any, branch: str | None = None
) -> RelationshipInfo:
    """Get the relationship info for a given relationship name."""
    rel_schema = schema.get_relationship(name=name)

    info = RelationshipInfo(name=name, peer_kind=rel_schema.peer, rel_schema=rel_schema)

    if isinstance(value, dict) and "data" not in value and not is_hfid_reference_dict(value):
        info.reason_relationship_not_valid = f"Relationship {name} must be a dict with 'data'"
        return info

    if isinstance(value, dict) and "kind" in value:
        info.peer_kind = value["kind"]

    declared_peer_schema = await client.schema.get(kind=rel_schema.peer, branch=branch)
    if isinstance(declared_peer_schema, GenericSchemaAPI):
        info.peer_used_by = declared_peer_schema.used_by
        info.peer_is_generic_without_hfid = not declared_peer_schema.human_friendly_id
        info.peer_has_default_filter = bool(declared_peer_schema.default_filter)

    # A peer reference with a kind outside the peer's hierarchy is reported during validation, so its schema is not fetched.
    reference_outside_hierarchy = is_hfid_reference_dict(value) and info.peer_kind not in info.peer_used_by
    peer_schema = (
        declared_peer_schema
        if info.peer_kind == rel_schema.peer or reference_outside_hierarchy
        else await client.schema.get(kind=info.peer_kind, branch=branch)
    )
    info.peer_human_friendly_id = peer_schema.human_friendly_id

    with contextlib.suppress(ValueError):
        info.peer_rel = peer_schema.get_matching_relationship(
            id=rel_schema.identifier or "", direction=rel_schema.direction
        )

    if rel_schema.cardinality == RelationshipCardinality.ONE and isinstance(value, list):
        # validate the list is composed of string
        if validate_list_of_scalars(value):
            info.format = RelationshipDataFormat.ONE_REF
        else:
            info.reason_relationship_not_valid = "Too many objects provided for a relationship of cardinality one"

    elif rel_schema.cardinality == RelationshipCardinality.ONE and (
        isinstance(value, str) or is_hfid_reference_dict(value)
    ):
        info.format = RelationshipDataFormat.ONE_REF

    elif rel_schema.cardinality == RelationshipCardinality.ONE and isinstance(value, dict) and "data" in value:
        info.format = RelationshipDataFormat.ONE_OBJ

    elif (
        rel_schema.cardinality == RelationshipCardinality.MANY
        and isinstance(value, dict)
        and "data" in value
        and validate_list_of_objects(value["data"])
    ):
        # Initial format, we need to support it for backward compatibility for menu
        # it's helpful if there is only one type of object to manage
        info.format = RelationshipDataFormat.MANY_OBJ_DICT_LIST

    elif rel_schema.cardinality == RelationshipCardinality.MANY and isinstance(value, dict) and "data" not in value:
        info.reason_relationship_not_valid = "Invalid structure for a relationship of cardinality many,"
        " either provide a dict with data as a list or a list of objects"

    elif rel_schema.cardinality == RelationshipCardinality.MANY and isinstance(value, list):
        if validate_list_of_data_dicts(value):
            info.format = RelationshipDataFormat.MANY_OBJ_LIST_DICT
        elif validate_list_of_hfids(value):
            info.format = RelationshipDataFormat.MANY_REF
        else:
            info.reason_relationship_not_valid = "Invalid structure for a relationship of cardinality many,"
            " either provide a list of dict with data or a list of hfids"

    return info


class InfrahubObjectFileData(BaseModel):
    kind: str
    parameters: InfrahubObjectParameters = Field(default_factory=InfrahubObjectParameters)
    data: list[dict[str, Any]] = Field(default_factory=list)

    async def _get_processed_data(self, data: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Get data processed according to the strategy."""
        return await DataProcessorFactory.process_data(kind=self.kind, parameters=self.parameters, data=data)

    async def validate_format(self, client: InfrahubClient, branch: str | None = None) -> list[ObjectValidationError]:
        errors: list[ObjectValidationError] = []
        schema = await client.schema.get(kind=self.kind, branch=branch)

        processed_data = await self._get_processed_data(data=self.data)
        self.data = processed_data

        for idx, item in enumerate(processed_data):
            errors.extend(
                await self.validate_object(
                    client=client,
                    position=[idx + 1],
                    schema=schema,
                    data=item,
                    branch=branch,
                    default_schema_kind=self.kind,
                    parameters=self.parameters,
                )
            )
        return errors

    async def process(self, client: InfrahubClient, branch: str | None = None) -> None:
        schema = await client.schema.get(kind=self.kind, branch=branch)
        processed_data = await self._get_processed_data(data=self.data)

        for idx, item in enumerate(processed_data):
            await self.create_node(
                client=client,
                schema=schema,
                data=item,
                position=[idx + 1],
                branch=branch,
                default_schema_kind=self.kind,
                parameters=self.parameters,
            )

    @classmethod
    async def validate_object(
        cls,
        client: InfrahubClient,
        schema: MainSchemaTypesAPI,
        data: dict,
        position: list[int | str],
        context: dict | None = None,
        branch: str | None = None,
        default_schema_kind: str | None = None,
        parameters: InfrahubObjectParameters | None = None,
    ) -> list[ObjectValidationError]:
        parameters = parameters or InfrahubObjectParameters()
        errors: list[ObjectValidationError] = []
        context = context.copy() if context else {}

        # First validate if all mandatory fields are present
        # Skip mandatory check when an object_template or object_profile is specified, as the template/profile provides defaults;
        # we expect the API server to return a failure if the template/profile is not valid or doesn't provide all mandatory fields
        if "object_template" not in data and "object_profile" not in data:
            errors.extend(
                ObjectValidationError(position=[*position, element], message=f"{element} is mandatory")
                for element in schema.mandatory_input_names
                if not any([gives_field(schema=schema, name=element, data=data), element in context])
            )

        if NODE_METADATA_KEY in data:
            errors.extend(
                validate_node_metadata(
                    schema=schema, value=data[NODE_METADATA_KEY], position=[*position, NODE_METADATA_KEY]
                )
            )

        # Validate if all attributes are valid
        for key, value in data.items():
            if key == NODE_METADATA_KEY:
                continue

            metadata_errors, is_metadata_only = validate_field_metadata(
                schema=schema, name=key, value=value, position=[*position, key]
            )
            errors.extend(metadata_errors)
            if is_metadata_only:
                continue

            if key not in schema.attribute_names and key not in schema.relationship_names:
                errors.append(
                    ObjectValidationError(
                        position=[*position, key],
                        message=f"{key} is not a valid attribute or relationship for {schema.kind}",
                    )
                )

            if key in schema.attribute_names and not isinstance(value, (str, int, float, bool, list, dict)):
                errors.append(
                    ObjectValidationError(
                        position=[*position, key],
                        message=f"{key} must be a string, int, float, bool, list, or dict",
                    )
                )

            if key in schema.relationship_names:
                rel_info = await get_relationship_info(
                    client=client, schema=schema, name=key, value=value, branch=branch
                )
                if not rel_info.is_valid:
                    errors.append(
                        ObjectValidationError(
                            position=[*position, key],
                            message=rel_info.reason_relationship_not_valid or "Invalid relationship",
                        )
                    )

                errors.extend(
                    await cls.validate_related_nodes(
                        client=client,
                        position=[*position, key],
                        rel_info=rel_info,
                        data=value,
                        context=context,
                        branch=branch,
                        default_schema_kind=default_schema_kind,
                        parameters=parameters,
                    )
                )

        return errors

    @classmethod
    async def validate_related_nodes(
        cls,
        client: InfrahubClient,
        position: list[int | str],
        rel_info: RelationshipInfo,
        data: dict | list[dict],
        context: dict | None = None,
        branch: str | None = None,
        default_schema_kind: str | None = None,
        parameters: InfrahubObjectParameters | None = None,
    ) -> list[ObjectValidationError]:
        parameters = parameters or InfrahubObjectParameters()
        context = context.copy() if context else {}
        errors: list[ObjectValidationError] = []

        if rel_info.is_reference:
            references = (
                [([*position, idx + 1], item) for idx, item in enumerate(data)]
                if isinstance(data, list) and rel_info.format == RelationshipDataFormat.MANY_REF
                else [(position, data)]
            )
            for ref_position, reference in references:
                if is_hfid_reference_dict(reference):
                    errors.extend(
                        await cls._validate_kind_hfid_reference(client, rel_info, reference, ref_position, branch)
                    )
            return errors

        if isinstance(data, dict) and rel_info.format == RelationshipDataFormat.ONE_OBJ:
            peer_kind = data.get("kind") or rel_info.peer_kind
            peer_schema = await cls.get_peer_schema(
                client=client, peer_kind=peer_kind, branch=branch, default_schema_kind=default_schema_kind
            )

            rel_info.find_matching_relationship(peer_schema=peer_schema)
            context.update(rel_info.get_context(value="placeholder"))

            errors.extend(
                await cls.validate_object(
                    client=client,
                    position=position,
                    schema=peer_schema,
                    data=data["data"],
                    context=context,
                    branch=branch,
                    default_schema_kind=default_schema_kind,
                    parameters=parameters,
                )
            )
            return errors

        if isinstance(data, dict) and rel_info.format == RelationshipDataFormat.MANY_OBJ_DICT_LIST:
            peer_kind = data.get("kind") or rel_info.peer_kind
            peer_schema = await cls.get_peer_schema(
                client=client, peer_kind=peer_kind, branch=branch, default_schema_kind=default_schema_kind
            )

            rel_info.find_matching_relationship(peer_schema=peer_schema)
            context.update(rel_info.get_context(value="placeholder"))

            processed_data = await DataProcessorFactory.process_data(
                kind=peer_kind, data=data["data"], parameters=parameters
            )

            for idx, peer_data in enumerate(processed_data):
                context["list_index"] = idx
                errors.extend(
                    await cls.validate_object(
                        client=client,
                        position=[*position, idx + 1],
                        schema=peer_schema,
                        data=peer_data,
                        context=context,
                        branch=branch,
                        default_schema_kind=default_schema_kind,
                        parameters=parameters,
                    )
                )
            return errors

        if isinstance(data, list) and rel_info.format == RelationshipDataFormat.MANY_OBJ_LIST_DICT:
            for idx, item in enumerate(data):
                context["list_index"] = idx
                peer_kind = item.get("kind") or rel_info.peer_kind
                peer_schema = await cls.get_peer_schema(
                    client=client, peer_kind=peer_kind, branch=branch, default_schema_kind=default_schema_kind
                )

                rel_info.find_matching_relationship(peer_schema=peer_schema)
                context.update(rel_info.get_context(value="placeholder"))

                errors.extend(
                    await cls.validate_object(
                        client=client,
                        position=[*position, idx + 1],
                        schema=peer_schema,
                        data=item["data"],
                        context=context,
                        branch=branch,
                        default_schema_kind=default_schema_kind,
                        parameters=parameters,
                    )
                )
            return errors

        errors.append(
            ObjectValidationError(
                position=position,
                message=f"Relationship {rel_info.rel_schema.name} doesn't have the right format {rel_info.rel_schema.cardinality} / {type(data)}",
            )
        )
        return errors

    @classmethod
    async def _validate_kind_hfid_reference(
        cls,
        client: InfrahubClient,
        rel_info: RelationshipInfo,
        value: dict[str, Any],
        position: list[int | str],
        branch: str | None = None,
    ) -> list[ObjectValidationError]:
        """Check a ``{"kind": ..., "hfid": ...}`` peer reference against the schema, without querying nodes."""
        if set(value) != {"kind", "hfid"}:
            message = f"only `kind` and `hfid` are allowed in a peer reference, and both are required, got {', '.join(sorted(value))}"
            if "hfid" not in value:
                message += "; to create a new peer, put its attributes under `data:`"
            return [ObjectValidationError(position=position, message=message)]

        kind = value["kind"]
        peer = rel_info.rel_schema.peer
        if kind != peer and kind not in rel_info.peer_used_by:
            message = f"{kind} is not {peer} and does not inherit from it"
            return [ObjectValidationError(position=position, message=message)]

        hfid_paths = (await client.schema.get(kind=kind, branch=branch)).human_friendly_id
        if not hfid_paths:
            return [ObjectValidationError(position=position, message=f"{kind} has no human_friendly_id")]

        hfid = value["hfid"]
        hfid = [hfid] if isinstance(hfid, str) else hfid
        if not isinstance(hfid, list) or not all(isinstance(part, str) for part in hfid):
            return [ObjectValidationError(position=position, message="`hfid` must be a string or a list of strings")]
        if len(hfid) != len(hfid_paths):
            message = f"expected {len(hfid_paths)} values for {kind} ({', '.join(hfid_paths)}), got {len(hfid)}"
            return [ObjectValidationError(position=position, message=message)]

        return []

    @classmethod
    def enrich_node(cls, data: dict, context: dict) -> dict:  # noqa: ARG003
        return data

    @classmethod
    async def _clean_reference(
        cls,
        client: InfrahubClient,
        rel_info: RelationshipInfo,
        value: Any,
        position: list[int | str],
        branch: str | None = None,
    ) -> Any:
        """Convert one peer reference from an object file to the format used to create the node."""
        if is_hfid_reference_dict(value):
            return normalize_kind_hfid_reference(value)
        # A plain string for a generic with a default_filter is sent as an id, so the server looks it up with that filter.
        if rel_info.peer_is_generic_without_hfid and (
            isinstance(value, list)
            or (isinstance(value, str) and not is_valid_uuid(value) and not rel_info.peer_has_default_filter)
        ):
            return await cls._resolve_generic_hfid(client, rel_info, value, position, branch)
        return normalize_hfid_reference(value) if rel_info.peer_has_hfid else value

    @classmethod
    async def _resolve_generic_hfid(
        cls,
        client: InfrahubClient,
        rel_info: RelationshipInfo,
        hfid: str | list[str],
        position: list[int | str],
        branch: str | None = None,
    ) -> dict[str, str]:
        """Find the single node, among the kinds that inherit from the generic peer, that matches ``hfid``.

        Returns the node's id, so the server does not look the node up again.

        Raises:
            ObjectValidationError: When no node or more than one node matches ``hfid``.
        """
        hfid = hfid if isinstance(hfid, list) else [hfid]
        candidates = []
        for kind in rel_info.peer_used_by:
            kind_schema = await client.schema.get(kind=kind, branch=branch)
            # Profile and template kinds are in a generic's used_by, but client.get cannot look them up by HFID.
            if (
                isinstance(kind_schema, NodeSchemaAPI)
                and kind_schema.human_friendly_id
                and len(kind_schema.human_friendly_id) == len(hfid)
            ):
                candidates.append(kind)

        # One query per candidate kind; a (kind, hfid) cache could reduce this for large files.
        matches = [
            node
            for kind in candidates
            if (node := await client.get(kind=kind, hfid=hfid, branch=branch, raise_when_missing=False)) is not None
        ]

        if not matches:
            searched = (
                f" among {', '.join(candidates)}"
                if candidates
                else f"; no kind that inherits from it has an HFID with {len(hfid)} values"
            )
            raise ObjectValidationError(
                position=position,
                message=f"no {rel_info.rel_schema.peer} with HFID {hfid}{searched}",
            )
        if len(matches) > 1:
            raise ObjectValidationError(
                position=position,
                message=f"HFID {hfid} matches {', '.join(node.get_kind() for node in matches)}; add `kind:` to the reference",
            )
        return {"id": matches[0].id}

    @classmethod
    async def create_node(
        cls,
        client: InfrahubClient,
        schema: MainSchemaTypesAPI,
        data: dict,
        position: list[int | str],
        context: dict | None = None,
        branch: str | None = None,
        default_schema_kind: str | None = None,
        parameters: InfrahubObjectParameters | None = None,
    ) -> InfrahubNode:
        parameters = parameters or InfrahubObjectParameters()
        context = context.copy() if context else {}

        errors = await cls.validate_object(
            client=client,
            position=position,
            schema=schema,
            data=data,
            context=context,
            branch=branch,
            default_schema_kind=default_schema_kind,
            parameters=parameters,
        )
        if errors:
            messages = [str(error) for error in errors]
            raise ObjectValidationError(position=position, message="Object is not valid - " + ", ".join(messages))

        clean_data: dict[str, Any] = {}
        fields, field_owners, field_sources = split_field_metadata(schema=schema, data=data)

        # List of relationships that need to be processed after the current object has been created
        remaining_rels = []
        rels_info: dict[str, RelationshipInfo] = {}

        for key, value in fields.items():
            if key in schema.attribute_names:
                clean_data[key] = value
                continue

            if key in schema.relationship_names:
                rel_info = await get_relationship_info(
                    client=client, schema=schema, name=key, value=value, branch=branch
                )
                rels_info[key] = rel_info

                if not rel_info.is_valid:
                    client.log.info(rel_info.reason_relationship_not_valid)
                    continue

                # We need to determine if the related object depend on this object or if this is the other way around.
                #  - if the relationship is bidirectional and is mandatory on the other side, then we need to create this object First
                #  - if the relationship is bidirectional and is not mandatory on the other side, then we need should create the related object First
                #  - if the relationship is not bidirectional, then we need to create the related object First
                if rel_info.format == RelationshipDataFormat.MANY_REF and isinstance(value, list):
                    # Cardinality-many reference: normalize HFIDs, and resolve HFID-only references to a generic peer
                    clean_data[key] = [
                        await cls._clean_reference(client, rel_info, item, [*position, key, idx + 1], branch)
                        for idx, item in enumerate(value)
                    ]
                elif rel_info.format == RelationshipDataFormat.ONE_REF:
                    clean_data[key] = await cls._clean_reference(client, rel_info, value, [*position, key], branch)
                elif rel_info.peers_are_inline_fields:
                    # Infrahub refuses these peers when they are created afterwards as nodes of
                    # their own, against the ones the object already holds.
                    clean_data[key] = await rel_info.inline_peer_fields(
                        value,
                        # The validation pass falls back to the file's parameters, so this one must too.
                        parameters=InfrahubObjectParameters(**value["parameters"])
                        if isinstance(value, dict) and "parameters" in value
                        else parameters,
                    )
                elif not rel_info.is_reference and rel_info.is_bidirectional and rel_info.is_mandatory:
                    remaining_rels.append(key)
                elif not rel_info.is_reference and not rel_info.is_mandatory:
                    if rel_info.format == RelationshipDataFormat.ONE_OBJ:
                        nodes = await cls.create_related_nodes(
                            client=client,
                            position=position,
                            rel_info=rel_info,
                            data=value,
                            branch=branch,
                            default_schema_kind=default_schema_kind,
                        )
                        clean_data[key] = nodes[0]

                    else:
                        nodes = await cls.create_related_nodes(
                            client=client,
                            position=position,
                            rel_info=rel_info,
                            data=value,
                            branch=branch,
                            default_schema_kind=default_schema_kind,
                            parameters=InfrahubObjectParameters(**value.get("parameters"))
                            if "parameters" in value
                            else None,
                        )
                        clean_data[key] = nodes

                else:
                    raise ValueError(f"Situation unaccounted for: {rel_info}")

        if context:
            clean_context = {
                ckey: cvalue
                for ckey, cvalue in context.items()
                if ckey in schema.relationship_names + schema.attribute_names
            }
            clean_data.update(clean_context)

        clean_data = cls.enrich_node(data=clean_data, context=context or {})

        node = await client.create(kind=schema.kind, branch=branch, data=clean_data)
        set_owners_input(
            node=node,
            schema=schema,
            value=data.get(NODE_METADATA_KEY),
            field_owners=field_owners,
            field_sources=field_sources,
        )
        await node.save(allow_upsert=True)

        display_label = node.get_human_friendly_id_as_string() or f"{node.get_kind()} : {node.id}"
        client.log.info(f"Created node: {display_label}")

        for rel in remaining_rels:
            context = {}

            # If there is a peer relationship, we add the node id to the context
            rel_info = rels_info[rel]
            context.update(rel_info.get_context(value=node.id))

            await cls.create_related_nodes(
                client=client,
                parent_node=node,
                rel_info=rel_info,
                position=position,
                data=data[rel],
                context=context,
                branch=branch,
                default_schema_kind=default_schema_kind,
                parameters=InfrahubObjectParameters(**data[rel].get("parameters"))
                if "parameters" in data[rel]
                else None,
            )

        return node

    @classmethod
    async def create_related_nodes(
        cls,
        client: InfrahubClient,
        rel_info: RelationshipInfo,
        position: list[int | str],
        data: dict | list[dict],
        parent_node: InfrahubNode | None = None,
        context: dict | None = None,
        branch: str | None = None,
        default_schema_kind: str | None = None,
        parameters: InfrahubObjectParameters | None = None,
    ) -> list[InfrahubNode]:
        parameters = parameters or InfrahubObjectParameters()
        nodes: list[InfrahubNode] = []
        context = context.copy() if context else {}

        if isinstance(data, dict) and rel_info.format == RelationshipDataFormat.ONE_OBJ:
            peer_kind = data.get("kind") or rel_info.peer_kind
            peer_schema = await client.schema.get(kind=peer_kind, branch=branch)

            if parent_node:
                rel_info.find_matching_relationship(peer_schema=peer_schema)
                context.update(rel_info.get_context(value=parent_node.id))

            new_node = await cls.create_node(
                client=client,
                schema=peer_schema,
                position=position,
                data=data["data"],
                context=context,
                branch=branch,
                default_schema_kind=default_schema_kind,
                parameters=parameters,
            )
            return [new_node]

        if isinstance(data, dict) and rel_info.format == RelationshipDataFormat.MANY_OBJ_DICT_LIST:
            peer_kind = data.get("kind") or rel_info.peer_kind
            peer_schema = await cls.get_peer_schema(
                client=client, peer_kind=peer_kind, branch=branch, default_schema_kind=default_schema_kind
            )

            if parent_node:
                rel_info.find_matching_relationship(peer_schema=peer_schema)
                context.update(rel_info.get_context(value=parent_node.id))

            expanded_data = await DataProcessorFactory.process_data(
                kind=peer_kind, data=data["data"], parameters=parameters
            )

            for idx, peer_data in enumerate(expanded_data):
                context["list_index"] = idx
                if isinstance(peer_data, dict):
                    node = await cls.create_node(
                        client=client,
                        schema=peer_schema,
                        position=[*position, rel_info.name, idx + 1],
                        data=peer_data,
                        context=context,
                        branch=branch,
                        default_schema_kind=default_schema_kind,
                        parameters=parameters,
                    )
                    nodes.append(node)
            return nodes

        if isinstance(data, list) and rel_info.format == RelationshipDataFormat.MANY_OBJ_LIST_DICT:
            for idx, item in enumerate(data):
                context["list_index"] = idx

                peer_kind = item.get("kind") or rel_info.peer_kind
                peer_schema = await cls.get_peer_schema(
                    client=client, peer_kind=peer_kind, branch=branch, default_schema_kind=default_schema_kind
                )

                if parent_node:
                    rel_info.find_matching_relationship(peer_schema=peer_schema)
                    context.update(rel_info.get_context(value=parent_node.id))

                node = await cls.create_node(
                    client=client,
                    schema=peer_schema,
                    position=[*position, rel_info.name, idx + 1],
                    data=item["data"],
                    context=context,
                    branch=branch,
                    default_schema_kind=default_schema_kind,
                    parameters=parameters,
                )
                nodes.append(node)

            return nodes

        raise ValueError(
            f"Relationship {rel_info.rel_schema.name} doesn't have the right format {rel_info.rel_schema.cardinality} / {type(data)}"
        )

    @classmethod
    async def get_peer_schema(
        cls, client: InfrahubClient, peer_kind: str, branch: str | None = None, default_schema_kind: str | None = None
    ) -> MainSchemaTypesAPI:
        peer_schema = await client.schema.get(kind=peer_kind, branch=branch)
        if not isinstance(peer_schema, GenericSchemaAPI):
            return peer_schema

        if not default_schema_kind:
            raise ValueError(f"Found a peer schema as a generic {peer_kind} but no default value was provided")

        # if the initial peer_kind was a generic, we try the default_schema_kind
        peer_schema = await client.schema.get(kind=default_schema_kind, branch=branch)
        if isinstance(peer_schema, GenericSchemaAPI):
            raise ValueError(f"Default schema kind {default_schema_kind} can't be a generic")
        return peer_schema


class ObjectFile(InfrahubFile):
    _spec: InfrahubObjectFileData | None = None

    @property
    def spec(self) -> InfrahubObjectFileData:
        if not self._spec:
            try:
                self._spec = InfrahubObjectFileData.model_validate(self.data.spec)
            except PydanticValidationError as exc:
                raise self._content_error(exc) from exc
        return self._spec

    def validate_content(self) -> None:
        super().validate_content()
        if self.kind != InfrahubFileKind.OBJECT:
            raise ValidationError(identifier=str(self.location), message="File is not an Infrahub Object file")
        try:
            self._spec = InfrahubObjectFileData.model_validate(self.data.spec)
        except PydanticValidationError as exc:
            raise self._content_error(exc) from exc

    async def validate_format(self, client: InfrahubClient, branch: str | None = None) -> None:
        self.validate_content()
        errors = await self.spec.validate_format(client=client, branch=branch)
        if errors:
            raise ValidationError(identifier=str(self.location), messages=[str(error) for error in errors])

    async def process(self, client: InfrahubClient, branch: str | None = None) -> None:
        await self.spec.process(client=client, branch=branch)
