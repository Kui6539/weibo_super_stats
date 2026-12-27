"""Prevent overlapping writes or deletion of a run used by this server."""

from contextlib import contextmanager
from pathlib import Path
from threading import Lock

from core.errors import ReexportError

_active: set[Path] = set()
_lock = Lock()


@contextmanager
def reserve_runs(*paths: Path):
    keys = {path.resolve() for path in paths}
    with _lock:
        if not _active.isdisjoint(keys):
            raise ReexportError("这份报告正在重新生成或使用中", "请等待当前任务完成后再操作。")
        _active.update(keys)
    try:
        yield
    finally:
        with _lock:
            _active.difference_update(keys)
