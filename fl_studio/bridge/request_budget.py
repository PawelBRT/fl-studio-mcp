# Vendored from PostFader FL Studio MCP (Apache-2.0), file fl_studio_mcp/request_budget.py.
# Upstream pinned commit: 480bedd1cde98fe272c5e02f66efd7aa83315d0b. modified: only these two comment lines added. See docs/VENDORED.md, fl_studio/bridge/LICENSE-POSTFADER.
"""Request-scoped wall deadline converted once to monotonic time.

AnyIO propagates ContextVars into its worker threads. No cancellation here
replays a command or claims that an in-flight native operation was undone.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import math
import time

META_KEY = 'studio-mcp/deadline_unix'
MAX_RPC_SECONDS = 300
_deadline = ContextVar('postfader_request_deadline', default=None)


@contextmanager
def request_budget(timestamp=None):
    parent = _deadline.get()
    if timestamp is None:
        deadline = parent
    else:
        if isinstance(timestamp, bool) or not isinstance(timestamp, (int,float)) or not math.isfinite(timestamp):
            raise ValueError('Request deadline must be finite')
        deadline = time.monotonic() + max(0, min(MAX_RPC_SECONDS,timestamp-time.time()))
        if parent is not None:
            deadline = min(parent, deadline)
    token = _deadline.set(deadline)
    try:
        check_budget()
        yield
    finally:
        _deadline.reset(token)


def deadline_after(seconds):
    result = time.monotonic()+seconds
    parent = _deadline.get()
    return result if parent is None else min(parent,result)


def remaining(seconds):
    parent = _deadline.get()
    if parent is None:
        return seconds
    value = parent-time.monotonic()
    if value <= 0:
        raise TimeoutError('Request execution budget exhausted; no further dispatch allowed')
    return min(seconds,value)


def check_budget():
    parent = _deadline.get()
    if parent is not None and time.monotonic() >= parent:
        raise TimeoutError('Request execution budget exhausted; outcome of earlier dispatch may be unknown')
