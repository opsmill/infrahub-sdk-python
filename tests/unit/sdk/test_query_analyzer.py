from dataclasses import dataclass

import pytest
from graphql import DocumentNode, OperationType
from graphql.error import GraphQLSyntaxError

from infrahub_sdk.analyzer import GraphQLOperation, GraphQLQueryAnalyzer


async def test_analyzer_init_query_only(query_01: str, bad_query_01: str) -> None:
    gqa = GraphQLQueryAnalyzer(query=query_01)
    assert isinstance(gqa.document, DocumentNode)

    with pytest.raises(GraphQLSyntaxError):
        gqa = GraphQLQueryAnalyzer(query=bad_query_01)


async def test_nbr_queries(query_01: str, query_03: str) -> None:
    gqa = GraphQLQueryAnalyzer(query=query_01)
    assert gqa.nbr_queries == 1

    gqa = GraphQLQueryAnalyzer(query=query_03)
    assert gqa.nbr_queries == 2


async def test_query_types(query_01: str, query_03: str, query_introspection: str) -> None:
    gqa = GraphQLQueryAnalyzer(query=query_01)
    assert gqa.operations == [GraphQLOperation(name="TestPerson", operation_type=OperationType.QUERY)]

    gqa = GraphQLQueryAnalyzer(query=query_03)
    assert len(gqa.operations) == 2
    assert GraphQLOperation(name="TestPerson", operation_type=OperationType.QUERY) in gqa.operations
    assert GraphQLOperation(name="TestPersonCreate", operation_type=OperationType.MUTATION) in gqa.operations

    gqa = GraphQLQueryAnalyzer(query=query_introspection)
    assert gqa.operations == [GraphQLOperation(name="__schema", operation_type=OperationType.QUERY)]


async def test_get_fields(query_01: str, query_03: str) -> None:
    gqa = GraphQLQueryAnalyzer(query=query_01)
    assert await gqa.get_fields() == {
        "TestPerson": {
            "edges": {
                "node": {
                    "cars": {"edges": {"node": {"name": {"value": None}}}},
                    "name": {"value": None},
                },
            },
        },
    }

    gqa = GraphQLQueryAnalyzer(query=query_03)
    assert await gqa.get_fields() == {
        "TestPerson": {
            "edges": {
                "node": {
                    "cars": {"edges": {"node": {"name": {"value": None}}}},
                    "name": {"value": None},
                },
            },
        },
        "TestPersonCreate": {"object": {"id": None}, "ok": None},
    }


async def test_calculate_depth(query_01: str, query_02: str, query_03: str, query_04: str) -> None:
    gqa = GraphQLQueryAnalyzer(query=query_01)
    assert await gqa.calculate_depth() == 9

    gqa = GraphQLQueryAnalyzer(query=query_02)
    assert await gqa.calculate_depth() == 11

    gqa = GraphQLQueryAnalyzer(query=query_03)
    assert await gqa.calculate_depth() == 9

    gqa = GraphQLQueryAnalyzer(query=query_04)
    assert await gqa.calculate_depth() == 6


async def test_calculate_height(query_01: str, query_02: str, query_03: str, query_04: str) -> None:
    gqa = GraphQLQueryAnalyzer(query=query_01)
    assert await gqa.calculate_height() == 10

    gqa = GraphQLQueryAnalyzer(query=query_02)
    assert await gqa.calculate_height() == 19

    gqa = GraphQLQueryAnalyzer(query=query_03)
    assert await gqa.calculate_height() == 14

    gqa = GraphQLQueryAnalyzer(query=query_04)
    assert await gqa.calculate_height() == 5


async def test_get_variables(query_01: str, query_04: str, query_05: str, query_06: str) -> None:
    gqa = GraphQLQueryAnalyzer(query=query_01)
    assert gqa.variables == []

    gqa = GraphQLQueryAnalyzer(query=query_04)
    assert [var.model_dump() for var in gqa.variables] == [
        {"default_value": None, "name": "person", "required": True, "type": "String"}
    ]

    gqa = GraphQLQueryAnalyzer(query=query_05)
    assert [var.model_dump() for var in gqa.variables] == [
        {"default_value": None, "name": "myvar", "required": False, "type": "String"}
    ]

    gqa = GraphQLQueryAnalyzer(query=query_06)
    assert [var.model_dump() for var in gqa.variables] == [
        {
            "default_value": None,
            "name": "str1",
            "required": False,
            "type": "String",
        },
        {
            "default_value": "default2",
            "name": "str2",
            "required": False,
            "type": "String",
        },
        {
            "default_value": None,
            "name": "str3",
            "required": True,
            "type": "String",
        },
        {"default_value": None, "name": "int1", "required": False, "type": "Int"},
        {"default_value": 12, "name": "int2", "required": False, "type": "Int"},
        {"default_value": None, "name": "int3", "required": True, "type": "Int"},
        {
            "default_value": None,
            "name": "bool1",
            "required": False,
            "type": "Boolean",
        },
        {
            "default_value": True,
            "name": "bool2",
            "required": False,
            "type": "Boolean",
        },
        {
            "default_value": None,
            "name": "bool3",
            "required": True,
            "type": "Boolean",
        },
    ]


@pytest.mark.parametrize(
    ("var_type", "var_required"),
    [("[ID]", False), ("[ID]!", True), ("[ID!]", False), ("[ID!]!", True)],
)
async def test_get_nested_variables(var_type: str, var_required: bool) -> None:
    query = (
        """
        query ($ids: %s){
            TestPerson(ids: $ids) {
                edges {
                    node {
                        name {
                            value
                        }
                    }
                }
            }
        }
        """
        % var_type
    )

    gqa = GraphQLQueryAnalyzer(query=query)
    assert [var.model_dump() for var in gqa.variables] == [
        {"default_value": None, "name": "ids", "required": var_required, "type": "ID"}
    ]


MUTATION_OPERATION = GraphQLOperation(name="TestPersonCreate", operation_type=OperationType.MUTATION)
TYPENAME_OPERATION = GraphQLOperation(name="__typename", operation_type=OperationType.QUERY)


@dataclass
class HiddenMutationCase:
    """One document whose mutation is reached through a top-level fragment.

    The documents mirror ``backend/tests/component/graphql/hidden_mutation_cases.py`` in
    opsmill/infrahub, so both suites cover the same queries. ``expected_operations`` is the whole
    list the analyzer must report, in document order, so a fragment counted twice fails the case.
    """

    name: str
    query: str
    expected_operations: list[GraphQLOperation]


# A mutation reached through a top-level inline fragment or fragment spread, which the analyzer must
# still report as a mutation, in both single- and multi-operation documents.
HIDDEN_MUTATION_CASES = [
    HiddenMutationCase(
        name="single_operation_inline_fragment",
        expected_operations=[MUTATION_OPERATION],
        query='mutation { ... on Mutation { TestPersonCreate(data: {name: {value: "x"}}) { ok } } }',
    ),
    HiddenMutationCase(
        name="single_operation_inline_fragment_without_type_condition",
        expected_operations=[MUTATION_OPERATION],
        query='mutation { ... { TestPersonCreate(data: {name: {value: "x"}}) { ok } } }',
    ),
    HiddenMutationCase(
        name="single_operation_fragment_spread",
        expected_operations=[MUTATION_OPERATION],
        query="mutation { ...Hidden }"
        ' fragment Hidden on Mutation { TestPersonCreate(data: {name: {value: "x"}}) { ok } }',
    ),
    HiddenMutationCase(
        name="single_operation_nested_fragment_spread",
        expected_operations=[MUTATION_OPERATION],
        query="mutation { ...Outer }"
        " fragment Outer on Mutation { ...Inner }"
        ' fragment Inner on Mutation { TestPersonCreate(data: {name: {value: "x"}}) { ok } }',
    ),
    HiddenMutationCase(
        name="multi_operation_inline_fragment",
        expected_operations=[TYPENAME_OPERATION, MUTATION_OPERATION],
        query="query A { __typename }"
        ' mutation B { ... on Mutation { TestPersonCreate(data: {name: {value: "x"}}) { ok } } }',
    ),
    HiddenMutationCase(
        name="multi_operation_inline_fragment_without_type_condition",
        expected_operations=[TYPENAME_OPERATION, MUTATION_OPERATION],
        query='query A { __typename } mutation B { ... { TestPersonCreate(data: {name: {value: "x"}}) { ok } } }',
    ),
    HiddenMutationCase(
        name="multi_operation_fragment_spread",
        expected_operations=[TYPENAME_OPERATION, MUTATION_OPERATION],
        query="query A { __typename } mutation B { ...Hidden }"
        ' fragment Hidden on Mutation { TestPersonCreate(data: {name: {value: "x"}}) { ok } }',
    ),
    HiddenMutationCase(
        name="multi_operation_nested_fragment_spread",
        expected_operations=[TYPENAME_OPERATION, MUTATION_OPERATION],
        query="query A { __typename } mutation B { ...Outer }"
        " fragment Outer on Mutation { ...Inner }"
        ' fragment Inner on Mutation { TestPersonCreate(data: {name: {value: "x"}}) { ok } }',
    ),
]


@pytest.mark.parametrize("case", [pytest.param(tc, id=tc.name) for tc in HIDDEN_MUTATION_CASES])
def test_mutation_hidden_in_fragment_is_reported(case: HiddenMutationCase) -> None:
    """A mutation selected through a top-level fragment is reported as a mutation."""
    gqa = GraphQLQueryAnalyzer(query=case.query)

    assert gqa.operations == case.expected_operations
    assert gqa.contains_mutation is True


def test_plain_query_is_not_reported_as_mutation(query_01: str) -> None:
    """Resolving fragments must not reclassify an ordinary field-only query as a mutation."""
    gqa = GraphQLQueryAnalyzer(query=query_01)

    assert gqa.contains_mutation is False
    assert gqa.operations == [GraphQLOperation(name="TestPerson", operation_type=OperationType.QUERY)]


def test_operations_resolution_stops_on_self_referential_fragment() -> None:
    """A fragment spread that references itself must not loop while operations are resolved."""
    gqa = GraphQLQueryAnalyzer(query="mutation Hidden { ...Cycle } fragment Cycle on Mutation { ...Cycle }")

    assert gqa.operations == []
    assert gqa.contains_mutation is False


def test_operations_do_not_repeat_a_diamond_fragment() -> None:
    """A fragment reached through two spreads contributes its field once, matching what executes."""
    gqa = GraphQLQueryAnalyzer(
        query="mutation { ...A ...B }"
        " fragment A on Mutation { ...Shared }"
        " fragment B on Mutation { ...Shared }"
        ' fragment Shared on Mutation { TestPersonCreate(data: {name: {value: "x"}}) { ok } }'
    )

    assert gqa.operations == [MUTATION_OPERATION]


async def test_depth_and_height_of_nested_inline_fragments() -> None:
    """A query measures the same whether its fields are written plainly or inside nested inline fragments."""
    plain = GraphQLQueryAnalyzer(query="query { TestPerson { name { value } } }")
    nested = GraphQLQueryAnalyzer(query="query { ... on Query { ... { TestPerson { name { value } } } } }")

    assert await nested.get_fields() == await plain.get_fields()
    assert await nested.calculate_depth() == await plain.calculate_depth()
    assert await nested.calculate_height() == await plain.calculate_height()
