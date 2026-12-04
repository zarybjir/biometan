"""Import tab - placeholder until the PoS reading is implemented."""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget


class ImportTab(QWidget):
    def __init__(self, state, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        label = QLabel("Import of incoming PoS documents is not implemented yet.\n"
                       "Incoming PoS can be entered on the Certificates tab (Add new).")
        label.setAlignment(Qt.AlignCenter)
        label.setObjectName("muted")
        layout.addWidget(label, 1)
