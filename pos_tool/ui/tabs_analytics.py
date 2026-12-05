"""Overview and Prediction tabs."""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QDate, Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGridLayout, QHBoxLayout, QHeaderView, QLabel, QSpinBox, QTableView, QVBoxLayout,
    QWidget,
)

from .models import FrameModel
from .state import AppState
from .theme import style_table
from .widgets import button, card, month_edit, qdate_to_datetime


class RangePicker(QWidget):
    """Year or custom month range."""

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.mode = QComboBox()
        self.mode.addItems(["Year", "Custom range"])
        self.year = QSpinBox()
        self.year.setRange(2000, 2100)
        self.year.setValue(datetime.today().year)
        today = datetime.today()
        self.start = month_edit(datetime(today.year, 1, 1))
        self.end = month_edit(datetime(today.year, 12, 1))
        layout.addWidget(self.mode)
        layout.addWidget(self.year)
        self.from_label = QLabel("from")
        self.to_label = QLabel("to")
        for widget in (self.from_label, self.start, self.to_label, self.end):
            layout.addWidget(widget)
        self.mode.currentIndexChanged.connect(self._toggle)
        self._toggle()

    def _toggle(self, *_):
        custom = self.mode.currentIndex() == 1
        self.year.setVisible(not custom)
        for widget in (self.from_label, self.start, self.to_label, self.end):
            widget.setVisible(custom)

    def range(self) -> tuple[datetime, datetime]:
        if self.mode.currentIndex() == 0:
            year = self.year.value()
            return datetime(year, 1, 1), datetime(year, 12, 1)
        start, end = qdate_to_datetime(self.start.date()), qdate_to_datetime(self.end.date())
        return (start, end) if start <= end else (end, start)

    def connect_changed(self, slot) -> None:
        self.mode.currentIndexChanged.connect(slot)
        self.year.valueChanged.connect(slot)
        self.start.dateChanged.connect(slot)
        self.end.dateChanged.connect(slot)


def with_total(frame, label_column: str):
    import pandas as pd
    if frame.empty:
        return frame
    numeric = frame.select_dtypes("number").sum()
    total = {c: numeric.get(c, "") for c in frame.columns}
    total[label_column] = "Total"
    out = frame.copy()
    out[label_column] = out[label_column].map(lambda v: v.strftime("%m/%Y") if isinstance(v, pd.Timestamp) else v)
    return pd.concat([out, pd.DataFrame([total])], ignore_index=True)


def setup_table(view: QTableView) -> None:
    style_table(view)
    view.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)


class OverviewTab(QWidget):
    CARDS = ["Incoming volume [MWh]", "Outgoing volume [MWh]", "Incoming invoicing [EUR]",
             "Outgoing invoicing [EUR]", "Margin [EUR]", "PoS received", "PoS issued", "Tranches in",
             "Tranches out", "Contracts with deliveries", "Contracts total"]

    def __init__(self, state: AppState, parent=None):
        super().__init__(parent)
        self.state = state
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel("Period:"))
        self.range = RangePicker()
        top.addWidget(self.range)
        self.preliminary = QCheckBox("Include preliminary tranches")
        top.addWidget(self.preliminary)
        top.addStretch(1)
        layout.addLayout(top)

        grid = QGridLayout()
        self.values = {}
        for i, name in enumerate(self.CARDS):
            frame, value = card(name)
            self.values[name] = value
            grid.addWidget(frame, i // 6, i % 6)
        layout.addLayout(grid)
        title = QLabel("By month (tranches by delivery month, PoS by Delivery_Month)")
        title.setObjectName("sectionTitle")
        layout.addWidget(title)
        self.model = FrameModel(formats={"PoS in": 0, "PoS out": 0})
        self.table = QTableView()
        self.table.setModel(self.model)
        setup_table(self.table)
        layout.addWidget(self.table, 1)

        self.range.connect_changed(lambda *_: self.refresh())
        self.preliminary.toggled.connect(lambda *_: self.refresh())
        state.data_changed.connect(self.refresh)
        self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if getattr(self, "_stale", True):
            self.refresh()

    def refresh(self) -> None:
        """Computed only while the tab is visible (pandas is loaded on first use)."""
        if not self.isVisible():
            self._stale = True
            return
        self._stale = False
        import pandas as pd

        from ..domain import analytics
        db = self.state.db
        if db is None:
            for value in self.values.values():
                value.setText("-")
            self.model.set_frame(pd.DataFrame())
            return
        start, end = self.range.range()
        result = analytics.overview(db, start, end, self.preliminary.isChecked())
        for name, label in self.values.items():
            number = result.metrics.get(name, 0)
            decimals = 0 if not name.endswith("]") else (2 if "EUR" in name else 3)
            label.setText(f"{number:,.{decimals}f}".replace(",", " "))
        monthly = result.monthly.copy()
        for column in ("PoS in", "PoS out"):
            monthly[column] = monthly[column].astype(float)
        self.model.set_frame(with_total(monthly, "Month"))


class PredictionTab(QWidget):
    def __init__(self, state: AppState, parent=None):
        super().__init__(parent)
        self.state = state
        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel("Period:"))
        self.range = RangePicker()
        today = datetime.today()
        self.range.start.setDate(QDate(today.year, today.month, 1))
        self.range.end.setDate(QDate(today.year + 1, today.month, 1))
        top.addWidget(self.range)
        top.addWidget(QLabel("Detail:"))
        self.detail = QComboBox()
        self.detail.addItems(["Total", "Per contract"])
        top.addWidget(self.detail)
        self.include_real = QCheckBox("Include real tranches")
        self.include_real.setChecked(True)
        self.include_real.setToolTip("Unchecked: only preliminary (planned) tranches")
        top.addWidget(self.include_real)
        top.addStretch(1)
        layout.addLayout(top)
        note = QLabel("Volumes and money from tranches by delivery month. In = purchase contracts, "
                      "Out = sales contracts.")
        note.setObjectName("muted")
        layout.addWidget(note)
        self.model = FrameModel()
        self.table = QTableView()
        self.table.setModel(self.model)
        setup_table(self.table)
        layout.addWidget(self.table, 1)

        self.range.connect_changed(lambda *_: self.refresh())
        self.detail.currentIndexChanged.connect(lambda *_: self.refresh())
        self.include_real.toggled.connect(lambda *_: self.refresh())
        state.data_changed.connect(self.refresh)
        self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if getattr(self, "_stale", True):
            self.refresh()

    def refresh(self) -> None:
        if not self.isVisible():
            self._stale = True
            return
        self._stale = False
        import pandas as pd

        from ..domain import analytics
        db = self.state.db
        if db is None:
            self.model.set_frame(pd.DataFrame())
            return
        start, end = self.range.range()
        frame = analytics.prediction(db, start, end, per_contract=self.detail.currentIndex() == 1,
                                     include_real=self.include_real.isChecked())
        self.model.set_frame(with_total(frame, "Month"))
