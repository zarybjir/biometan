"""All Excel automation (saving the database, PDF export) runs in one background thread.

- Excel (COM) objects belong to the thread that created them, so the hidden Excel instance and
  every call on it live in this one thread.
- The app starts Excel in this thread right after start-up (``prewarm``): the first save or PDF
  then does not wait the seconds Excel needs to start.
- The caller waits for the result with ``call`` (the UI installs a waiter that keeps the window
  painted, so the app does not look frozen) or does not wait at all (``submit``: PDF export in
  the background).
"""
from __future__ import annotations

import sys
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Callable

_executor: ThreadPoolExecutor | None = None
_thread_ids: set[int] = set()
_lock = threading.Lock()

# set by the UI: waits for a future while keeping the window responsive
waiter: Callable[[Future], None] | None = None


def _init() -> None:
    _thread_ids.add(threading.get_ident())
    try:
        import pythoncom
        pythoncom.CoInitialize()
    except ImportError:
        pass


def _pool() -> ThreadPoolExecutor:
    global _executor
    with _lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="excel", initializer=_init)
        return _executor


def in_excel_thread() -> bool:
    return threading.get_ident() in _thread_ids


def submit(fn: Callable, *args, **kwargs) -> Future:
    """Run in the Excel thread without waiting."""
    if in_excel_thread():
        future: Future = Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except BaseException as exc:
            future.set_exception(exc)
        return future
    return _pool().submit(fn, *args, **kwargs)


def call(fn: Callable, *args, **kwargs):
    """Run in the Excel thread and return the result (exceptions are raised here)."""
    if in_excel_thread():
        return fn(*args, **kwargs)
    future = _pool().submit(fn, *args, **kwargs)
    if waiter is not None:
        waiter(future)
    return future.result()


def available() -> bool:
    if not sys.platform.startswith("win"):
        return False
    try:
        import importlib.util
        return importlib.util.find_spec("xlwings") is not None
    except Exception:
        return False


def prewarm() -> Future | None:
    """Start the hidden Excel in the background (Windows with xlwings only)."""
    if not available():
        return None
    return submit(excel_app)


def shutdown() -> None:
    global _executor
    if _executor is not None:
        try:
            _executor.submit(_close_excel).result(timeout=10)
        except Exception:
            pass
        _executor.shutdown(wait=False)
        _executor = None


_EXCEL = None


def excel_app():  # pragma: no cover - Windows + Excel only
    """The hidden Excel of the session (saving, PDF export); call in the Excel thread only."""
    global _EXCEL
    import xlwings as xw
    if _EXCEL is not None:
        try:
            _EXCEL.books.count  # still alive?
            return _EXCEL
        except Exception:
            _EXCEL = None
    _EXCEL = xw.App(visible=False, add_book=False)
    _EXCEL.display_alerts = False
    _EXCEL.screen_updating = False
    return _EXCEL                     # closed by shutdown when the app ends


def _close_excel() -> None:  # pragma: no cover - Windows + Excel only
    global _EXCEL
    if _EXCEL is not None:
        try:
            _EXCEL.quit()
        except Exception:
            pass
        _EXCEL = None
