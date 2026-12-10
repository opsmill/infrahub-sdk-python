from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from infrahub_sdk.exceptions import FeatureNotSupportedError
from infrahub_sdk.node import InfrahubNode, InfrahubNodeSync

if TYPE_CHECKING:
    from pytest_httpx import HTTPXMock

    from infrahub_sdk import InfrahubClient
    from infrahub_sdk.schema import NodeSchemaAPI

    from .conftest import BothClients

client_types = ["standard", "sync"]


@pytest.mark.parametrize("client_type", client_types)
async def test_node_artifact_generate_raise_featurenotsupported(
    client: InfrahubClient, client_type: str, location_schema: NodeSchemaAPI, location_data01: dict[str, Any]
) -> None:
    # node does not inherit from CoreArtifactTarget
    if client_type == "standard":
        node = InfrahubNode(client=client, schema=location_schema, data=location_data01)
        with pytest.raises(FeatureNotSupportedError):
            await node.artifact_generate("artifact_definition")
    else:
        node = InfrahubNodeSync(client=client, schema=location_schema, data=location_data01)
        with pytest.raises(FeatureNotSupportedError):
            node.artifact_generate("artifact_definition")


@pytest.mark.parametrize("client_type", client_types)
async def test_node_artifact_fetch_raise_featurenotsupported(
    client: InfrahubClient, client_type: str, location_schema: NodeSchemaAPI, location_data01: dict[str, Any]
) -> None:
    # node does not inherit from CoreArtifactTarget
    if client_type == "standard":
        node = InfrahubNode(client=client, schema=location_schema, data=location_data01)
        with pytest.raises(FeatureNotSupportedError):
            await node.artifact_fetch("artifact_definition")
    else:
        node = InfrahubNodeSync(client=client, schema=location_schema, data=location_data01)
        with pytest.raises(FeatureNotSupportedError):
            node.artifact_fetch("artifact_definition")


@pytest.mark.parametrize("client_type", client_types)
async def test_node_generate_raise_featurenotsupported(
    client: InfrahubClient, client_type: str, location_schema: NodeSchemaAPI, location_data01: dict[str, Any]
) -> None:
    # node not of kind CoreArtifactDefinition
    if client_type == "standard":
        node = InfrahubNode(client=client, schema=location_schema, data=location_data01)
        with pytest.raises(FeatureNotSupportedError):
            await node.generate("artifact_definition")
    else:
        node = InfrahubNodeSync(client=client, schema=location_schema, data=location_data01)
        with pytest.raises(FeatureNotSupportedError):
            node.generate("artifact_definition")


@pytest.mark.parametrize("client_type", client_types)
async def test_node_artifact_definition_generate(
    clients: BothClients,
    client_type: str,
    mock_rest_api_artifact_definition_generate: HTTPXMock,
    artifact_definition_schema: NodeSchemaAPI,
    artifact_definition_data: dict[str, Any],
) -> None:
    if client_type == "standard":
        node = InfrahubNode(client=clients.standard, schema=artifact_definition_schema, data=artifact_definition_data)
        await node.generate()
    else:
        node = InfrahubNodeSync(client=clients.sync, schema=artifact_definition_schema, data=artifact_definition_data)
        node.generate()


@pytest.mark.parametrize("client_type", client_types)
async def test_node_artifact_fetch(
    clients: BothClients,
    client_type: str,
    mock_rest_api_artifact_fetch: HTTPXMock,
    device_schema: NodeSchemaAPI,
    device_data: dict[str, Any],
) -> None:
    if client_type == "standard":
        node = InfrahubNode(client=clients.standard, schema=device_schema, data=device_data)
        artifact_content = await node.artifact_fetch("startup-config")
    else:
        node = InfrahubNodeSync(client=clients.sync, schema=device_schema, data=device_data)
        artifact_content = node.artifact_fetch("startup-config")

    assert (
        artifact_content
        == """!device startup config
ip name-server 1.1.1.1
"""
    )


@pytest.mark.parametrize("client_type", client_types)
async def test_node_artifact_generate(
    clients: BothClients,
    client_type: str,
    mock_rest_api_artifact_generate: HTTPXMock,
    device_schema: NodeSchemaAPI,
    device_data: dict[str, Any],
) -> None:
    if client_type == "standard":
        node = InfrahubNode(client=clients.standard, schema=device_schema, data=device_data)
        await node.artifact_generate("startup-config")
    else:
        node = InfrahubNodeSync(client=clients.sync, schema=device_schema, data=device_data)
        node.artifact_generate("startup-config")


@pytest.mark.parametrize("client_type", client_types)
async def test_node_artifact_definition_generate_uses_node_branch(
    clients: BothClients,
    client_type: str,
    httpx_mock: HTTPXMock,
    artifact_definition_schema: NodeSchemaAPI,
    artifact_definition_data: dict[str, Any],
) -> None:
    branch = "branch-a"
    if client_type == "standard":
        node = InfrahubNode(
            client=clients.standard, schema=artifact_definition_schema, branch=branch, data=artifact_definition_data
        )
    else:
        node = InfrahubNodeSync(
            client=clients.sync, schema=artifact_definition_schema, branch=branch, data=artifact_definition_data
        )

    expected_url = f"http://mock/api/artifact/generate/{node.id}?branch={branch}"
    httpx_mock.add_response(method="POST", url=expected_url)

    if isinstance(node, InfrahubNode):
        await node.generate()
    else:
        node.generate()

    requests = httpx_mock.get_requests()
    assert len(requests) == 1
    assert str(requests[0].url) == expected_url


@pytest.mark.parametrize("client_type", client_types)
async def test_node_artifact_fetch_uses_node_branch(
    clients: BothClients,
    client_type: str,
    httpx_mock: HTTPXMock,
    schema_query_04_data: dict[str, Any],
    device_schema: NodeSchemaAPI,
    device_data: dict[str, Any],
) -> None:
    branch = "branch-a"
    storage_id = "1799fd71-950c-5a85-3041-c515082800ff"
    expected_content = "!branch-a startup config\n"

    httpx_mock.add_response(
        method="GET",
        url=f"http://mock/api/schema?branch={branch}",
        json=schema_query_04_data,
        is_reusable=True,
    )
    httpx_mock.add_response(
        method="POST",
        url=f"http://mock/graphql/{branch}",
        json={
            "data": {
                "CoreArtifact": {
                    "edges": [
                        {
                            "id": "1799fd71-488b-84e8-3378-c5181c5ee9af",
                            "display_label": "startup-config",
                            "__typename": "CoreArtifact",
                            "name": {"value": "startup-config"},
                            "status": {"value": "Ready"},
                            "content_type": {"value": "text/plain"},
                            "checksum": {"value": "58d949c1a1c0fcd06e79bc032be8373a"},
                            "storage_id": {"value": storage_id},
                            "parameters": {"value": None},
                            "object": {
                                "node": {
                                    "id": "1799f647-203c-cd41-3409-c51d55097213",
                                    "display_label": "atl1-edge1",
                                    "__typename": "InfraDevice",
                                }
                            },
                            "definition": {
                                "node": {
                                    "id": "1799fd6e-cc5d-219f-3371-c514ed70bf23",
                                    "display_label": "startup-config",
                                    "__typename": "CoreArtifactDefinition",
                                }
                            },
                        }
                    ]
                }
            }
        },
    )
    httpx_mock.add_response(
        method="GET",
        url=f"http://mock/api/storage/object/{storage_id}",
        text=expected_content,
    )

    if client_type == "standard":
        node = InfrahubNode(client=clients.standard, schema=device_schema, branch=branch, data=device_data)
        artifact_content = await node.artifact_fetch("startup-config")
    else:
        node = InfrahubNodeSync(client=clients.sync, schema=device_schema, branch=branch, data=device_data)
        artifact_content = node.artifact_fetch("startup-config")

    assert artifact_content == expected_content


@pytest.mark.parametrize("client_type", client_types)
async def test_node_artifact_generate_uses_node_branch(
    clients: BothClients,
    client_type: str,
    httpx_mock: HTTPXMock,
    schema_query_04_data: dict[str, Any],
    device_schema: NodeSchemaAPI,
    device_data: dict[str, Any],
) -> None:
    branch = "branch-a"
    artifact_id = "1799fd71-488b-84e8-3378-c5181c5ee9af"
    definition_id = "1799fd6e-cc5d-219f-3371-c514ed70bf23"

    httpx_mock.add_response(
        method="GET",
        url=f"http://mock/api/schema?branch={branch}",
        json=schema_query_04_data,
        is_reusable=True,
    )
    httpx_mock.add_response(
        method="POST",
        url=f"http://mock/graphql/{branch}",
        json={
            "data": {
                "CoreArtifact": {
                    "edges": [
                        {
                            "id": artifact_id,
                            "display_label": "startup-config",
                            "__typename": "CoreArtifact",
                            "name": {"value": "startup-config"},
                            "status": {"value": "Ready"},
                            "content_type": {"value": "text/plain"},
                            "checksum": {"value": "58d949c1a1c0fcd06e79bc032be8373a"},
                            "storage_id": {"value": "1799fd71-950c-5a85-3041-c515082800ff"},
                            "parameters": {"value": None},
                            "object": {
                                "node": {
                                    "id": "1799f647-203c-cd41-3409-c51d55097213",
                                    "display_label": "atl1-edge1",
                                    "__typename": "InfraDevice",
                                }
                            },
                            "definition": {
                                "node": {
                                    "id": definition_id,
                                    "display_label": "startup-config",
                                    "__typename": "CoreArtifactDefinition",
                                }
                            },
                        }
                    ]
                }
            }
        },
    )
    httpx_mock.add_response(
        method="POST",
        url=f"http://mock/graphql/{branch}",
        json={
            "data": {
                "CoreArtifactDefinition": {
                    "edges": [
                        {
                            "id": definition_id,
                            "display_label": "startup-config",
                            "__typename": "CoreArtifactDefinition",
                            "name": {"value": "startup-config"},
                            "artifact_name": {"value": "startup-config"},
                            "description": {"value": None},
                            "parameters": {"value": None},
                            "content_type": {"value": "text/plain"},
                        }
                    ]
                }
            }
        },
    )
    httpx_mock.add_response(
        method="POST",
        url=f"http://mock/api/artifact/generate/{definition_id}?branch={branch}",
    )

    if client_type == "standard":
        node = InfrahubNode(client=clients.standard, schema=device_schema, branch=branch, data=device_data)
        await node.artifact_generate("startup-config")
    else:
        node = InfrahubNodeSync(client=clients.sync, schema=device_schema, branch=branch, data=device_data)
        node.artifact_generate("startup-config")

    post_urls = [str(req.url) for req in httpx_mock.get_requests() if req.method == "POST"]
    assert f"http://mock/api/artifact/generate/{definition_id}?branch={branch}" in post_urls
