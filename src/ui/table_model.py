from typing import Any
import pandas as pd
from PySide6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, Qt
from PySide6.QtGui import QBrush, QColor

from src.ui.styles import THEME_PALETTES


class PandasSpreadsheetModel(QAbstractTableModel):
    def __init__(self, df: pd.DataFrame | None = None, theme: str = "Dark") -> None:
        super().__init__()
        self._df = df if df is not None else pd.DataFrame()
        self._theme = theme

    def set_theme(self, theme: str) -> None:
        self._theme = theme
        if not self._df.empty:
            self.layoutChanged.emit()

    def set_dataframe(self, df: pd.DataFrame) -> None:
        self.beginResetModel()
        self._df = df.copy()
        self.endResetModel()

    def dataframe(self) -> pd.DataFrame:
        return self._df

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._df)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        return 0 if parent.isValid() else len(self._df.columns)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole) -> Any:
        if role != Qt.DisplayRole:
            return None
        if orientation == Qt.Horizontal:
            return str(self._df.columns[section])
        return str(section + 1)

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole) -> Any:
        if not index.isValid():
            return None
        val = self._df.iat[index.row(), index.column()]
        col_name = str(self._df.columns[index.column()])
        pal = THEME_PALETTES.get(self._theme, THEME_PALETTES["Dark"])

        if role == Qt.UserRole:
            if pd.isna(val):
                return ""
            return val.item() if hasattr(val, "item") else val

        if role == Qt.DisplayRole:
            if pd.isna(val):
                return ""
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                if col_name in ("Type ID", "Region ID"):
                    return str(int(val))
                if "%" in col_name:
                    return f"{val:,.1f}%" if "Prob" in col_name else f"{val:,.2f}%"
                if "Z-Score" in col_name or "Days" in col_name:
                    return f"{val:,.1f}d" if "Time-to-Profit" in col_name else f"{val:,.1f}"
                if abs(val) >= 1_000_000_000:
                    return f"{val / 1_000_000_000:,.2f}B"
                if abs(val) >= 1_000_000:
                    return f"{val / 1_000_000:,.2f}M"
                if isinstance(val, float) and not val.is_integer():
                    return f"{val:,.2f}"
                return f"{int(val):,}"
            return str(val)

        if role == Qt.TextAlignmentRole:
            if isinstance(val, (int, float)) and col_name not in ("Type ID", "Region ID"):
                return int(Qt.AlignRight | Qt.AlignVCenter)
            return int(Qt.AlignLeft | Qt.AlignVCenter)

        if role == Qt.ForegroundRole:
            s_val = str(val)
            if "BULLISH" in s_val or "BUY" in s_val or "BREAKOUT" in s_val:
                return QBrush(QColor(pal["positive"]))
            if "NERF" in s_val or "OVERBOUGHT" in s_val:
                return QBrush(QColor(pal["negative"]))
            if col_name.startswith("Sell Prob") and isinstance(val, (int, float)):
                if val >= 75.0:
                    return QBrush(QColor(pal["positive"]))
                if val >= 45.0:
                    return QBrush(QColor(pal["warning"]))
                return QBrush(QColor(pal["negative"]))
            if col_name == "Time-to-Profit (Days)" and isinstance(val, (int, float)):
                if val <= 3.0:
                    return QBrush(QColor(pal["positive"]))
                if val <= 10.0:
                    return QBrush(QColor(pal["accent"]))
                return QBrush(QColor(pal["warning"]))
            if col_name in (
                "Net Margin %",
                "Expected Net ROI %",
                "Net ROI %",
                "Risk-Adj ISK / Day",
                "Batch Profit (ISK)",
            ):
                if isinstance(val, (int, float)):
                    return QBrush(QColor(pal["positive"]) if val > 0 else QColor(pal["negative"]))
            if col_name == "Patch Catalyst" and s_val != "—":
                return QBrush(QColor(pal["warning"]))

        return None


class NumericSortFilterProxy(QSortFilterProxyModel):
    def __init__(self) -> None:
        super().__init__()
        self.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.setFilterKeyColumn(-1)

    def lessThan(self, left: QModelIndex, right: QModelIndex) -> bool:
        l_val = self.sourceModel().data(left, Qt.UserRole)
        r_val = self.sourceModel().data(right, Qt.UserRole)
        if isinstance(l_val, (int, float)) and isinstance(r_val, (int, float)):
            return float(l_val) < float(r_val)
        return str(l_val) < str(r_val)