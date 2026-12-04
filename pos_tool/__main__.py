"""Start the PoS tool: python -m pos_tool [database]"""
from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    from PySide6.QtWidgets import QApplication

    from .config import Settings
    from .ui.main_window import MainWindow
    from .ui.state import AppState
    from .ui.theme import apply_theme

    args = list(sys.argv[1:] if argv is None else argv)
    app = QApplication.instance() or QApplication(sys.argv)
    settings = Settings.load()
    if args:
        settings["database_path"] = args[0]
    apply_theme(app, settings.get("theme", "light"))
    state = AppState(settings)
    state.reload()
    window = MainWindow(state)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
