from datetime import datetime
from pathlib import Path
from typing import BinaryIO

VARIABLE_TYPE_MAPPING = (
    (str, "String!"),
    (str | None, "String"),
    (int, "Int!"),
    (int | None, "Int"),
    (float, "Float!"),
    (float | None, "Float"),
    (bool, "Boolean!"),
    (bool | None, "Boolean"),
    (datetime, "DateTime!"),
    (datetime | None, "DateTime"),
    (bytes, "Upload!"),
    (Path, "Upload!"),
    (BinaryIO, "Upload!"),
)

# GraphQL types of the mutation arguments that are sent as variables
CONTEXT_INPUT_TYPE = "ContextInput"
DELETE_INPUT_TYPE = "DeleteInput!"
RELATIONSHIP_NODES_INPUT_TYPE = "RelationshipNodesInput!"
IP_ADDRESS_POOL_GET_RESOURCE_INPUT_TYPE = "IPAddressPoolGetResourceInput!"
IP_PREFIX_POOL_GET_RESOURCE_INPUT_TYPE = "IPPrefixPoolGetResourceInput!"
