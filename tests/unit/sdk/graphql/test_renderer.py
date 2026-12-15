import ipaddress
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from fractions import Fraction
from numbers import Integral
from typing import Any

import pytest
from pydantic import BaseModel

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
    VariableCase(name="str-enum-name", value=Colour.DARK_RED, expected="DARK_RED"),
    VariableCase(name="int-enum-name", value=Speed.FAST, expected="FAST"),
    VariableCase(name="tuple", value=("a", 1), expected=["a", 1]),
    VariableCase(
        name="nested",
        value={"nodes": [{"id": "abc"}, {"hfid": ["one", "two"]}], 5: None},
        expected={"nodes": [{"id": "abc"}, {"hfid": ["one", "two"]}], "5": None},
    ),
    VariableCase(
        name="pydantic-model",
        value=Endpoint(name="eth0", colour=Colour.DARK_RED),
        expected={"name": "eth0", "colour": "DARK_RED"},
    ),
    VariableCase(name="type-without-json-form", value=ipaddress.ip_address("10.0.0.1"), expected="10.0.0.1"),
    VariableCase(name="whole-decimal", value=Decimal(15), expected=15),
    VariableCase(name="fractional-decimal", value=Decimal("1.5"), expected=1.5),
    VariableCase(name="integer-of-another-type", value=OtherInteger(30), expected=30),
    VariableCase(name="rational", value=Fraction(1, 4), expected=0.25),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in VARIABLE_CASES])
def test_convert_to_graphql_variable(case: VariableCase) -> None:
    assert convert_to_graphql_variable(case.value) == case.expected
