"""Static checks of the return types of the node mutation methods.

The type checkers read this module; pytest collects no test from it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal, assert_type

from infrahub_sdk.node import DeleteResult, InfrahubNode, InfrahubNodeSync, SaveResult

if TYPE_CHECKING:
    from infrahub_sdk.protocols import BuiltinTag, BuiltinTagSync


async def check_async_node(node: InfrahubNode, report: bool) -> None:
    no_report: Literal[False] = False
    assert_type(await node.save(), None)
    assert_type(await node.save(report_changes=no_report), None)
    assert_type(await node.save(report_changes=True), SaveResult)
    assert_type(await node.save(report_changes=report), SaveResult | None)

    assert_type(await node.create(), None)
    assert_type(await node.create(report_changes=no_report), None)
    assert_type(await node.create(report_changes=True), SaveResult)
    assert_type(await node.create(report_changes=report), SaveResult | None)

    assert_type(await node.update(), None)
    assert_type(await node.update(report_changes=no_report), None)
    assert_type(await node.update(report_changes=True), SaveResult)
    assert_type(await node.update(report_changes=report), SaveResult | None)

    assert_type(await node.delete(), None)
    assert_type(await node.delete(report_changes=no_report), None)
    assert_type(await node.delete(report_changes=True), DeleteResult)
    assert_type(await node.delete(report_changes=report), DeleteResult | None)


def check_sync_node(node: InfrahubNodeSync, report: bool) -> None:
    no_report: Literal[False] = False
    assert_type(node.save(), None)
    assert_type(node.save(report_changes=no_report), None)
    assert_type(node.save(report_changes=True), SaveResult)
    assert_type(node.save(report_changes=report), SaveResult | None)

    assert_type(node.create(), None)
    assert_type(node.create(report_changes=no_report), None)
    assert_type(node.create(report_changes=True), SaveResult)
    assert_type(node.create(report_changes=report), SaveResult | None)

    assert_type(node.update(), None)
    assert_type(node.update(report_changes=no_report), None)
    assert_type(node.update(report_changes=True), SaveResult)
    assert_type(node.update(report_changes=report), SaveResult | None)

    assert_type(node.delete(), None)
    assert_type(node.delete(report_changes=no_report), None)
    assert_type(node.delete(report_changes=True), DeleteResult)
    assert_type(node.delete(report_changes=report), DeleteResult | None)


async def check_async_protocol_node(node: BuiltinTag, report: bool) -> None:
    no_report: Literal[False] = False
    assert_type(await node.save(), None)
    assert_type(await node.save(report_changes=no_report), None)
    assert_type(await node.save(report_changes=True), SaveResult)
    assert_type(await node.save(report_changes=report), SaveResult | None)

    assert_type(await node.create(), None)
    assert_type(await node.create(report_changes=no_report), None)
    assert_type(await node.create(report_changes=True), SaveResult)
    assert_type(await node.create(report_changes=report), SaveResult | None)

    assert_type(await node.update(do_full_update=False), None)
    assert_type(await node.update(do_full_update=False, report_changes=no_report), None)
    assert_type(await node.update(do_full_update=False, report_changes=True), SaveResult)
    assert_type(await node.update(do_full_update=False, report_changes=report), SaveResult | None)

    assert_type(await node.delete(), None)
    assert_type(await node.delete(report_changes=no_report), None)
    assert_type(await node.delete(report_changes=True), DeleteResult)
    assert_type(await node.delete(report_changes=report), DeleteResult | None)


def check_sync_protocol_node(node: BuiltinTagSync, report: bool) -> None:
    no_report: Literal[False] = False
    assert_type(node.save(), None)
    assert_type(node.save(report_changes=no_report), None)
    assert_type(node.save(report_changes=True), SaveResult)
    assert_type(node.save(report_changes=report), SaveResult | None)

    assert_type(node.create(), None)
    assert_type(node.create(report_changes=no_report), None)
    assert_type(node.create(report_changes=True), SaveResult)
    assert_type(node.create(report_changes=report), SaveResult | None)

    assert_type(node.update(do_full_update=False), None)
    assert_type(node.update(do_full_update=False, report_changes=no_report), None)
    assert_type(node.update(do_full_update=False, report_changes=True), SaveResult)
    assert_type(node.update(do_full_update=False, report_changes=report), SaveResult | None)

    assert_type(node.delete(), None)
    assert_type(node.delete(report_changes=no_report), None)
    assert_type(node.delete(report_changes=True), DeleteResult)
    assert_type(node.delete(report_changes=report), DeleteResult | None)
