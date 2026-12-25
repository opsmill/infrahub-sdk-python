from __future__ import annotations

from typing import Any


def get_commit_update_mutation(is_read_only: bool = False) -> str:
    mutation_commit_update_base = """
    mutation ($repository_id: String!, $commit: String!) {{
        {repo_class}Update(data: {{ id: $repository_id, commit: {{ is_protected: true, source: $repository_id, value: $commit }} }}) {{
            ok
            object {{
                commit {{
                    value
                }}
            }}
        }}
    }}
    """
    if is_read_only:
        return mutation_commit_update_base.format(repo_class="CoreReadOnlyRepository")
    return mutation_commit_update_base.format(repo_class="CoreRepository")


QUERY_RELATIONSHIPS = """
    query GetRelationships($relationship_identifiers: [String!]!) {
        Relationship(ids: $relationship_identifiers) {
            count
            edges {
                node {
                    identifier
                    peers {
                        id
                        kind
                    }
                }
            }
        }
    }
"""

SCHEMA_HASH_SYNC_STATUS = """
query {
  InfrahubStatus {
    summary {
      schema_hash_synced
    }
  }
}
"""

# Every Infrahub has this core input. Its `members` is a list of peers until the server takes each relationship
# input as an object with the peers, the owners and the sources.
QUERY_RELATIONSHIP_INPUT = """
query {
  relationship_input: __type(name: "CoreStandardGroupCreateInput") {
    inputFields {
      name
      type {
        kind
        ofType {
          kind
        }
      }
    }
  }
}
"""


def relationship_input_is_object(response: dict[str, Any]) -> bool:
    """Tell from the answer to `QUERY_RELATIONSHIP_INPUT` if the server takes each relationship input as an object."""
    input_type = response.get("relationship_input") or {}
    for input_field in input_type.get("inputFields") or []:
        if input_field.get("name") != "members":
            continue
        field_type = input_field.get("type") or {}
        if field_type.get("kind") == "NON_NULL":
            field_type = field_type.get("ofType") or {}
        return field_type.get("kind") == "INPUT_OBJECT"
    return False


QUERY_USER = """
query GET_PROFILE_DETAILS {
  AccountProfile {
    id
    display_label
    account_type {
      value
      __typename
      updated_at
    }
    status {
      label
      value
      updated_at
      __typename
    }
    description {
      value
      updated_at
      __typename
    }
    label {
      value
      updated_at
      __typename
    }
    member_of_groups {
      count
      edges {
        node {
          display_label
          group_type {
            value
          }
          ... on CoreAccountGroup {
            id
            roles {
              count
              edges {
                node {
                  permissions {
                    count
                    edges {
                      node {
                        display_label
                        identifier {
                          value
                        }
                      }
                    }
                  }
                }
              }
            }
            display_label
          }
        }
      }
    }
    __typename
    name {
      value
      updated_at
      __typename
    }
  }
}
"""
