"""一次学习统计调用的进度与协作式取消，不跨调用保存状态。"""

from contextlib import contextmanager
from contextvars import ContextVar
import time

from .errors import NjfuError


_current = ContextVar("study_sync", default=None)


@contextmanager
def study_request(cancelled, report):
    marker = _current.set((cancelled, report))
    try:
        yield
    finally:
        _current.reset(marker)


def checkpoint(message="", *, delay=0):
    """等待可以打断。已发出的请求由调用者等待返回或超时，随后停止。"""
    state = _current.get()
    if state is None:
        if delay:
            time.sleep(delay)
        return
    cancelled, report = state
    if message and not cancelled.is_set():
        report(message)
    if cancelled.wait(delay):
        raise NjfuError("本人已取消同步，已完成的记录保留在缓存中", kind="cancelled")
