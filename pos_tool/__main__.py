"""Start the PoS tool: python -m pos_tool [database]"""
from __future__ import annotations

import sys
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
    sys.__stderr__ and sys.__stderr__.write(text)
    path = log_error(text)
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
        if QApplication.instance() is not None:
            QMessageBox.critical(None, "Unexpected error",
                                 f"{kind.__name__}: {value}\n\nDetails were written to:\n{path}")
    except Exception:
        pass


def main(argv: list[str] | None = None) -> int:
    try:
        from PySide6.QtWidgets import QApplication
    except ImportError as exc:
        text = (f"PySide6 could not be loaded: {exc}\n"
                "Install the packages: python -m pip install -r requirements.txt")
        print(text, file=sys.stderr)
        log_error(traceback.format_exc() + "\n" + text)
        return 1

    from .config import Settings
    from .ui.main_window import MainWindow
    from .ui.state import AppState
    from .ui.theme import apply_theme

    args = list(sys.argv[1:] if argv is None else argv)
    app = QApplication.instance() or QApplication(sys.argv)
    sys.excepthook = _excepthook
    settings = Settings.load()
    if args:
        settings["database_path"] = args[0]
    apply_theme(app, settings.get("theme", "light"))
    state = AppState(settings)
    state.reload()
    window = MainWindow(state)
    window.show()
    return app.exec()


def run() -> int:
    try:
        return main()
    except Exception:
        text = traceback.format_exc()
        print(text, file=sys.stderr)
        path = log_error(text)
        print(f"\nThe error was written to {path}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(run())
