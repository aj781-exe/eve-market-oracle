import pandas as pd
from PySide6.QtCore import Qt, QPointF
from PySide6.QtGui import QColor, QPainter, QPen, QFont
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from src.config import FeeProfile
from src.database import MarketDatabase
from src.predictor import MarketAnalyticsEngine
from src.ui.styles import THEME_PALETTES


class PriceHistoryCanvas(QWidget):
    def __init__(self, hist_df: pd.DataFrame, theme: str = "Dark") -> None:
        super().__init__()
        self.hist_df = hist_df.tail(60).reset_index(drop=True)
        self.pal = THEME_PALETTES.get(theme, THEME_PALETTES["Dark"])
        self.setMinimumHeight(230)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = self.rect()
        painter.fillRect(rect, QColor(self.pal["chart_bg"]))

        if self.hist_df.empty or len(self.hist_df) < 2:
            painter.setPen(QColor(self.pal["muted"]))
            painter.drawText(rect, Qt.AlignCenter, "No historical ESI series cached for this item yet.")
            return

        pad_l, pad_r, pad_t, pad_b = 75, 25, 25, 35
        w = rect.width() - pad_l - pad_r
        h = rect.height() - pad_t - pad_b

        prices = self.hist_df["average"].to_numpy(dtype=float)
        sma = pd.Series(prices).rolling(14, min_periods=1).mean().to_numpy()

        p_min = min(prices.min(), sma.min()) * 0.98
        p_max = max(prices.max(), sma.max()) * 1.02
        p_span = max(1.0, p_max - p_min)

        painter.setPen(QPen(QColor(self.pal["chart_grid"]), 1))
        painter.setFont(QFont("Consolas", 8))
        for i in range(5):
            y = pad_t + (h * i / 4.0)
            painter.drawLine(pad_l, int(y), pad_l + w, int(y))
            price_tick = p_max - (p_span * i / 4.0)
            label = (
                f"{price_tick/1e9:.2f}B"
                if price_tick >= 1e9
                else f"{price_tick/1e6:.2f}M"
                if price_tick >= 1e6
                else f"{price_tick:,.0f}"
            )
            painter.setPen(QColor(self.pal["chart_text"]))
            painter.drawText(5, int(y + 4), label)
            painter.setPen(QPen(QColor(self.pal["chart_grid"]), 1))

        def to_point(idx: int, val: float) -> QPointF:
            x = pad_l + (w * idx / (len(prices) - 1))
            y = pad_t + h - ((val - p_min) / p_span) * h
            return QPointF(x, y)

        sma_pen = QPen(QColor(self.pal["chart_sma"]), 1.6, Qt.DashLine)
        painter.setPen(sma_pen)
        for i in range(len(sma) - 1):
            painter.drawLine(to_point(i, sma[i]), to_point(i + 1, sma[i + 1]))

        price_pen = QPen(QColor(self.pal["chart_price"]), 2.2)
        painter.setPen(price_pen)
        for i in range(len(prices) - 1):
            painter.drawLine(to_point(i, prices[i]), to_point(i + 1, prices[i + 1]))

        painter.setPen(QColor(self.pal["chart_price"]))
        painter.drawText(pad_l + 10, pad_t + 14, "— Daily Avg Price")
        painter.setPen(QColor(self.pal["chart_sma"]))
        painter.drawText(pad_l + 145, pad_t + 14, "-- 14d Moving Avg")


class ItemInspectorDialog(QDialog):
    def __init__(
        self,
        db: MarketDatabase,
        region_id: int,
        station_id: int,
        type_id: int,
        item_name: str,
        fee_profile: FeeProfile,
        horizon_days: int = 7,
        theme: str = "Dark",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Module & Item Inspector — {item_name} (Type ID: {type_id})")
        self.resize(900, 620)
        pal = THEME_PALETTES.get(theme, THEME_PALETTES["Dark"])

        layout = QVBoxLayout(self)
        header = QLabel(f"<b>{item_name}</b> &nbsp;|&nbsp; Type ID: {type_id} &nbsp;|&nbsp; Region: {region_id}")
        header.setStyleSheet(f"font-size: 12pt; color: {pal['accent']}; padding: 2px 0;")
        layout.addWidget(header)

        # Live Margin & Liquidation Summary Banner (works even for negative/zero margin modules)
        engine = MarketAnalyticsEngine(db, fee_profile, target_horizon_days=horizon_days)
        snap = engine.get_item_snapshot(region_id, station_id, type_id)

        summary_card = QFrame()
        summary_card.setObjectName("KpiCard")
        s_layout = QHBoxLayout(summary_card)
        s_layout.setContentsMargins(12, 8, 12, 8)

        margin_color = pal["positive"] if snap["net_margin_pct"] > 0 else pal["negative"]
        metrics = [
            ("Highest Buy", f"{snap['high_buy']:,.2f} ISK", pal["accent"]),
            ("Lowest Sell", f"{snap['low_sell']:,.2f} ISK", pal["accent"]),
            ("Net Profit / Unit", f"{snap['net_profit']:,.2f} ISK", margin_color),
            ("Net Margin %", f"{snap['net_margin_pct']:.2f}%", margin_color),
            (f"Sell Prob ({horizon_days}d)", f"{snap['sell_prob']:.1f}%", pal["positive"]),
            ("Time-to-Profit", f"{snap['ttp_days']:.1f}d", pal["warning"]),
        ]
        for title, val_str, col in metrics:
            cell = QVBoxLayout()
            t_lbl = QLabel(title)
            t_lbl.setObjectName("KpiTitle")
            v_lbl = QLabel(f"<b>{val_str}</b>")
            v_lbl.setStyleSheet(f"color: {col}; font-size: 10.5pt;")
            cell.addWidget(t_lbl)
            cell.addWidget(v_lbl)
            s_layout.addLayout(cell)

        layout.addWidget(summary_card)

        hist_df = db.load_history_df(region_id, type_id)
        layout.addWidget(PriceHistoryCanvas(hist_df, theme=theme))

        orders_df = db.load_orders_df(region_id)
        item_orders = orders_df[orders_df["type_id"] == type_id]
        sells = item_orders[item_orders["is_buy_order"] == 0].sort_values("price", ascending=True).head(10)
        buys = item_orders[item_orders["is_buy_order"] == 1].sort_values("price", ascending=False).head(10)

        books_layout = QHBoxLayout()
        books_layout.addWidget(self._build_book_table("Top 10 Sell Orders (Lowest)", sells, pal["negative"]))
        books_layout.addWidget(self._build_book_table("Top 10 Buy Orders (Highest)", buys, pal["positive"]))
        layout.addLayout(books_layout)

    @staticmethod
    def _build_book_table(title: str, df: pd.DataFrame, color_hex: str) -> QWidget:
        box = QWidget()
        v = QVBoxLayout(box)
        v.setContentsMargins(0, 4, 0, 0)
        lbl = QLabel(f"<b>{title}</b>")
        lbl.setStyleSheet(f"color: {color_hex};")
        v.addWidget(lbl)

        tbl = QTableWidget(len(df), 3)
        tbl.setHorizontalHeaderLabels(["Price (ISK)", "Remain", "Total"])
        tbl.verticalHeader().setVisible(False)
        for r_idx, (_, row) in enumerate(df.iterrows()):
            tbl.setItem(r_idx, 0, QTableWidgetItem(f"{row['price']:,.2f}"))
            tbl.setItem(r_idx, 1, QTableWidgetItem(f"{int(row['volume_remain']):,}"))
            tbl.setItem(r_idx, 2, QTableWidgetItem(f"{int(row['volume_total']):,}"))
        tbl.resizeColumnsToContents()
        v.addWidget(tbl)
        return box