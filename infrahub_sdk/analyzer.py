from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from graphql import (
    DocumentNode,
    FieldNode,
    FragmentDefinitionNode,
    FragmentSpreadNode,
    GraphQLError,
    GraphQLSchema,
    InlineFragmentNode,
    OperationDefinitionNode,
    OperationType,
    SelectionSetNode,
    parse,
    validate,
)
from pydantic import BaseModel

from .utils import calculate_dict_depth, calculate_dict_height, extract_fields


class GraphQLQueryVariable(BaseModel):
    name: str
    type: str
    required: bool = False
    default_value: Any | None = None


class GraphQLOperation(BaseModel):
    name: str | None = None
    operation_type: OperationType


class GraphQLQueryAnalyzer:
    def __init__(self, query: str, schema: GraphQLSchema | None = None, document: DocumentNode | None = None) -> None:
        self.query: str = query
        self.schema: GraphQLSchema | None = schema
        self.document: DocumentNode = document or parse(self.query)
        self._fields: dict | None = None

    @property
    def is_valid(self) -> tuple[bool, list[GraphQLError] | None]:
        if self.schema is None:
            return False, [GraphQLError("Schema is not provided")]

        errors = validate(schema=self.schema, document_ast=self.document)
        if errors:
            return False, errors

        return True, None

    @property
    def nbr_queries(self) -> int:
        return len(self.document.definitions)

    @property
    def operations(self) -> list[GraphQLOperation]:
        """Every top-level operation field, resolved through inline fragments and fragment spreads.

        A field selected through ``... on Type { field }``, ``... { field }`` or a fragment spread is
        executed as if it were a direct child of the operation, so it is reported here too.
        """
        operations: list[GraphQLOperation] = []
        for definition in self.document.definitions:
            if not isinstance(definition, OperationDefinitionNode):
                continue
            operation_type = definition.operation
            operations.extend(
                GraphQLOperation(operation_type=operation_type, name=field_node.name.value)
                for field_node in self._iter_operation_fields(selection_set=definition.selection_set)
            )
        return operations

    def _iter_operation_fields(
        self, selection_set: SelectionSetNode, visited_fragments: set[str] | None = None
    ) -> Iterator[FieldNode]:
        """Yield the field nodes of a selection set, descending into inline fragments and fragment spreads.

        A fragment is expanded once per operation, so a fragment reached through two paths -- a cycle or
        a diamond -- neither loops nor repeats its fields.
        """
        if visited_fragments is None:
            visited_fragments = set()
        for selection in selection_set.selections:
            if isinstance(selection, FieldNode):
                yield selection
            elif isinstance(selection, InlineFragmentNode):
                yield from self._iter_operation_fields(
                    selection_set=selection.selection_set, visited_fragments=visited_fragments
                )
            elif isinstance(selection, FragmentSpreadNode) and selection.name.value not in visited_fragments:
                visited_fragments.add(selection.name.value)
                fragment = self._fragment_definition_by_name.get(selection.name.value)
                if fragment is not None:
                    yield from self._iter_operation_fields(
                        selection_set=fragment.selection_set, visited_fragments=visited_fragments
                    )

    @property
    def _fragment_definition_by_name(self) -> dict[str, FragmentDefinitionNode]:
        return {
            definition.name.value: definition
            for definition in self.document.definitions
            if isinstance(definition, FragmentDefinitionNode)
        }

    @property
    def contains_mutation(self) -> bool:
        return any(op.operation_type == OperationType.MUTATION for op in self.operations)

    @property
    def variables(self) -> list[GraphQLQueryVariable]:
        response = []
        for definition in self.document.definitions:
            variable_definitions = getattr(definition, "variable_definitions", None)
            if not variable_definitions:
                continue
            for variable in variable_definitions:
                data = {"name": variable.variable.name.value}
                variable_type = variable.type
                non_null = variable_type.kind == "non_null_type"

                # This should not iterate a lot but it allows to inspect non-nullable iterables
                while hasattr(variable_type, "type"):
                    variable_type = variable_type.type
                data["type"] = variable_type.name.value

                if variable.default_value:
                    if data["type"] == "Int":
                        data["default_value"] = int(variable.default_value.value)
                    else:
                        data["default_value"] = variable.default_value.value

                if not data.get("default_value") and non_null:
                    data["required"] = True

                response.append(GraphQLQueryVariable(**data))

        return response

    async def calculate_depth(self) -> int:
        """Number of nested levels in the query."""
        fields = await self.get_fields()
        return calculate_dict_depth(data=fields)

    async def calculate_height(self) -> int:
        """Total number of fields requested in the query."""
        fields = await self.get_fields()
        return calculate_dict_height(data=fields)

    async def get_fields(self) -> dict[str, Any]:
        if not self._fields:
            fields = {}
            for definition in self.document.definitions:
                if not isinstance(definition, OperationDefinitionNode):
                    continue
                fields_to_update = await extract_fields(definition.selection_set)
                if fields_to_update is not None:
                    fields.update(fields_to_update)
            self._fields = fields
        return self._fields
