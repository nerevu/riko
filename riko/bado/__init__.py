# vim: sw=4:ts=4:expandtab
"""
Stable async-runtime API for Riko.

Names in ``__all__`` are also available from the top-level ``riko`` namespace.
"""

from ._aiterutils import as_async, async_chain
from ._backend import async_sleep, backend, is_async, is_sync, run
from ._concurrent import async_map_stream
from ._map import async_map
from ._util import async_return
from .itertools import alist, materialize

__all__ = [
    "alist",
    "as_async",
    "async_chain",
    "async_map",
    "async_map_stream",
    "async_return",
    "async_sleep",
    "backend",
    "is_async",
    "is_sync",
    "materialize",
    "run",
]
