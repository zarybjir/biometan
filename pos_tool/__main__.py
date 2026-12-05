"""Start the PoS tool: python -m pos_tool [database]"""
from __future__ import annotations

import faulthandler
import sys
import time
import traceback
from datetime import datetime
from pathlib import Path

LOG_FILE = Path(__file__).resolve().parent.parent / "pos_tool_error.log"


def log_error(text: str) -> Path | None:
    for target in (LOG_FILE, Path.home() / "pos_tool_error.log"):
        try:
            with target.open("a", encoding="utf-8") as handle:
                handle.write(f"\n===== {datetime.now():%Y-%m-%d %H:%M:%S} =====\n{text}\n")
            return target
        except OSError:
            continue
    return None


def _excepthook(kind, value, tb) -> None:
    """Unhandled errors in the running app: log and show, keep the app open."""
    text = "".join(traceback.format_exception(kind, value, tb))
    if sys.__stderr__:
        sys.__stderr__.write(text)
    path = log_error(text)
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        if QApplication.instance() is not None:
            QMessageBox.critical(None, "Unexpected error",
                                 f"{kind.__name__}: {value}\n\nDetails were written to:\n{path}")
    except Exception:
        pass


_START = time.perf_counter()
_FAULT_LOG = None


def step(text: str) -> None:
    """Progress of the start-up in the console window."""
    if sys.stdout:
        print(f"[{time.perf_counter() - _START:5.1f} s] {text}", flush=True)


def _enable_faulthandler() -> None:
    """Native crashes (e.g. inside Qt) are written to the crash log, without it to the console.
    faulthandler keeps one target: a second enable() would replace the first."""
    global _FAULT_LOG
    try:
        _FAULT_LOG = LOG_FILE.with_name("pos_tool_crash.log").open("a", encoding="utf-8")
        faulthandler.enable(_FAULT_LOG)
    except (OSError, ValueError, AttributeError):
        try:
            if sys.stderr:
                faulthandler.enable(sys.stderr)
        except (OSError, ValueError, AttributeError):
            pass


def main(argv: list[str] | None = None) -> int:
    _enable_faulthandler()
    step("Starting PoS tool")
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError as exc:
        text = (f"PySide6 could not be loaded: {exc}\n"
                "Install the packages: python -m pip install -r requirements.txt")
        print(text, file=sys.stderr)
        log_error(traceback.format_exc() + "\n" + text)
        return 1

    step("Loading modules")
    from .config import Settings
    from .ui.main_window import MainWindow
    from .ui.state import AppState
    from .ui.theme import apply_theme

    args = list(sys.argv[1:] if argv is None else argv)
    step("Starting Qt")
    app = QApplication.instance() or QApplication(sys.argv)
    sys.excepthook = _excepthook
    settings = Settings.load()
    step(f"Settings: {settings.path}")
    if args:
        settings["database_path"] = args[0]
    apply_theme(app, settings.get("theme", "light"))
    state = AppState(settings)
    step(f"Loading database: {settings.get('database_path') or '(not set)'}")
    state.reload()
    if state.db is not None:
        step(f"Database loaded: contracts {len(state.db.contracts.rows)}, "
             f"tranches {len(state.db.tranches.rows)}, PoS lines {len(state.db.pos.rows)} "
             f"(read {state.db.load_seconds:.1f} s)")
    else:
        step(f"Database not loaded: {state.load_error}")
    step("Building the window")
    window = MainWindow(state)
    window.show()
    window.raise_()
    window.activateWindow()
    step("Window open - this console can stay in the background, closing it closes the app")
    from . import excel_thread
    app.aboutToQuit.connect(excel_thread.shutdown)
    window.started_in = time.perf_counter() - _START
    window.update_status()
    result = app.exec()
    step(f"Closed (exit code {result})")
    return result


def _message_box(text: str) -> None:
    """Started without a console (pythonw): show start-up errors in a Windows message box."""
    if sys.stderr is not None or not sys.platform.startswith("win"):
        return
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, text, "PoS tool", 0x10)
    except Exception:
        pass


def run() -> int:
    try:
        result = main()
        if result:
            _message_box(f"PoS tool could not start. Details are in {LOG_FILE}.\n"
                         "Run 'run_pos_tool.bat console' to see the start-up messages.")
        return result
    except Exception:
        text = traceback.format_exc()
        if sys.stderr:
            print(text, file=sys.stderr)
        path = log_error(text)
        if sys.stderr:
            print(f"\nThe error was written to {path}", file=sys.stderr)
        _message_box(f"PoS tool could not start:\n{text[-800:]}\n\nDetails: {path}")
        return 1


if __name__ == "__main__":
    sys.exit(run())
