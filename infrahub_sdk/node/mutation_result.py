from __future__ import annotations

from enum import Enum
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from ..exceptions import InvalidResponseError

AFFECTED_NODE_FIELDS = ("id", "kind", "action", "display_label", "hfid")


class _InvalidMutationReportError(InvalidResponseError):
    """Raised when the server applied a mutation but its report of what changed cannot be read."""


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
        display_label (str | None): The display label of the node. ``None`` when the server
            recorded the placeholder ``n/a`` as the label, or when only a group membership
            change names the node and it is not the node that the mutation saved or deleted.
        hfid (list[str] | None): The human-friendly ID of the node. ``None`` when the schema of
            the node defines no human-friendly ID, when only a group membership change names the
            node and it is not the node that the mutation saved or deleted, or when the server
            could not load the labels of the node, for example for a node that a cascade delete
            removed.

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


_ReportT = TypeVar("_ReportT", SaveResult, DeleteResult)


def _save_report_query() -> dict[str, Any]:
    return {"action": None, "affected_nodes": dict.fromkeys(AFFECTED_NODE_FIELDS)}


def _delete_report_query() -> dict[str, Any]:
    return {"affected_nodes": dict.fromkeys(AFFECTED_NODE_FIELDS)}


def _parse_report(model: type[_ReportT], data: dict[str, Any]) -> _ReportT:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise _InvalidMutationReportError(
            f"The mutation was applied on the server, but the report of what it changed is not valid: {exc}"
        ) from exc


def _save_result_from_payload(payload: dict[str, Any]) -> SaveResult:
    return _parse_report(
        SaveResult, {"outcome": payload.get("action"), "affected_nodes": payload.get("affected_nodes")}
    )


def _delete_result_from_payload(payload: dict[str, Any]) -> DeleteResult:
    return _parse_report(DeleteResult, {"affected_nodes": payload.get("affected_nodes")})
