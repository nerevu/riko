# vim: sw=4:ts=4:expandtab
"""Provides assignments to frozen fields the type checker must reject."""

from __future__ import annotations

from typing import TYPE_CHECKING

from riko.modules._decorators import processor
from riko.types._resource import SyncLifecyclePlan

if TYPE_CHECKING:
    from riko.definitions._context import Context
    from riko.definitions._nodes import ModuleNode
    from riko.definitions._resource_definition import Resource, ReusableResource
    from riko.definitions._write import WriteOperation


def check_context(context: Context) -> None:
    test, inputs, resources = context.test, context.inputs, context.resources
    context.test = test  # pyright: ignore[reportAttributeAccessIssue]
    context.inputs = inputs  # pyright: ignore[reportAttributeAccessIssue]
    context.resources = resources  # pyright: ignore[reportAttributeAccessIssue]


def check_resource(resource: Resource[object]) -> None:
    plan, credential, lazy = resource._plan, resource.credential, resource.lazy
    resource._plan = plan  # pyright: ignore[reportAttributeAccessIssue]
    del resource._plan  # pyright: ignore[reportAttributeAccessIssue]
    resource.credential = credential  # pyright: ignore[reportAttributeAccessIssue]
    del resource.credential  # pyright: ignore[reportAttributeAccessIssue]
    resource.lazy = lazy  # pyright: ignore[reportAttributeAccessIssue]
    del resource.lazy  # pyright: ignore[reportAttributeAccessIssue]


def check_external_resource(resource: ReusableResource[object]) -> None:
    value = resource.value
    resource.value = value  # pyright: ignore[reportAttributeAccessIssue]


def check_lifecycle_plan(resource: Resource[object]) -> None:
    plan = resource._plan
    assert isinstance(plan, SyncLifecyclePlan)
    enter = plan.enter
    plan.enter = enter  # pyright: ignore[reportAttributeAccessIssue]


def check_write_operation(operation: WriteOperation) -> None:
    mode = operation.mode
    operation.mode = mode  # pyright: ignore[reportAttributeAccessIssue]


def check_prepared_module() -> None:
    prepared = processor(ftype="text").prepare("m", conf={})
    name = prepared.name
    prepared.name = name  # pyright: ignore[reportAttributeAccessIssue]


def check_module_node(node: ModuleNode) -> None:
    name = node.name
    node.name = name  # pyright: ignore[reportAttributeAccessIssue]
