from __future__ import annotations

from typing import Any

from .renderers import (
    convert_to_graphql_variable,
    render_input_block,
    render_query_block,
    render_variables_to_string,
)


class BaseGraphQLQuery:
    query_type: str = "not-defined"
    indentation: int = 4

    def __init__(self, query: dict, variables: dict | None = None, name: str | None = None) -> None:
        self.query = query
        self.variables = variables
        self.name = name or ""

    def render_first_line(self) -> str:
        first_line = self.query_type

        if self.name:
            first_line += " " + self.name

        if self.variables:
            first_line += f" ({render_variables_to_string(self.variables)})"

        first_line += " {"

        return first_line


class Query(BaseGraphQLQuery):
    query_type = "query"

    def render(self, convert_enum: bool = False) -> str:
        lines = [self.render_first_line()]
        lines.extend(
            render_query_block(
                data=self.query, indentation=self.indentation, offset=self.indentation, convert_enum=convert_enum
            )
        )
        lines.append("}")

        return "\n" + "\n".join(lines) + "\n"


class Mutation(BaseGraphQLQuery):
    query_type = "mutation"

    def __init__(
        self,
        *args: Any,
        mutation: str,
        input_data: dict,
        input_types: dict[str, str] | None = None,
        **kwargs: Any,
    ) -> None:
        """Build a mutation.

        Args:
            *args: Positional arguments of the query: the fields to return, then ``variables`` and ``name``.
            mutation: The name of the mutation.
            input_data: The value of each argument of the mutation, by argument name.
            input_types: The GraphQL type of each argument to send as a variable, by argument name,
                for example ``{"data": "BuiltinTagCreateInput!"}``. The value of such an argument is
                left out of the rendered mutation and returned by ``variable_values``, so the text of
                the mutation is the same for every value. An enum in such a value is sent as its value.
                An argument that ``input_data`` does not hold is ignored. An argument without a type
                is written into the mutation.
            **kwargs: Keyword arguments of the query: ``query``, ``variables`` and ``name``.

        Raises:
            ValueError: If ``variables`` declares a variable under the name of an argument of ``input_types``.

        """
        self.input_data = input_data
        self.mutation = mutation
        self.input_types = {name: type_name for name, type_name in (input_types or {}).items() if name in input_data}
        super().__init__(*args, **kwargs)
        if declared_twice := sorted(set(self.input_types) & set(self.variables or {})):
            raise ValueError(f"These variables are declared by both input_types and variables: {declared_twice}")
        if self.input_types:
            self.variables = {**self.input_types, **(self.variables or {})}

    @property
    def variable_values(self) -> dict[str, Any]:
        """Return the values to send as variables for the arguments that have an input type.

        Raises:
            TypeError: If one of these arguments holds a value of a type that cannot be sent.

        """
        return {name: convert_to_graphql_variable(self.input_data[name]) for name in self.input_types}

    def render(self, convert_enum: bool = False) -> str:
        input_data = {
            name: f"${name}" if name in self.input_types else value for name, value in self.input_data.items()
        }
        lines = [self.render_first_line()]
        lines.append(" " * self.indentation + f"{self.mutation}(")
        lines.extend(
            render_input_block(
                data=input_data,
                indentation=self.indentation,
                offset=self.indentation * 2,
                convert_enum=convert_enum,
            )
        )
        lines.append(" " * self.indentation + "){")
        lines.extend(
            render_query_block(
                data=self.query,
                indentation=self.indentation,
                offset=self.indentation * 2,
                convert_enum=convert_enum,
            )
        )
        lines.extend((" " * self.indentation + "}", "}"))

        return "\n" + "\n".join(lines) + "\n"
