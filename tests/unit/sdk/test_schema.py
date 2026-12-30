import inspect
import json
import re
from collections.abc import Generator
from dataclasses import dataclass
from io import StringIO
from unittest import mock
from unittest.mock import MagicMock

import httpx
import pytest
from pytest_httpx import HTTPXMock
from rich.console import Console

from infrahub_sdk import Config, InfrahubClient, InfrahubClientSync
from infrahub_sdk.ctl.schema import display_schema_load_errors, valid_error_path
from infrahub_sdk.ctl.utils import get_fixtures_dir
from infrahub_sdk.exceptions import JsonDecodeError, SchemaNotFoundError, ValidationError, VersionNotSupportedError
from infrahub_sdk.protocols import BuiltinIPAddress, BuiltinIPAddressSync, BuiltinTag, BuiltinTagSync
from infrahub_sdk.schema import (
    BranchSchema,
    InfrahubSchema,
    InfrahubSchemaBase,
    InfrahubSchemaSync,
    NodeSchemaAPI,
    SchemaDiff,
    SchemaLoadResponse,
    SchemaStageResponse,
    SchemaWarning,
    SchemaWarningKind,
    SchemaWarningType,
    validate_schema,
)
from infrahub_sdk.schema.repository import (
    InfrahubCheckDefinitionConfig,
    InfrahubJinja2TransformConfig,
    InfrahubPythonTransformConfig,
    InfrahubRepositoryArtifactDefinitionConfig,
    InfrahubRepositoryConfig,
)
from tests.unit.sdk.conftest import BothClients

async_schema_methods = [method for method in dir(InfrahubSchema) if not method.startswith("_")]
sync_schema_methods = [method for method in dir(InfrahubSchemaSync) if not method.startswith("_")]

client_types = ["standard", "sync"]


async def test_method_sanity() -> None:
    """Validate that there is at least one public method and that both clients look the same."""
    assert async_schema_methods
    assert async_schema_methods == sync_schema_methods


@pytest.mark.parametrize("method", async_schema_methods)
async def test_validate_method_signature(method: str) -> None:
    async_method = getattr(InfrahubSchema, method)
    sync_method = getattr(InfrahubSchemaSync, method)
    async_sig = inspect.signature(async_method)
    sync_sig = inspect.signature(sync_method)
    assert async_sig.parameters == sync_sig.parameters
    assert async_sig.return_annotation == sync_sig.return_annotation


@pytest.mark.parametrize("client_type", client_types)
async def test_fetch_schema(mock_schema_query_01: HTTPXMock, client_type: str) -> None:
    if client_type == "standard":
        client = InfrahubClient(config=Config(address="http://mock", insert_tracker=True))
        nodes = await client.schema.fetch(branch="main")
    else:
        client = InfrahubClientSync(config=Config(address="http://mock", insert_tracker=True))
        nodes = client.schema.fetch(branch="main")

    assert len(nodes) == 4
    assert sorted(nodes.keys()) == [
        "BuiltinLocation",
        "BuiltinTag",
        "CoreGraphQLQuery",
        "CoreRepository",
    ]
    assert isinstance(nodes["BuiltinTag"], NodeSchemaAPI)


@pytest.mark.parametrize("client_type", client_types)
async def test_fetch_schema_conditional_refresh(mock_schema_query_01: HTTPXMock, client_type: str) -> None:
    """Verify that only one schema request is sent if we request to update the schema but already have the correct hash."""
    if client_type == "standard":
        client = InfrahubClient(config=Config(address="http://mock", insert_tracker=True))
        nodes = await client.schema.all(branch="main")
        schema_hash = client.schema.cache["main"].hash
        assert schema_hash
        nodes = await client.schema.all(branch="main", refresh=True, schema_hash=schema_hash)
    else:
        client = InfrahubClientSync(config=Config(address="http://mock", insert_tracker=True))
        nodes = client.schema.all(branch="main")
        schema_hash = client.schema.cache["main"].hash
        assert schema_hash
        nodes = client.schema.all(branch="main", refresh=True, schema_hash=schema_hash)

    assert len(nodes) == 4
    assert sorted(nodes.keys()) == [
        "BuiltinLocation",
        "BuiltinTag",
        "CoreGraphQLQuery",
        "CoreRepository",
    ]
    assert isinstance(nodes["BuiltinTag"], NodeSchemaAPI)
    assert len(mock_schema_query_01.get_requests()) == 1


@pytest.mark.parametrize("client_type", client_types)
async def test_schema_data_validation(rfile_schema: NodeSchemaAPI, client_type: str) -> None:
    if client_type == "standard":
        client = InfrahubClient(config=Config(address="http://mock", insert_tracker=True))
    else:
        client = InfrahubClientSync(config=Config(address="http://mock", insert_tracker=True))

    client.schema.validate_data_against_schema(
        schema=rfile_schema,
        data={"name": "some-name", "description": "Some description"},
    )

    with pytest.raises(ValidationError) as excinfo:
        client.schema.validate_data_against_schema(
            schema=rfile_schema, data={"name": "some-name", "invalid_field": "yes"}
        )

    assert excinfo.value.message == "invalid_field is not a valid value for CoreTransformJinja2"


@pytest.mark.parametrize("client_type", client_types)
async def test_add_dropdown_option(
    clients: BothClients,
    client_type: str,
    mock_schema_query_01: HTTPXMock,
    mock_query_mutation_schema_dropdown_add: None,
) -> None:
    if client_type == "standard":
        await clients.standard.schema.add_dropdown_option("BuiltinTag", "status", "something")
    else:
        clients.sync.schema.add_dropdown_option("BuiltinTag", "status", "something")


@pytest.mark.parametrize("client_type", client_types)
async def test_remove_dropdown_option(
    clients: BothClients,
    client_type: str,
    mock_schema_query_01: HTTPXMock,
    mock_query_mutation_schema_dropdown_remove: None,
) -> None:
    if client_type == "standard":
        await clients.standard.schema.remove_dropdown_option("BuiltinTag", "status", "active")
    else:
        clients.sync.schema.remove_dropdown_option("BuiltinTag", "status", "active")


@pytest.mark.parametrize("client_type", client_types)
async def test_add_enum_option(
    clients: BothClients, client_type: str, mock_schema_query_01: HTTPXMock, mock_query_mutation_schema_enum_add: None
) -> None:
    if client_type == "standard":
        await clients.standard.schema.add_enum_option("BuiltinTag", "mode", "hard")
    else:
        clients.sync.schema.add_enum_option("BuiltinTag", "mode", "hard")


@pytest.mark.parametrize("client_type", client_types)
async def test_remove_enum_option(
    clients: BothClients,
    client_type: str,
    mock_schema_query_01: HTTPXMock,
    mock_query_mutation_schema_enum_remove: None,
) -> None:
    if client_type == "standard":
        await clients.standard.schema.remove_enum_option("BuiltinTag", "mode", "easy")
    else:
        clients.sync.schema.remove_enum_option("BuiltinTag", "mode", "easy")


@pytest.mark.parametrize("client_type", client_types)
async def test_add_dropdown_option_raises(
    clients: BothClients, client_type: str, mock_schema_query_01: HTTPXMock
) -> None:
    if client_type == "standard":
        with pytest.raises(SchemaNotFoundError):
            await clients.standard.schema.add_dropdown_option("DoesNotExist", "atribute", "option")
        with pytest.raises(ValueError, match="Unable to find the attribute attribute"):
            await clients.standard.schema.add_dropdown_option("BuiltinTag", "attribute", "option")
    else:
        with pytest.raises(SchemaNotFoundError):
            clients.sync.schema.add_dropdown_option("DoesNotExist", "atribute", "option")
        with pytest.raises(ValueError, match="Unable to find the attribute attribute"):
            clients.sync.schema.add_dropdown_option("BuiltinTag", "attribute", "option")


@pytest.mark.parametrize("client_type", client_types)
async def test_add_enum_option_raises(clients: BothClients, client_type: str, mock_schema_query_01: HTTPXMock) -> None:
    if client_type == "standard":
        with pytest.raises(SchemaNotFoundError):
            await clients.standard.schema.add_enum_option("DoesNotExist", "atribute", "option")
        with pytest.raises(ValueError, match="Unable to find the attribute attribute"):
            await clients.standard.schema.add_enum_option("BuiltinTag", "attribute", "option")
    else:
        with pytest.raises(SchemaNotFoundError):
            clients.sync.schema.add_enum_option("DoesNotExist", "atribute", "option")
        with pytest.raises(ValueError, match="Unable to find the attribute attribute"):
            clients.sync.schema.add_enum_option("BuiltinTag", "attribute", "option")


@pytest.mark.parametrize("client_type", client_types)
async def test_remove_dropdown_option_raises(
    clients: BothClients, client_type: str, mock_schema_query_01: HTTPXMock
) -> None:
    if client_type == "standard":
        with pytest.raises(SchemaNotFoundError):
            await clients.standard.schema.remove_dropdown_option("DoesNotExist", "atribute", "option")
        with pytest.raises(ValueError, match="Unable to find the attribute attribute"):
            await clients.standard.schema.remove_dropdown_option("BuiltinTag", "attribute", "option")
    else:
        with pytest.raises(SchemaNotFoundError):
            clients.sync.schema.remove_dropdown_option("DoesNotExist", "atribute", "option")
        with pytest.raises(ValueError, match="Unable to find the attribute attribute"):
            clients.sync.schema.remove_dropdown_option("BuiltinTag", "attribute", "option")


@pytest.mark.parametrize("client_type", client_types)
async def test_remove_enum_option_raises(
    clients: BothClients, client_type: str, mock_schema_query_01: HTTPXMock
) -> None:
    if client_type == "standard":
        with pytest.raises(SchemaNotFoundError):
            await clients.standard.schema.remove_enum_option("DoesNotExist", "atribute", "option")
        with pytest.raises(ValueError, match="Unable to find the attribute attribute"):
            await clients.standard.schema.remove_enum_option("BuiltinTag", "attribute", "option")
    else:
        with pytest.raises(SchemaNotFoundError):
            clients.sync.schema.remove_enum_option("DoesNotExist", "atribute", "option")
        with pytest.raises(ValueError, match="Unable to find the attribute attribute"):
            clients.sync.schema.remove_enum_option("BuiltinTag", "attribute", "option")


@pytest.mark.parametrize("client_type", client_types)
async def test_schema_wait_happy_path(clients: BothClients, client_type: list[str], httpx_mock: HTTPXMock) -> None:
    """Simplistic unittest that can be removed once we have the integration tests running again."""
    httpx_mock.add_response(
        method="POST",
        url="http://mock/graphql/branch1",
        json={"data": {"InfrahubStatus": {"summary": {"schema_hash_synced": False}}}},
    )
    httpx_mock.add_response(
        method="POST",
        url="http://mock/graphql/branch1",
        json={"data": {"InfrahubStatus": {"summary": {"schema_hash_synced": True}}}},
    )
    if client_type == "standard":
        await clients.standard.schema.wait_until_converged(branch="branch1")
    else:
        clients.sync.schema.wait_until_converged(branch="branch1")

    assert len(httpx_mock.get_requests()) == 2


@pytest.mark.parametrize("client_type", client_types)
async def test_schema_set_cache_dict(clients: BothClients, client_type: list[str], schema_query_01_data: dict) -> None:
    client = clients.standard if client_type == "standard" else clients.sync

    client.schema.set_cache(schema_query_01_data, branch="branch1")
    assert "branch1" in client.schema.cache
    assert client.schema.cache["branch1"].nodes["CoreGraphQLQuery"]


@pytest.mark.parametrize("client_type", client_types)
async def test_schema_set_cache_branch_schema(
    clients: BothClients, client_type: list[str], schema_query_01_data: dict
) -> None:
    client = clients.standard if client_type == "standard" else clients.sync

    schema = BranchSchema.from_api_response(schema_query_01_data)

    client.schema.set_cache(schema)
    assert "main" in client.schema.cache
    assert client.schema.cache["main"].nodes["CoreGraphQLQuery"]


async def test_infrahub_repository_config_getters() -> None:
    repo_config = InfrahubRepositoryConfig(
        jinja2_transforms=[
            InfrahubJinja2TransformConfig(name="rfile01", query="query01", template_path="."),
            InfrahubJinja2TransformConfig(name="rfile02", query="query01", template_path="."),
        ],
        artifact_definitions=[
            InfrahubRepositoryArtifactDefinitionConfig(
                name="artifact01",
                parameters={},
                content_type="JSON",
                targets="group1",
                transformation="transformation01",
            ),
            InfrahubRepositoryArtifactDefinitionConfig(
                name="artifact02",
                parameters={},
                content_type="JSON",
                targets="group2",
                transformation="transformation01",
            ),
        ],
        check_definitions=[
            InfrahubCheckDefinitionConfig(name="check01", file_path=".", parameters={}, class_name="MyClass"),
            InfrahubCheckDefinitionConfig(name="check02", file_path=".", parameters={}, class_name="MyClass"),
        ],
        python_transforms=[
            InfrahubPythonTransformConfig(name="transform01", file_path=".", class_name="MyClass"),
            InfrahubPythonTransformConfig(name="transform02", file_path=".", class_name="MyClass"),
        ],
    )

    assert repo_config.has_jinja2_transform(name="rfile01") is True
    assert repo_config.has_jinja2_transform(name="rfile99") is False
    assert isinstance(repo_config.get_jinja2_transform(name="rfile01"), InfrahubJinja2TransformConfig)

    assert repo_config.has_artifact_definition(name="artifact01") is True
    assert repo_config.has_artifact_definition(name="artifact99") is False
    assert isinstance(
        repo_config.get_artifact_definition(name="artifact01"), InfrahubRepositoryArtifactDefinitionConfig
    )

    assert repo_config.has_check_definition(name="check01") is True
    assert repo_config.has_check_definition(name="check99") is False
    assert isinstance(repo_config.get_check_definition(name="check01"), InfrahubCheckDefinitionConfig)

    assert repo_config.has_python_transform(name="transform01") is True
    assert repo_config.has_python_transform(name="transform99") is False
    assert isinstance(repo_config.get_python_transform(name="transform01"), InfrahubPythonTransformConfig)


async def test_infrahub_repository_config_dups() -> None:
    with pytest.raises(ValueError, match=re.escape("Found multiples element with the same names: ['rfile02']")):
        InfrahubRepositoryConfig(
            jinja2_transforms=[
                InfrahubJinja2TransformConfig(name="rfile01", query="query01", template_path="."),
                InfrahubJinja2TransformConfig(name="rfile02", query="query01", template_path="."),
                InfrahubJinja2TransformConfig(name="rfile02", query="query01", template_path="."),
            ],
        )

    with pytest.raises(
        ValueError, match=re.escape("Found multiples element with the same names: ['check01', 'check02']")
    ):
        InfrahubRepositoryConfig(
            check_definitions=[
                InfrahubCheckDefinitionConfig(name="check01", file_path=".", parameters={}, class_name="MyClass"),
                InfrahubCheckDefinitionConfig(name="check01", file_path=".", parameters={}, class_name="MyClass"),
                InfrahubCheckDefinitionConfig(name="check02", file_path=".", parameters={}, class_name="MyClass"),
                InfrahubCheckDefinitionConfig(name="check02", file_path=".", parameters={}, class_name="MyClass"),
                InfrahubCheckDefinitionConfig(name="check02", file_path=".", parameters={}, class_name="MyClass"),
                InfrahubCheckDefinitionConfig(name="check03", file_path=".", parameters={}, class_name="MyClass"),
            ],
        )


async def test_python_transform_config_description() -> None:
    """Verify InfrahubPythonTransformConfig supports an optional description field."""
    # With description
    config_with_desc = InfrahubPythonTransformConfig(
        name="my_transform", file_path="transforms/my.py", class_name="MyTransform", description="A useful transform"
    )
    assert config_with_desc.description == "A useful transform"

    # Without description (default None)
    config_without_desc = InfrahubPythonTransformConfig(
        name="my_transform", file_path="transforms/my.py", class_name="MyTransform"
    )
    assert config_without_desc.description is None

    # Explicit None
    config_explicit_none = InfrahubPythonTransformConfig(
        name="my_transform", file_path="transforms/my.py", class_name="MyTransform", description=None
    )
    assert config_explicit_none.description is None


@pytest.fixture
def schema_console() -> Generator[Console, None, None]:
    """Capture what ``infrahub_sdk.ctl.schema`` prints, with colour and width pinned.

    ``width`` is set high so the error lines under test are never wrapped, and ``no_color`` /
    ``force_terminal`` are explicit so the captured text does not depend on the ambient
    environment even though ``tests/conftest.py`` already pins it.

    Yields:
        Console: The console patched in place of ``infrahub_sdk.ctl.schema.console``.
    """
    console = Console(file=StringIO(), width=1000, no_color=True, force_terminal=False)
    with mock.patch("infrahub_sdk.ctl.schema.console", console):
        yield console


@mock.patch(
    "infrahub_sdk.ctl.schema.get_node",
    return_value={
        "name": "Instance",
        "namespace": "Cloud",
        "attributes": [{"name": "name", "kind": "Text"}, {"name": "status", "kind": "Dropdown"}],
    },
)
async def test_display_schema_load_errors_details_dropdown(mock_get_node: MagicMock, schema_console: Console) -> None:
    """Validate error message with details when loading schema."""
    error = {
        "detail": [
            {
                "type": "value_error",
                "loc": ["body", "schemas", 0, "nodes", 0, "attributes", 1],
                "msg": "Value error, The property 'choices' is required for kind=Dropdown",
                "input": {"name": "status", "kind": "Dropdown"},
                "ctx": {"error": {}},
                "url": "https://errors.pydantic.dev/2.7/v/value_error",
            },
        ]
    }

    display_schema_load_errors(response=error, schemas_data=[])

    mock_get_node.assert_called_once()
    output = schema_console.file.getvalue()
    expected_console = """Unable to load the schema:
  Node: CloudInstance | Attribute: status ({'name': 'status', 'kind': 'Dropdown'}) | Value error, The property 'choices' is required for kind=Dropdown (value_error)
"""  # noqa: E501
    assert output == expected_console


@mock.patch(
    "infrahub_sdk.ctl.schema.get_node",
    return_value={
        "name": "Instance",
        "namespace": "OuT",
        "attributes": [{"name": "name", "kind": "Text"}, {"name": "status", "kind": "Dropdown"}],
    },
)
async def test_display_schema_load_errors_details_namespace(mock_get_node: MagicMock, schema_console: Console) -> None:
    """Validate error message with details when loading schema."""
    error = {
        "detail": [
            {
                "type": "string_pattern_mismatch",
                "loc": ["body", "schemas", 0, "nodes", 0, "namespace"],
                "msg": "String should match pattern '^[A-Z][a-z0-9]+$'",
                "input": "OuT",
                "ctx": {"pattern": "^[A-Z][a-z0-9]+$"},
                "url": "https://errors.pydantic.dev/2.7/v/string_pattern_mismatch",
            },
        ]
    }

    display_schema_load_errors(response=error, schemas_data=[])

    mock_get_node.assert_called_once()
    output = schema_console.file.getvalue()
    expected_console = """Unable to load the schema:
  Node: OuTInstance | namespace (OuT) | String should match pattern '^[A-Z][a-z0-9]+$' (string_pattern_mismatch)
"""
    assert output == expected_console


@mock.patch(
    "infrahub_sdk.ctl.schema.get_node",
    return_value={
        "name": "TailscaleSSHRule",
        "namespace": "Security",
        "icon": "mdi:security",
        "inherit_from": ["SecurityRule"],
        "attributes": [
            {
                "name": "check_period",
                "kind": "Number",
                "optional": True,
                "default_value": 720,
                "min_value": 0,
                "max_value": 10080,
            },
            {"name": "accept_env", "kind": "List", "optional": True},
            {
                "name": "action",
                "optional": True,
                "kind": "Dropdown",
                "default_value": "allow",
                "choices": [
                    {"label": "allow", "name": "allow"},
                    {"label": "check", "name": "check"},
                ],
            },
        ],
    },
)
async def test_display_schema_load_errors_details_when_error_is_in_attribute_or_relationship(
    mock_get_node: MagicMock, schema_console: Console
) -> None:
    """Validate error message with details when loading schema and errors are in attribute or relationship."""
    error = {
        "detail": [
            {
                "type": "extra_forbidden",
                "loc": ["body", "schemas", 0, "nodes", 4, "attributes", "min_value"],
                "msg": "Extra inputs are not permitted",
                "input": 0,
            },
            {
                "type": "extra_forbidden",
                "loc": ["body", "schemas", 0, "nodes", 4, "attributes", "max_value"],
                "msg": "Extra inputs are not permitted",
                "input": 10080,
            },
        ]
    }

    display_schema_load_errors(response=error, schemas_data=[])

    assert mock_get_node.call_count == 2
    output = schema_console.file.getvalue()
    expected_console = """Unable to load the schema:
  Node: SecurityTailscaleSSHRule | Attribute: check_period (0) | Extra inputs are not permitted (extra_forbidden)
  Node: SecurityTailscaleSSHRule | Attribute: check_period (10080) | Extra inputs are not permitted (extra_forbidden)
"""
    assert output == expected_console


@pytest.mark.parametrize(
    "loc_path",
    [
        pytest.param(["body", "schemas", 0, "nodes", 0, "name"], id="top-level-nodes"),
        pytest.param(["body", "schemas", 0, "generics", 1, "attributes", 0], id="top-level-generics"),
        pytest.param(["body", "schemas", 0, "extensions", "nodes", 0, "kind"], id="extension-nodes"),
        pytest.param(["body", "schemas", 0, "extensions", "generics", 0, "name"], id="extension-generics"),
        pytest.param(["body", "schemas", 0, "extensions", "relationships", 2, "peer"], id="extension-relationships"),
    ],
)
def test_valid_error_path_accepts_known_shapes(loc_path: list) -> None:
    assert valid_error_path(loc_path=loc_path)


@pytest.mark.parametrize(
    "loc_path",
    [
        pytest.param(["body", "headers", "x-test"], id="wrong-root"),
        pytest.param(["body", "schemas", "not-an-int", "nodes", 0, "name"], id="non-int-schema-index"),
        pytest.param(["body", "schemas", 0, "wat", 0, "name"], id="unknown-container"),
        pytest.param(["body", "schemas", 0, "extensions", "generics", "include_in_menu"], id="non-int-extension-index"),
        pytest.param(["body", "schemas", 0, "extensions", "wat", 0, "name"], id="unknown-extension-container"),
        pytest.param(["body", "schemas", 0, "nodes"], id="too-short"),
    ],
)
def test_valid_error_path_rejects_unknown_shapes(loc_path: list) -> None:
    assert not valid_error_path(loc_path=loc_path)


def test_schema_base__get_schema_name__returns_correct_schema_name_for_protocols() -> None:
    assert InfrahubSchemaBase._get_schema_name(schema=BuiltinTagSync) == "BuiltinTag"
    assert InfrahubSchemaBase._get_schema_name(schema=BuiltinTag) == "BuiltinTag"
    assert InfrahubSchemaBase._get_schema_name(schema="BuiltinTag") == "BuiltinTag"
    assert InfrahubSchemaBase._get_schema_name(schema=BuiltinIPAddressSync) == "BuiltinIPAddress"
    assert InfrahubSchemaBase._get_schema_name(schema=BuiltinIPAddress) == "BuiltinIPAddress"
    assert InfrahubSchemaBase._get_schema_name(schema="BuiltinIPAddress") == "BuiltinIPAddress"


async def test_schema_load_surfaces_api_error_on_422(client: InfrahubClient, httpx_mock: HTTPXMock) -> None:
    """Validate that schema.load surfaces API error responses to the caller."""
    # Arrange
    schema_payload = {"version": "1.0", "nodes": [{"name": "Dummy", "namespace": "Test"}]}
    api_error_message = "Something went wrong on the server side."

    httpx_mock.add_response(
        method="POST",
        url="http://mock/api/schema/load?branch=main",
        status_code=422,
        json={
            "data": None,
            "errors": [{"message": api_error_message, "extensions": {"code": 422}}],
        },
    )

    # Act
    response = await client.schema.load(schemas=[schema_payload])

    # Assert
    assert response.errors
    assert response.errors["errors"][0]["message"] == api_error_message
    assert not response.schema_updated


@pytest.mark.parametrize("status_code", [200, 403])
async def test_schema_load_raises_an_sdk_error_on_a_body_that_is_not_json(
    clients: BothClients, status_code: int, httpx_mock: HTTPXMock
) -> None:
    url = "http://mock/api/schema/load?branch=main"
    httpx_mock.add_response(method="POST", url=url, status_code=status_code, text="<html>Proxy</html>")

    with pytest.raises(JsonDecodeError, match=r"http://mock/api/schema/load\?branch=main"):
        await clients.standard.schema.load(schemas=[{"version": "1.0"}])


@dataclass
class SchemaLoadForceCase:
    name: str
    force: bool
    expected_url: str


SCHEMA_LOAD_FORCE_CASES = [
    SchemaLoadForceCase(name="not-forced", force=False, expected_url="http://mock/api/schema/load?branch=main"),
    SchemaLoadForceCase(name="forced", force=True, expected_url="http://mock/api/schema/load?branch=main&force=true"),
]


@pytest.mark.parametrize("client_type", client_types)
@pytest.mark.parametrize("case", [pytest.param(case, id=case.name) for case in SCHEMA_LOAD_FORCE_CASES])
async def test_schema_load_sends_force_only_when_true(
    clients: BothClients, client_type: str, case: SchemaLoadForceCase, httpx_mock: HTTPXMock
) -> None:
    schema_payload = {"version": "1.0", "nodes": [{"name": "Dummy", "namespace": "Test"}]}
    httpx_mock.add_response(
        method="POST",
        url=case.expected_url,
        json={"hash": "new", "previous_hash": "old", "diff": {}, "schema_updated": True},
    )

    if client_type == "standard":
        response = await clients.standard.schema.load(schemas=[schema_payload], force=case.force)
    else:
        response = clients.sync.schema.load(schemas=[schema_payload], force=case.force)

    assert response.schema_updated
    assert str(httpx_mock.get_requests()[0].url) == case.expected_url


STAGE_URL = "http://mock/api/schema/stage?branch=main"
STAGE_ENDPOINT_MISSING_BODY = {
    "data": None,
    "errors": [{"message": "The requested endpoint /api/schema/stage does not exist", "extensions": {"code": 404}}],
}
STAGE_SCHEMA = json.loads((get_fixtures_dir() / "models" / "valid_model_01.json").read_text(encoding="utf-8"))


@dataclass
class SchemaStageBranchCase:
    name: str
    branch: str | None
    expected_branch: str


SCHEMA_STAGE_BRANCH_CASES: list[SchemaStageBranchCase] = [
    SchemaStageBranchCase(name="default-branch", branch=None, expected_branch="main"),
    SchemaStageBranchCase(name="reserved-url-characters", branch="feature/a&b", expected_branch="feature/a&b"),
]


@pytest.mark.parametrize("client_type", client_types)
@pytest.mark.parametrize("case", [pytest.param(case, id=case.name) for case in SCHEMA_STAGE_BRANCH_CASES])
async def test_schema_stage(
    clients: BothClients, client_type: str, case: SchemaStageBranchCase, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(
        method="POST",
        status_code=202,
        json={
            "schema_change_id": "change-1",
            "task_id": "task-1",
            "diff": {
                "added": {},
                "changed": {
                    "InfraDevice": {"added": {}, "changed": {"attributes": None}, "removed": {}},
                },
                "removed": {"InfraRack": None},
            },
            "warnings": [{"type": "renamed", "kinds": [{"kind": "InfraDevice"}], "message": "Renamed"}],
        },
    )

    if client_type == "standard":
        response = await clients.standard.schema.stage(schemas=[STAGE_SCHEMA], branch=case.branch)
    else:
        response = clients.sync.schema.stage(schemas=[STAGE_SCHEMA], branch=case.branch)

    assert response == SchemaStageResponse(
        schema_change_id="change-1",
        task_id="task-1",
        diff=SchemaDiff(
            changed={"InfraDevice": SchemaDiff(changed={"attributes": None})},
            removed={"InfraRack": None},
        ),
        warnings=[
            SchemaWarning(
                type=SchemaWarningType.RENAMED, kinds=[SchemaWarningKind(kind="InfraDevice")], message="Renamed"
            )
        ],
    )
    assert response.is_schema_staged
    [request] = httpx_mock.get_requests()
    assert request.url.path == "/api/schema/stage"
    assert dict(request.url.params) == {"branch": case.expected_branch}
    assert json.loads(request.content) == {"schemas": [STAGE_SCHEMA]}


async def test_schema_stage_without_change(clients: BothClients, httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(
        method="POST",
        url=STAGE_URL,
        status_code=202,
        json={
            "schema_change_id": None,
            "task_id": None,
            "diff": {"added": {}, "changed": {}, "removed": {}},
            "warnings": [],
        },
    )

    response = await clients.standard.schema.stage(schemas=[STAGE_SCHEMA])

    assert response == SchemaStageResponse()
    assert not response.is_schema_staged


@pytest.mark.parametrize("status_code", [400, 401, 403, 422])
async def test_schema_stage_returns_the_errors_of_a_refusal(
    clients: BothClients, status_code: int, httpx_mock: HTTPXMock
) -> None:
    body = {"data": None, "errors": [{"message": "Refused", "extensions": {"code": status_code}}]}
    httpx_mock.add_response(method="POST", url=STAGE_URL, status_code=status_code, json=body)

    response = await clients.standard.schema.stage(schemas=[STAGE_SCHEMA])

    assert response == SchemaStageResponse(errors=body)
    assert not response.is_schema_staged


async def test_schema_stage_names_the_required_infrahub_version(clients: BothClients, httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(method="POST", url=STAGE_URL, status_code=404, json=STAGE_ENDPOINT_MISSING_BODY)

    with pytest.raises(
        VersionNotSupportedError, match=r"^Staging a schema change requires Infrahub 1\.13\.0 or later\.$"
    ):
        await clients.standard.schema.stage(schemas=[STAGE_SCHEMA])


async def test_schema_stage_raises_on_a_url_that_is_not_infrahub(clients: BothClients, httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(method="POST", url=STAGE_URL, status_code=404, text="<html>Not Found</html>")

    with pytest.raises(
        httpx.HTTPStatusError,
        match=r"^Client error '404 Not Found' for url 'http://mock/api/schema/stage\?branch=main'",
    ):
        await clients.standard.schema.stage(schemas=[STAGE_SCHEMA])


@pytest.mark.parametrize("status_code", [202, 403])
async def test_schema_stage_raises_an_sdk_error_on_a_body_that_is_not_json(
    clients: BothClients, status_code: int, httpx_mock: HTTPXMock
) -> None:
    httpx_mock.add_response(method="POST", url=STAGE_URL, status_code=status_code, text="<html>Proxy</html>")

    with pytest.raises(JsonDecodeError, match=r"http://mock/api/schema/stage\?branch=main"):
        await clients.standard.schema.stage(schemas=[STAGE_SCHEMA])


async def test_schema_stage_raises_on_a_server_error(clients: BothClients, httpx_mock: HTTPXMock) -> None:
    httpx_mock.add_response(method="POST", url=STAGE_URL, status_code=503, json={"errors": [{"message": "Failed"}]})

    with pytest.raises(
        httpx.HTTPStatusError,
        match=r"^Server error '503 Service Unavailable' for url 'http://mock/api/schema/stage\?branch=main'",
    ):
        await clients.standard.schema.stage(schemas=[STAGE_SCHEMA])


def test_validate_schema_accepts_infrahub_version() -> None:
    schema = {
        "version": "1.0",
        "infrahub_version": "1.0.0",
        "nodes": [{"name": "Device", "namespace": "Infra", "attributes": [{"name": "hostname", "kind": "Text"}]}],
    }

    result = validate_schema(schema=schema)

    assert result.valid is True
    assert result.errors == []
    assert result.warnings == []


def test_schema_load_response_parses_ignored_and_kept_value_warnings() -> None:
    response = SchemaLoadResponse(
        hash="new",
        previous_hash="old",
        warnings=[
            {
                "type": "ignored_value",
                "kinds": [{"kind": "InfraDevice", "field": "name"}],
                "message": "'branch' cannot be cleared with null, the submitted value is ignored",
            },
            {
                "type": "kept_value",
                "kinds": [{"kind": "InfraDevice", "field": "name"}],
                "message": "'parameters.regex' is not in the file and keeps its stored value, set it to null to remove it",
            },
        ],
    )

    assert [warning.type for warning in response.warnings] == [
        SchemaWarningType.IGNORED_VALUE,
        SchemaWarningType.KEPT_VALUE,
    ]
    assert [warning.kinds[0].display for warning in response.warnings] == ["InfraDevice.name", "InfraDevice.name"]


RENAME_AND_UNKNOWN_WARNINGS = [
    {
        "type": "renamed",
        "kinds": [{"kind": "DcimDevice"}],
        "message": "Renamed from 'InfraDevice' through 'migrate'",
    },
    {
        "type": "migrate_not_found",
        "kinds": [{"kind": "DcimDevice"}, {"kind": "DcimDevice", "field": "hostname"}],
        "message": "No stored schema matches a 'migrate' entry",
    },
    {"type": "future_type", "kinds": [], "message": "A warning type this client does not know"},
]


def test_schema_load_response_parses_rename_warnings_and_keeps_an_unknown_type_as_text() -> None:
    response = SchemaLoadResponse(hash="new", previous_hash="old", warnings=RENAME_AND_UNKNOWN_WARNINGS)

    assert [warning.type for warning in response.warnings] == [
        SchemaWarningType.RENAMED,
        SchemaWarningType.MIGRATE_NOT_FOUND,
        "future_type",
    ]
    assert not isinstance(response.warnings[2].type, SchemaWarningType)


def test_schema_check_warnings_parse_rename_warnings_and_keep_an_unknown_type_as_text() -> None:
    warnings = [SchemaWarning.model_validate(warning) for warning in RENAME_AND_UNKNOWN_WARNINGS]

    assert [warning.type for warning in warnings] == [
        SchemaWarningType.RENAMED,
        SchemaWarningType.MIGRATE_NOT_FOUND,
        "future_type",
    ]
    assert not isinstance(warnings[2].type, SchemaWarningType)
