from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel

from ..exceptions import InvalidResponseError

AFFECTED_NODE_FIELDS = ("id", "kind", "action", "display_label", "hfid")


class NodeMutationAction(str, Enum):
    """What a mutation did to a node."""

    CREATED = "CREATED"
    UPDATED = "UPDATED"
    DELETED = "DELETED"
    UNCHANGED = "UNCHANGED"


class AffectedNode(BaseModel):
    """A node that a mutation created, updated or deleted.

    Attributes:
        id (str): The ID of the node.
        kind (str): The kind of the node.
        action (NodeMutationAction): What the mutation did to the node.
        display_label (str | None): The display label of the node.
        hfid (list[str] | None): The human-friendly ID of the node, when its schema defines one.

    """

    id: str
    kind: str
    action: NodeMutationAction
    display_label: str | None
    hfid: list[str] | None


class MutationResult(BaseModel):
    """The nodes that a mutation changed.

    Attributes:
        affected_nodes (list[AffectedNode]): Every node that the mutation created, updated or deleted.

    """

    affected_nodes: list[AffectedNode]


class SaveResult(MutationResult):
    """What a create, update or upsert changed.

    Attributes:
        outcome (NodeMutationAction): CREATED, UPDATED or UNCHANGED, for the node that was saved.

    """

    outcome: NodeMutationAction


class DeleteResult(MutationResult):
    """What a delete changed."""


def _save_report_query() -> dict[str, Any]:
    return {"action": None, "affected_nodes": dict.fromkeys(AFFECTED_NODE_FIELDS)}


def _delete_report_query() -> dict[str, Any]:
    return {"affected_nodes": dict.fromkeys(AFFECTED_NODE_FIELDS)}


def _save_result_from_payload(payload: dict[str, Any]) -> SaveResult | None:
    """Return None when the payload holds no affected_nodes."""
    if payload.get("affected_nodes") is None:
        return None
    return SaveResult(outcome=payload["action"], affected_nodes=payload["affected_nodes"])


def _delete_result_from_payload(payload: dict[str, Any]) -> DeleteResult | None:
    """Return None when the payload holds no affected_nodes."""
    if payload.get("affected_nodes") is None:
        return None
    return DeleteResult(affected_nodes=payload["affected_nodes"])


def _unreported_mutation_error(kind: str, node_id: str | None) -> InvalidResponseError:
    return InvalidResponseError(
        f"The mutation was applied to {kind} {node_id}, but the server returned no affected_nodes,"
        " so the SDK cannot report what the mutation changed."
    )
