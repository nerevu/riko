# vim: sw=4:ts=4:expandtab
"""
Per-item work that synchronous and asynchronous executions run on workers.

A mappable node's prepared pipe runs one item at a time on a worker thread or process.
The node's per-item results come back in envelopes that carry their identities.
"""

from __future__ import annotations

import pickle  # noqa: S403
import typing
from functools import lru_cache, partial
from typing import TYPE_CHECKING

from riko.base._config import as_maxsize
from riko.base._config import settings as config
from riko.base._exceptions import InvalidPipelineError
from riko.base._funcutils import compose
from riko.definitions._nodes import CallableNode
from riko.types._enums import Executor
from riko.types._streams import require_stream
from riko.types._wrappers import RunsItems

from ._prepared import PreparedNode
from ._provenance import run_tracked_item

if TYPE_CHECKING:
    from collections.abc import Iterator

    from riko.definitions._context import Context
    from riko.types._enums import IdentityMode
    from riko.types._feed import EnvelopeList, ItemCall, TrackedCall, _ItemEnvelope  # pyright: ignore[reportPrivateUsage]
    from riko.types._workflow import NodeId, OutputName
    from riko.types._wrappers import Func

    from ._prepared import ExecutionPlan, SyncInterface

__all__ = [
    "build_item_call",
    "build_tracked_call",
    "require_process_safe",
    "run_pickled_item",
]


@lru_cache(maxsize=as_maxsize(config.pickled_call_cache_size))
def _load_call(payload: bytes, _: NodeId) -> Func[Iterator[object]]:
    """Loads a pickled call once per worker and node."""
    return pickle.loads(payload)  # noqa: S301


def run_pickled_item[T](
    payload: bytes,
    node_id: NodeId,
    identity: IdentityMode | None,
    envelope: _ItemEnvelope[T],
) -> EnvelopeList[T]:
    """
    Runs one item through a pickled prepared pipe and collects its resulting envelopes.

    Args:
        payload: The node's pickled per-item call.
        node_id: Id of the node the pipe belongs to.
        identity: The node's identity mode.
        envelope: The input item's envelope.

    Returns:
        Resulting envelopes the pipe produced for the item.

    Examples:
        >>> import pickle
        >>> from riko.types._feed import _ItemEnvelope
        >>>
        >>> envelope = _ItemEnvelope("ab", generation=("s", 0))
        >>> payload = pickle.dumps(iter)
        >>> [r.value for r in run_pickled_item(payload, "n", None, envelope)]
        ['a', 'b']

    """
    call = typing.cast("ItemCall[T]", _load_call(payload, node_id))  # noqa: TID251
    return run_tracked_item(call, node_id, identity, envelope)


def build_item_call[T](
    context: Context | None,
    node: PreparedNode,
    interface: SyncInterface[Iterator[object]],
    /,
    **extra: object,
) -> ItemCall[T]:
    """
    Builds a mappable node's synchronous per-item call with a run's inputs applied.

    Each call returns the node's per-item results as a synchronous stream. The built
    call runs under the run's ``context``. Callable nodes get ``None`` since they don't
    read ``context``.

    Args:
        context: The run's context.
        node: The mappable node.
        interface: The node's synchronous pipe, with its call.

    Keyword Args:
        extra: Keyword arguments the execution adds to each call.

    Returns:
        A call that takes an item and returns its results.

    Examples:
        >>> from riko import Workflow
        >>> from riko.execution._prepared import ExecutionPlan
        >>> from riko.ext import ModuleNode
        >>> from riko.runtime._resolver import dispatcher
        >>>
        >>> conf = {"rule": {"transform": "upper"}}
        >>> node = ModuleNode(id="u", name="strtransform", conf=conf)
        >>> flow = Workflow().with_nodes(node)
        >>> plan = ExecutionPlan.from_workflow(flow, dispatcher)
        >>> prepared = plan.nodes["u"]
        >>> call = build_item_call(None, prepared, prepared.sync_interface)
        >>> list(call({"content": "hi"}))
        [{'content': 'hi', 'strtransform': 'HI'}]

    """
    item_call = interface.item_call

    if isinstance(item_call, RunsItems):
        _call = partial(item_call.run_item, context, extra)
    else:
        # partial because build_tracked_call pickles for the process pool
        _context = None if isinstance(node.node, CallableNode) else context
        _call = partial(item_call, context=_context, **extra)

    call = compose(require_stream, _call, node.module.name)
    return typing.cast("ItemCall[T]", call)  # noqa: TID251


def build_tracked_call[T](
    call: ItemCall[T],
    executor: Executor = Executor.PROCESS,
    *,
    node_id: NodeId,
    identity: IdentityMode | None = None,
) -> TrackedCall[T]:
    """
    Builds the per-item function a worker pool runs for one mapped node.

    The built function runs ``call`` on an item and wraps each result in an envelope
    that keeps or derives the item's identity. The node's identity mode decides which.

    Args:
        call: The node's per-item call with bound configuration and call options.

    Keyword Args:
        executor: The executor whose pool runs the items.
        node_id: Id of the node the call belongs to.
        identity: The node's identity mode.

    Returns:
        A function that collects one item's resulting envelopes.

    Examples:
        >>> from riko import Executor
        >>> from riko.types._feed import _ItemEnvelope
        >>>
        >>> envelope = _ItemEnvelope("ab", generation=("s", 0))
        >>> tracked = build_tracked_call(list, node_id="n")
        >>> [result.value for result in tracked(envelope)]
        ['a', 'b']

    """
    if executor is Executor.PROCESS:
        func = partial(run_pickled_item, pickle.dumps(call), node_id, identity)
    else:
        func = partial(run_tracked_item, call, node_id, identity)

    return func


def _build_process_call(
    context: Context | None,
    node: PreparedNode,
    interface: SyncInterface[Iterator[object]],
) -> tuple[TrackedCall[object] | None, str | None, BaseException | None]:
    """
    Builds a mapped node's per-item process call, or the reason it cannot have one.

    Returns:
        The pickled per-item call, else ``None`` with the reason and its cause.

    """
    embed = node.embed
    embed_pipe = None if embed is None else embed.sync_pipe
    tracked: TrackedCall[object] | None = None
    reason: str | None = None
    cause: BaseException | None = None

    if node.resources:
        reason = "live resource values cannot cross a process boundary"
    elif embed is not None and embed_pipe is None:
        reason = "its embedded module has no synchronous implementation"
    else:
        extra = {} if embed_pipe is None else {"embed": embed_pipe}
        identity = interface.identity

        try:
            args = (context, node, interface)
            call: ItemCall[object] = build_item_call(*args, **extra)
            tracked = build_tracked_call(call, node_id=node.node.id, identity=identity)
        except Exception as error:  # noqa: BLE001
            reason, cause = f"it cannot be pickled ({error})", error

    return tracked, reason, cause


def require_process_safe(
    plan: ExecutionPlan, output: OutputName, context: Context | None
) -> dict[NodeId, TrackedCall[object]]:
    """
    Requires every mapped node of a run to be able to cross a process boundary.

    The check runs before any stream is built, so an unshippable node fails the
    run up front rather than after some items have already gone to workers.
    Only the nodes a synchronous run maps are checked: loopable nodes with a
    synchronous implementation and no secondary input stream. Nodes are checked in
    build order, so the first unsafe one is the one reported.

    Args:
        plan: The execution plan being run.
        output: The name of the workflow output being run.
        context: The run environment shipped to each worker.

    Returns:
        Each mapped node's per-item pickled process call, by node id. The run reuses
        them rather than building and pickling each call again.

    Raises:
        InvalidPipelineError: If a mapped node declares resources, embeds a
            module with no synchronous implementation, or cannot be pickled.

    Examples:
        >>> from riko import Workflow
        >>> from riko.execution._prepared import ExecutionPlan
        >>> from riko.ext import ModuleNode
        >>> from riko.runtime._resolver import dispatcher
        >>>
        >>> flow = Workflow().with_nodes(ModuleNode(id="h", name="hash"))
        >>> plan = ExecutionPlan.from_workflow(flow, dispatcher)
        >>> list(require_process_safe(plan, "default", None))
        ['h']

    """
    tracked_calls: dict[NodeId, TrackedCall[object]] = {}

    for node_id in plan.index.required[output]:
        node = plan.nodes[node_id]
        is_node = isinstance(node, PreparedNode)

        if is_node and (interface := node.sync_map_interface) is not None:
            tracked, reason, cause = _build_process_call(context, node, interface)
        else:
            tracked, reason, cause = (None, None, None)

        if reason is not None:
            msg = f"node {node_id!r} cannot run on the process executor: {reason}"
            raise InvalidPipelineError(msg) from cause

        if tracked is not None:
            tracked_calls[node_id] = tracked

    return tracked_calls
