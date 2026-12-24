from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from enum import Enum
from ipaddress import (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
)
from numbers import Integral, Real
from pathlib import Path, PurePath
from typing import Any, BinaryIO
from uuid import UUID

from pydantic import BaseModel

from infrahub_sdk.types import Order

from .constants import VARIABLE_TYPE_MAPPING

# Types without a JSON form whose str() is the text Infrahub reads for them
TYPES_SENT_AS_STRING = (
    IPv4Address,
    IPv4Interface,
    IPv4Network,
    IPv6Address,
    IPv6Interface,
    IPv6Network,
    UUID,
    datetime,
    PurePath,
)


def convert_to_graphql_as_string(value: Any, convert_enum: bool = False) -> str:  # noqa: PLR0911
    """Convert a Python value to its GraphQL string representation.

    This function handles various Python types and converts them to their appropriate
    GraphQL string format, including proper quoting, formatting, and special handling
    for different data types.

    Args:
        value: The value to convert to GraphQL string format. Can be None, str, bool,
            int, float, Enum, list, BaseModel, or any other type.
        convert_enum: If True, converts Enum values to their underlying value instead
            of their name. Defaults to False.

    Returns:
        str: The GraphQL string representation of the value.

    Examples:
        >>> convert_to_graphql_as_string("hello")
        '"hello"'
        >>> convert_to_graphql_as_string(True)
        'true'
        >>> convert_to_graphql_as_string([1, 2, 3])
        '[1, 2, 3]'
        >>> convert_to_graphql_as_string(None)
        'null'

    """
    if value is None:
        return "null"
    if isinstance(value, str) and value.startswith("$"):
        return value
    if isinstance(value, Enum):
        if convert_enum:
            return convert_to_graphql_as_string(value=value.value, convert_enum=True)
        return value.name
    if isinstance(value, str):
        # Use json.dumps() to properly escape the string according to JSON rules,
        # which are compatible with GraphQL string escaping
        return json.dumps(value)
    if isinstance(value, bool):
        return repr(value).lower()
    if isinstance(value, list):
        values_as_string = [convert_to_graphql_as_string(value=item, convert_enum=convert_enum) for item in value]
        return "[" + ", ".join(values_as_string) + "]"
    if isinstance(value, Order):
        data = value.model_dump(exclude_none=True)
        return (
            "{ "
            + ", ".join(
                f"{key}: {convert_to_graphql_as_string(value=val, convert_enum=convert_enum)}"
                for key, val in data.items()
            )
            + " }"
        )
    if isinstance(value, BaseModel):
        data = value.model_dump()
        return (
            "{ "
            + ", ".join(
                f"{key}: {convert_to_graphql_as_string(value=val, convert_enum=convert_enum)}"
                for key, val in data.items()
            )
            + " }"
        )
    if isinstance(value, dict):
        return (
            "{ "
            + ", ".join(
                f"{key}: {convert_to_graphql_as_string(value=val, convert_enum=convert_enum)}"
                for key, val in value.items()
            )
            + " }"
        )

    return str(value)


def convert_to_graphql_variable(value: Any) -> Any:
    """Convert a Python value to the JSON value sent for it in a GraphQL variable.

    This is the counterpart of ``convert_to_graphql_as_string`` for an input value that is sent
    as a variable instead of being written into the query. A string is returned as it is, so one
    that starts with ``$`` stays a string and never refers to another variable.

    Args:
        value: The value to convert. Can be None, str, bool, int, float, another number type,
            Enum, list, tuple, dict, BaseModel, datetime, UUID, a path, or an IP address,
            interface or network.

    Returns:
        Any: A value made only of None, str, bool, int, float, list and dict. An Enum becomes
        its value, a number of another type (a Decimal, a NumPy integer) an int or a float, a
        BaseModel its fields, and a datetime, UUID, path or IP object its ``str()``.

    Raises:
        TypeError: If the value, or a value it contains, is of any other type.

    Examples:
        >>> convert_to_graphql_variable({"name": {"value": 'a "quoted" name'}, "tags": ("red", "blue")})
        {'name': {'value': 'a "quoted" name'}, 'tags': ['red', 'blue']}
        >>> convert_to_graphql_variable("$name")
        '$name'

    """
    if isinstance(value, Enum):
        return convert_to_graphql_variable(value.value)
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    if isinstance(value, (Decimal, Real)):
        return _convert_number(value)
    if isinstance(value, (list, tuple)):
        return [convert_to_graphql_variable(item) for item in value]
    if isinstance(value, BaseModel):
        value = value.model_dump()
    if isinstance(value, dict):
        return {_convert_key(key): convert_to_graphql_variable(item) for key, item in value.items()}
    if isinstance(value, TYPES_SENT_AS_STRING):
        return str(value)

    # The message leaves the value out because it can be a secret.
    raise TypeError(
        f"A value of type {type(value).__name__!r} cannot be sent to Infrahub. "
        "Convert it to a string, a number, a boolean, a list or a dictionary first."
    )


def _convert_key(key: Any) -> str:
    converted = convert_to_graphql_variable(key)
    if isinstance(converted, (list, dict)):
        raise TypeError(f"A dictionary key of type {type(key).__name__!r} cannot be sent to Infrahub. Use a string.")
    return str(converted)


def _convert_number(value: Decimal | Real) -> int | float:
    if isinstance(value, Integral):
        return int(value)
    if isinstance(value, Decimal) and value.is_finite() and value == value.to_integral_value():
        return int(value)
    return float(value)


GRAPHQL_VARIABLE_TYPES = type[str | int | float | bool | datetime | bytes | Path | BinaryIO | None]


def render_variables_to_string(data: dict[str, GRAPHQL_VARIABLE_TYPES | str]) -> str:
    """Render a dict into a variable string that will be used in a GraphQL Query.

    The $ sign will be automatically added to the name of the query.

    Args:
        data: The type of each variable, by variable name. A Python type is converted to the
            matching GraphQL scalar. A string is a GraphQL type name and is used as it is, for
            example ``"BuiltinTagCreateInput!"``.

    Returns:
        str: The variable declarations, separated by commas.

    Examples:
        >>> render_variables_to_string({"name": str, "data": "BuiltinTagCreateInput!"})
        '$name: String!, $data: BuiltinTagCreateInput!'

    """
    vars_dict = {}
    for key, value in data.items():
        if isinstance(value, str):
            vars_dict[f"${key}"] = value
            continue
        for class_type, var_string in VARIABLE_TYPE_MAPPING:
            if value == class_type:
                vars_dict[f"${key}"] = var_string

    return ", ".join([f"{key}: {value}" for key, value in vars_dict.items()])


def render_query_block(data: dict, offset: int = 4, indentation: int = 4, convert_enum: bool = False) -> list[str]:
    """Render a dictionary structure as a GraphQL query block with proper formatting.

    This function recursively processes a dictionary to generate GraphQL query syntax
    with proper indentation, handling of aliases, filters, and nested structures.
    Special keys like "@filters" and "@alias" are processed for GraphQL-specific
    formatting.

    Args:
        data: Dictionary representing the GraphQL query structure. Can contain
            nested dictionaries, special keys like "@filters" and "@alias", and
            various value types.
        offset: Number of spaces to use for initial indentation. Defaults to 4.
        indentation: Number of spaces to add for each nesting level. Defaults to 4.
        convert_enum: If True, converts Enum values to their underlying value.
            Defaults to False.

    Returns:
        list[str]: List of formatted lines representing the GraphQL query block.

    Examples:
        >>> data = {"user": {"name": None, "email": None}}
        >>> render_query_block(data)
        ['    user {', '        name', '        email', '    }']

        >>> data = {"user": {"@alias": "u", "@filters": {"id": 123}, "name": None}}
        >>> render_query_block(data)
        ['    u: user(id: 123) {', '        name', '    }']

    """
    filters_key = "@filters"
    alias_key = "@alias"
    keywords_to_skip = [filters_key, alias_key]

    offset_str = " " * offset
    lines = []
    for key, value in data.items():
        if key in keywords_to_skip:
            continue
        if value is None:
            lines.append(f"{offset_str}{key}")
        elif isinstance(value, dict) and len(value) == 1 and alias_key in value and value[alias_key]:
            lines.append(f"{offset_str}{value[alias_key]}: {key}")
        elif isinstance(value, dict):
            key_str = f"{value[alias_key]}: {key}" if value.get(alias_key) else key

            if value.get(filters_key):
                filters_str = ", ".join(
                    [
                        f"{key2}: {convert_to_graphql_as_string(value=value2, convert_enum=convert_enum)}"
                        for key2, value2 in value[filters_key].items()
                    ]
                )
                lines.append(f"{offset_str}{key_str}({filters_str}) " + "{")
            else:
                lines.append(f"{offset_str}{key_str} " + "{")

            lines.extend(
                render_query_block(
                    data=value, offset=offset + indentation, indentation=indentation, convert_enum=convert_enum
                )
            )
            lines.append(offset_str + "}")

    return lines


def render_input_block(data: dict, offset: int = 4, indentation: int = 4, convert_enum: bool = False) -> list[str]:
    """Render a dictionary structure as a GraphQL input block with proper formatting.

    This function recursively processes a dictionary to generate GraphQL input syntax
    with proper indentation, handling nested objects, arrays, and various data types.
    Unlike query blocks, input blocks don't handle special keys like "@filters" or
    "@alias" and focus on data structure representation.

    Args:
        data: Dictionary representing the GraphQL input structure. Can contain
            nested dictionaries, lists, and various value types.
        offset: Number of spaces to use for initial indentation. Defaults to 4.
        indentation: Number of spaces to add for each nesting level. Defaults to 4.
        convert_enum: If True, converts Enum values to their underlying value.
            Defaults to False.

    Returns:
        list[str]: List of formatted lines representing the GraphQL input block.

    Examples:
        >>> data = {"name": "John", "age": 30}
        >>> render_input_block(data)
        ['    name: "John"', '    age: 30']

        >>> data = {"user": {"name": "John", "hobbies": ["reading", "coding"]}}
        >>> render_input_block(data)
        ['    user: {', '        name: "John"', '        hobbies: [', '            "reading",', '            "coding",', '        ]', '    }']

    """
    offset_str = " " * offset
    lines = []
    for key, value in data.items():
        if isinstance(value, dict):
            lines.append(f"{offset_str}{key}: " + "{")
            lines.extend(
                render_input_block(
                    data=value, offset=offset + indentation, indentation=indentation, convert_enum=convert_enum
                )
            )
            lines.append(offset_str + "}")
        elif isinstance(value, list):
            lines.append(f"{offset_str}{key}: " + "[")
            for item in value:
                if isinstance(item, dict):
                    lines.append(f"{offset_str}{' ' * indentation}" + "{")
                    lines.extend(
                        render_input_block(
                            data=item,
                            offset=offset + indentation + indentation,
                            indentation=indentation,
                            convert_enum=convert_enum,
                        )
                    )
                    lines.append(f"{offset_str}{' ' * indentation}" + "},")
                else:
                    lines.append(
                        f"{offset_str}{' ' * indentation}{convert_to_graphql_as_string(value=item, convert_enum=convert_enum)},"
                    )
            lines.append(offset_str + "]")
        else:
            lines.append(f"{offset_str}{key}: {convert_to_graphql_as_string(value=value, convert_enum=convert_enum)}")
    return lines
