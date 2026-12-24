import ipaddress
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from numbers import Integral
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID

import pytest
from pydantic import BaseModel, SecretStr

from infrahub_sdk.graphql.renderers import (
    convert_to_graphql_variable,
    render_input_block,
    render_query_block,
    render_variables_to_string,
)


class Colour(str, Enum):
    DARK_RED = "dark-red"


class Speed(int, Enum):
    FAST = 10000


class Endpoint(BaseModel):
    name: str
    colour: Colour


class OtherInteger:
    """An integer that is not a Python int, as a NumPy integer is."""

    def __init__(self, value: int) -> None:
        self.value = value

    def __int__(self) -> int:
        return self.value


Integral.register(OtherInteger)


def test_render_query_block(query_data_no_filter: dict[str, Any]) -> None:
    lines = render_query_block(data=query_data_no_filter)

    expected_lines = [
        "    device {",
        "        name {",
        "            value",
        "        }",
        "        description {",
        "            value",
        "        }",
        "        interfaces {",
        "            name {",
        "                value",
        "            }",
        "        }",
        "    }",
    ]

    assert lines == expected_lines

    # Render the query block with an indentation of 2
    lines = render_query_block(data=query_data_no_filter, offset=2, indentation=2)

    expected_lines = [
        "  device {",
        "    name {",
        "      value",
        "    }",
        "    description {",
        "      value",
        "    }",
        "    interfaces {",
        "      name {",
        "        value",
        "      }",
        "    }",
        "  }",
    ]

    assert lines == expected_lines


def test_render_query_block_alias(query_data_alias: dict[str, Any]) -> None:
    lines = render_query_block(data=query_data_alias)

    expected_lines = [
        "    device {",
        "        new_name: name {",
        "            value",
        "        }",
        "        description {",
        "            myvalue: value",
        "        }",
        "        myinterfaces: interfaces {",
        "            name {",
        "                value",
        "            }",
        "        }",
        "    }",
    ]

    assert lines == expected_lines


def test_render_query_block_fragment(query_data_fragment: dict[str, Any]) -> None:
    lines = render_query_block(data=query_data_fragment)

    expected_lines = [
        "    device {",
        "        name {",
        "            value",
        "        }",
        "        ...on Builtin {",
        "            description {",
        "                value",
        "            }",
        "            interfaces {",
        "                name {",
        "                    value",
        "                }",
        "            }",
        "        }",
        "    }",
    ]

    assert lines == expected_lines


def test_render_input_block(input_data_01: dict[str, Any]) -> None:
    lines = render_input_block(data=input_data_01)

    expected_lines = [
        "    data: {",
        "        name: {",
        "            value: $name",
        "        }",
        "        some_number: {",
        "            value: 88",
        "        }",
        "        some_bool: {",
        "            value: true",
        "        }",
        "        some_list: {",
        "            value: [",
        '                "value1",',
        "                33,",
        "            ]",
        "        }",
        "        query: {",
        '            value: "my_query"',
        "        }",
        "    }",
    ]
    assert lines == expected_lines

    # Render the input block with an indentation of 2
    lines = render_input_block(data=input_data_01, offset=2, indentation=2)

    expected_lines = [
        "  data: {",
        "    name: {",
        "      value: $name",
        "    }",
        "    some_number: {",
        "      value: 88",
        "    }",
        "    some_bool: {",
        "      value: true",
        "    }",
        "    some_list: {",
        "      value: [",
        '        "value1",',
        "        33,",
        "      ]",
        "    }",
        "    query: {",
        '      value: "my_query"',
        "    }",
        "  }",
    ]
    assert lines == expected_lines


def test_render_variables_to_string_python_types() -> None:
    assert render_variables_to_string({"name": str, "count": int}) == "$name: String!, $count: Int!"


def test_render_variables_to_string_graphql_type_name() -> None:
    rendered = render_variables_to_string({"data": "BuiltinTagCreateInput!", "context": "ContextInput", "file": bytes})

    assert rendered == "$data: BuiltinTagCreateInput!, $context: ContextInput, $file: Upload!"


@dataclass
class VariableCase:
    name: str
    value: object
    expected: object


VARIABLE_CASES = [
    VariableCase(name="none", value=None, expected=None),
    VariableCase(name="string-kept-as-is", value='a "quoted" \\ value', expected='a "quoted" \\ value'),
    VariableCase(name="dollar-string-kept-as-is", value="$not_a_variable", expected="$not_a_variable"),
    VariableCase(name="bool", value=True, expected=True),
    VariableCase(name="int", value=4200000000, expected=4200000000),
    VariableCase(name="float", value=1.5, expected=1.5),
    VariableCase(name="str-enum", value=Colour.DARK_RED, expected=Colour.DARK_RED.value),
    VariableCase(name="int-enum", value=Speed.FAST, expected=Speed.FAST.value),
    VariableCase(
        name="enum-key", value={Colour.DARK_RED: Speed.FAST}, expected={Colour.DARK_RED.value: Speed.FAST.value}
    ),
    VariableCase(name="tuple", value=("a", 1), expected=["a", 1]),
    VariableCase(
        name="nested",
        value={"nodes": [{"id": "abc"}, {"hfid": ["one", "two"]}], 5: None},
        expected={"nodes": [{"id": "abc"}, {"hfid": ["one", "two"]}], "5": None},
    ),
    VariableCase(
        name="pydantic-model",
        value=Endpoint(name="eth0", colour=Colour.DARK_RED),
        expected={"name": "eth0", "colour": Colour.DARK_RED.value},
    ),
    VariableCase(name="ip-address", value=ipaddress.ip_address("10.0.0.1"), expected="10.0.0.1"),
    VariableCase(name="ip-interface", value=ipaddress.ip_interface("2001:db8::1/64"), expected="2001:db8::1/64"),
    VariableCase(name="ip-network", value=ipaddress.ip_network("10.0.0.0/24"), expected="10.0.0.0/24"),
    VariableCase(
        name="uuid",
        value=UUID("17d9bd8d-8fc2-70b0-278a-179f425e25cb"),
        expected="17d9bd8d-8fc2-70b0-278a-179f425e25cb",
    ),
    VariableCase(
        name="datetime",
        value=datetime(2026, 1, 1, 12, 30, tzinfo=timezone.utc),
        expected="2026-01-01 12:30:00+00:00",
    ),
    VariableCase(name="path", value=PurePosixPath("/etc/hosts"), expected="/etc/hosts"),
    VariableCase(name="whole-decimal", value=Decimal(15), expected=15),
    VariableCase(name="fractional-decimal", value=Decimal("1.5"), expected=1.5),
    VariableCase(name="integer-of-another-type", value=OtherInteger(30), expected=30),
    VariableCase(name="rational", value=Fraction(1, 4), expected=0.25),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in VARIABLE_CASES])
def test_convert_to_graphql_variable(case: VariableCase) -> None:
    assert convert_to_graphql_variable(case.value) == case.expected


@dataclass
class UnsupportedCase:
    name: str
    value: object
    message: str


UNSUPPORTED_CASES = [
    UnsupportedCase(name="bytes", value=b"s3cret", message="A value of type 'bytes' cannot be sent to Infrahub"),
    UnsupportedCase(name="set", value={"s3cret"}, message="A value of type 'set' cannot be sent to Infrahub"),
    UnsupportedCase(
        name="secret-string",
        value=SecretStr("s3cret"),
        message="A value of type 'SecretStr' cannot be sent to Infrahub",
    ),
    UnsupportedCase(
        name="nested", value={"value": [b"s3cret"]}, message="A value of type 'bytes' cannot be sent to Infrahub"
    ),
    UnsupportedCase(
        name="key", value={("s3cret", 1): "a"}, message="A dictionary key of type 'tuple' cannot be sent to Infrahub"
    ),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in UNSUPPORTED_CASES])
def test_convert_to_graphql_variable_refuses_a_type_without_showing_the_value(case: UnsupportedCase) -> None:
    with pytest.raises(TypeError, match=case.message) as exc_info:
        convert_to_graphql_variable(case.value)

    assert "s3cret" not in str(exc_info.value)
