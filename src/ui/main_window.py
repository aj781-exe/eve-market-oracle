import asyncio
import pandas as pd
from PySide6.QtCore import Qt, QStringListModel, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QCompleter,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QStatusBar,
    QTableView,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from src.config import APP_ICON_PATH, FeeProfile, TRADE_HUBS
from src.database import MarketDatabase
from src.esi_client import ESIMarketClient
from src.mer_client import MonthlyEconomicReportClient
from src.patch_scraper import PatchNotesScanner
from src.predictor import MarketAnalyticsEngine
from src.sde_manager import SDEManager
from src.ui.icon_factory import build_app_icon
from src.ui.inspector import ItemInspectorDialog
from src.ui.settings_page import SettingsPage
from src.ui.styles import DARK_STYLESHEET, LIGHT_STYLESHEET
from src.ui.table_model import NumericSortFilterProxy, PandasSpreadsheetModel


class SdeStartupWorker(QThread):
    status = Signal(str)
    catalog_updated = Signal()

    def __init__(self, db: MarketDatabase) -> None:
        super().__init__()
        self.db = db

    def run(self) -> None:
        try:
            sde = SDEManager(self.db, progress_cb=self.status.emit)
            updated, msg = asyncio.run(sde.check_and_update_sde(force=False))
            self.status.emit(msg)
            if updated:
                self.catalog_updated.emit()
        except Exception as exc:
            self.status.emit(f"SDE background check skipped: {exc}")


class SyncWorkerThread(QThread):
    progress = Signal(str)
    partial_ready = Signal()
    finished_sync = Signal(bool, str)

    def __init__(self, db: MarketDatabase, primary_region_id: int) -> None:
        super().__init__()
        self.db = db
        self.primary_region_id = primary_region_id

    def run(self) -> None:
        try:
            asyncio.run(self._run_async())
            self.finished_sync.emit(True, "ESI Market, MER & Patch Notes sync complete.")
        except Exception as exc:
            self.finished_sync.emit(False, f"Sync failed: {exc}")

    async def _run_async(self) -> None:
        esi = ESIMarketClient(
            self.db,
            progress_cb=self.progress.emit,
            partial_ready_cb=self.partial_ready.emit,
        )
        scanner = PatchNotesScanner(self.db, progress_cb=self.progress.emit)
        mer = MonthlyEconomicReportClient(self.db, progress_cb=self.progress.emit)

        await esi.bootstrap_sde_if_needed()

        # Always check for new CCP Patch Notes links & latest EVE Monthly Economic Report on Sync ESI
        patch_task = asyncio.create_task(scanner.scan_recent_patches(max_articles=5))
        mer_task = asyncio.create_task(mer.sync_latest_mer())

        secondary_regions = [
            hub.region_id for hub in TRADE_HUBS.values() if hub.region_id != self.primary_region_id
        ]
        await esi.sync_market_suite(
            primary_region_id=self.primary_region_id,
            secondary_region_ids=secondary_regions,
            patch_type_ids=[],
            max_history_items=150,
        )
        await asyncio.gather(patch_task, mer_task, return_exceptions=True)


class SpreadsheetPage(QWidget):
    def __init__(self, subtitle: str, inspect_callback) -> None:
        super().__init__()
        self.inspect_callback = inspect_callback
        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(10, 10, 10, 10)
        self.main_layout.setSpacing(8)

        toolbar = QHBoxLayout()
        info_lbl = QLabel(subtitle)
        info_lbl.setStyleSheet("color: #94a3b8; font-size: 9.5pt;")
        toolbar.addWidget(info_lbl)
        toolbar.addStretch()

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filter table...")
        self.search_input.setFixedWidth(220)
        toolbar.addWidget(self.search_input)

        export_btn = QPushButton("Export CSV")
        export_btn.clicked.connect(self._export_csv)
        toolbar.addWidget(export_btn)
        self.main_layout.addLayout(toolbar)

        self.model = PandasSpreadsheetModel()
        self.proxy = NumericSortFilterProxy()
        self.proxy.setSourceModel(self.model)

        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSortingEnabled(True)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableView.SelectRows)
        self.table.setSelectionMode(QTableView.SingleSelection)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.Fixed)
        self.table.verticalHeader().setDefaultSectionSize(26)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)

        self.search_input.textChanged.connect(self.proxy.setFilterFixedString)
        self.table.doubleClicked.connect(self._on_double_click)
        self.table.customContextMenuRequested.connect(self._on_context_menu)
        self.main_layout.addWidget(self.table)

    def set_theme(self, theme: str) -> None:
        self.model.set_theme(theme)

    def update_data(self, df: pd.DataFrame) -> None:
        prev_cols = list(self.model.dataframe().columns)
        self.model.set_dataframe(df)
        if list(df.columns) != prev_cols and not df.empty:
            self.table.resizeColumnsToContents()
            for col in range(self.model.columnCount()):
                if self.table.columnWidth(col) > 290:
                    self.table.setColumnWidth(col, 290)

    def _get_row_dict(self, proxy_index) -> dict | None:
        if not proxy_index.isValid():
            return None
        src_row = self.proxy.mapToSource(proxy_index).row()
        df = self.model.dataframe()
        if df.empty or src_row >= len(df):
            return None
        return df.iloc[src_row].to_dict()

    def _on_double_click(self, proxy_index) -> None:
        row = self._get_row_dict(proxy_index)
        if row and "Type ID" in row:
            name = str(row.get("Item Name") or row.get("item_name") or f"Type {row['Type ID']}")
            self.inspect_callback(int(row["Type ID"]), name)

    def _on_context_menu(self, pos) -> None:
        idx = self.table.indexAt(pos)
        row = self._get_row_dict(idx)
        if not row:
            return
        menu = QMenu(self)
        copy_act = QAction("Copy Item Name (for EVE Quickbar)", self)
        inspect_act = QAction("Inspect Historical Chart & Orderbook", self)

        item_name = str(row.get("Item Name") or row.get("item_name") or "")
        copy_act.triggered.connect(lambda: QApplication.clipboard().setText(item_name))
        if "Type ID" in row:
            inspect_act.triggered.connect(lambda: self.inspect_callback(int(row["Type ID"]), item_name))
            menu.addAction(inspect_act)
        if item_name:
            menu.addAction(copy_act)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _export_csv(self) -> None:
        df = self.model.dataframe()
        if df.empty:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Save Spreadsheet CSV", "eve_market_export.csv", "CSV (*.csv)")
        if path:
            df.to_csv(path, index=False)


class PatchNotesPage(SpreadsheetPage):
    """Tab 5: Displays matched CCP Patch Notes plus a full-text snippet reader pane below the table."""

    def __init__(self, subtitle: str, inspect_callback) -> None:
        super().__init__(subtitle, inspect_callback)
        self._current_patch_url = ""

        # Allow multi-line wrapped rows so full snippets can also be read right inside the grid
        self.table.setWordWrap(True)
        self.table.setTextElideMode(Qt.ElideNone)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)

        # Remove table from main_layout and place it inside a QSplitter above the Full Snippet Reader
        self.main_layout.removeWidget(self.table)

        splitter = QSplitter(Qt.Vertical)
        splitter.addWidget(self.table)

        reader_box = QFrame()
        reader_box.setObjectName("KpiCard")
        r_layout = QVBoxLayout(reader_box)
        r_layout.setContentsMargins(10, 8, 10, 8)
        r_layout.setSpacing(6)

        hdr = QHBoxLayout()
        self.snippet_header_lbl = QLabel("<b>Full Patch Note Entry:</b> Select any item row above to read the complete patch note text.")
        self.snippet_header_lbl.setStyleSheet("color: #38bdf8;")
        hdr.addWidget(self.snippet_header_lbl)
        hdr.addStretch()

        self.open_link_btn = QPushButton("Open Patch Note Link")
        self.open_link_btn.setEnabled(False)
        self.open_link_btn.clicked.connect(self._open_current_url)
        hdr.addWidget(self.open_link_btn)
        r_layout.addLayout(hdr)

        self.snippet_reader = QTextBrowser()
        self.snippet_reader.setOpenExternalLinks(True)
        self.snippet_reader.setMinimumHeight(130)
        r_layout.addWidget(self.snippet_reader)

        splitter.addWidget(reader_box)
        splitter.setSizes([430, 190])
        self.main_layout.addWidget(splitter)

        self.table.selectionModel().currentRowChanged.connect(self._on_row_selected)

    def update_data(self, df: pd.DataFrame) -> None:
        super().update_data(df)
        if not df.empty:
            self.table.setColumnWidth(0, 100)  # Patch Date
            self.table.setColumnWidth(1, 230)  # Patch Title
            self.table.setColumnWidth(2, 75)   # Type ID
            self.table.setColumnWidth(3, 210)  # Item Name
            self.table.setColumnWidth(4, 175)  # Impact
            self.table.setColumnWidth(5, 85)   # Multiplier
            self.table.setColumnWidth(6, 520)  # Patch Note Snippet
            self.table.resizeRowsToContents()
            self.table.selectRow(0)
            self._display_row(df.iloc[0].to_dict())
        else:
            self._current_patch_url = ""
            self.open_link_btn.setEnabled(False)
            self.snippet_reader.setPlainText("No patch note entries cached yet. Click 'Sync ESI' to scan CCP patch notes.")

    def _on_row_selected(self, current, _previous) -> None:
        row = self._get_row_dict(current)
        if row:
            self._display_row(row)

    def _display_row(self, row: dict) -> None:
        item_name = str(row.get("Item Name", ""))
        patch_title = str(row.get("Patch Title", ""))
        patch_date = str(row.get("Patch Date", ""))
        impact = str(row.get("Impact", ""))
        snippet = str(row.get("Patch Note Snippet", ""))
        url = str(row.get("Patch URL", ""))

        self._current_patch_url = url
        self.open_link_btn.setEnabled(bool(url))
        self.snippet_header_lbl.setText(
            f"<b>{item_name}</b> &nbsp;|&nbsp; {patch_title} ({patch_date}) &nbsp;|&nbsp; <i>{impact}</i>"
        )
        self.snippet_reader.setPlainText(snippet)

    def _open_current_url(self) -> None:
        if self._current_patch_url:
            QDesktopServices.openUrl(QUrl(self._current_patch_url))


class MainWindow(QMainWindow):
    def __init__(self, db: MarketDatabase) -> None:
        super().__init__()
        self.db = db
        self.fee_profile = FeeProfile()
        self.current_theme = "Dark"
        self.sync_thread: SyncWorkerThread | None = None
        self.sde_thread: SdeStartupWorker | None = None
        self._name_to_id: dict[str, int] = {}
        self._syncing_controls = False

        self._recompute_timer = QTimer(self)
        self._recompute_timer.setSingleShot(True)
        self._recompute_timer.setInterval(200)
        self._recompute_timer.timeout.connect(self.recompute_analytics)

        self._load_saved_preferences()

        self.setWindowTitle("EVE Market Oracle — ESI Predictive Trading & Market Workbench")
        self.setWindowIcon(build_app_icon(APP_ICON_PATH))
        self.resize(1480, 880)

        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Row 1: Top Control Bar
        top_bar = QFrame()
        top_bar.setObjectName("TopBar")
        top_layout = QHBoxLayout(top_bar)
        top_layout.setContentsMargins(12, 8, 14, 8)
        top_layout.setSpacing(8)

        self.cog_btn = QPushButton("⚙")
        self.cog_btn.setObjectName("CogButton")
        self.cog_btn.setCheckable(True)
        self.cog_btn.setToolTip("Settings & Formulae")
        self.cog_btn.toggled.connect(self._toggle_settings_view)
        top_layout.addWidget(self.cog_btn)

        brand = QLabel("<b>EVE MARKET ORACLE</b>")
        brand.setStyleSheet("font-size: 11.5pt; color: #38bdf8; letter-spacing: 1px; margin-right: 4px;")
        top_layout.addWidget(brand)

        top_layout.addWidget(QLabel("Hub:"))
        self.hub_combo = QComboBox()
        for hub_label in TRADE_HUBS.keys():
            self.hub_combo.addItem(hub_label)
        self.hub_combo.currentIndexChanged.connect(self.recompute_analytics)
        top_layout.addWidget(self.hub_combo)

        top_layout.addWidget(QLabel("Skill:"))
        self.skill_select_combo = QComboBox()
        self.skill_select_combo.addItems(["Accounting", "Broker Relations", "Adv. Broker Relations"])
        self.skill_select_combo.currentTextChanged.connect(self._on_selected_skill_changed)
        top_layout.addWidget(self.skill_select_combo)

        top_layout.addWidget(QLabel("Lvl:"))
        self.skill_level_spin = QSpinBox()
        self.skill_level_spin.setRange(0, 5)
        self.skill_level_spin.setFixedWidth(54)
        self.skill_level_spin.setValue(self.fee_profile.accounting_level)
        self.skill_level_spin.valueChanged.connect(self._on_skill_level_changed)
        top_layout.addWidget(self.skill_level_spin)

        top_layout.addWidget(QLabel("Faction:"))
        self.faction_input = QDoubleSpinBox()
        self.faction_input.setRange(-10.0, 10.0)
        self.faction_input.setDecimals(2)
        self.faction_input.setSingleStep(0.5)
        self.faction_input.setFixedWidth(74)
        self.faction_input.setValue(self.fee_profile.faction_standing)
        self.faction_input.setToolTip("Type station Faction standing (-10.00 to +10.00)")
        self.faction_input.valueChanged.connect(self._on_standing_typed)
        top_layout.addWidget(self.faction_input)

        top_layout.addWidget(QLabel("Corp:"))
        self.corp_input = QDoubleSpinBox()
        self.corp_input.setRange(-10.0, 10.0)
        self.corp_input.setDecimals(2)
        self.corp_input.setSingleStep(0.5)
        self.corp_input.setFixedWidth(74)
        self.corp_input.setValue(self.fee_profile.corp_standing)
        self.corp_input.setToolTip("Type station Corporation standing (-10.00 to +10.00)")
        self.corp_input.valueChanged.connect(self._on_standing_typed)
        top_layout.addWidget(self.corp_input)

        top_layout.addStretch()

        self.sync_btn = QPushButton("Sync ESI")
        self.sync_btn.setObjectName("PrimaryButton")
        self.sync_btn.setMinimumWidth(112)
        self.sync_btn.clicked.connect(self.start_live_sync)
        top_layout.addWidget(self.sync_btn)

        root.addWidget(top_bar)

        # Row 2: Clean 'Search' Bar + Horizon & Effective Tax Readout
        search_bar = QFrame()
        search_bar.setObjectName("SearchBar")
        s_layout = QHBoxLayout(search_bar)
        s_layout.setContentsMargins(14, 7, 14, 7)
        s_layout.setSpacing(10)

        self.global_search_input = QLineEdit()
        self.global_search_input.setPlaceholderText("Search")
        self.global_search_input.setMinimumWidth(380)
        self.global_search_input.returnPressed.connect(self._on_global_module_search)

        self.completer_model = QStringListModel()
        self.completer = QCompleter(self.completer_model, self)
        self.completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.completer.setFilterMode(Qt.MatchContains)
        self.completer.setMaxVisibleItems(14)
        self.completer.activated.connect(self._on_completer_selected)
        self.global_search_input.setCompleter(self.completer)
        s_layout.addWidget(self.global_search_input)

        self.all_margins_chk = QCheckBox("Show All Items (Ignore Min Vol & Margin)")
        self.all_margins_chk.toggled.connect(self.recompute_analytics)
        s_layout.addWidget(self.all_margins_chk)

        s_layout.addStretch()

        s_layout.addWidget(QLabel("Sell Horizon (Days):"))
        self.horizon_spin = QSpinBox()
        self.horizon_spin.setRange(1, 30)
        self.horizon_spin.setValue(int(self.db.get_meta("horizon_days", "7") or "7"))
        self.horizon_spin.valueChanged.connect(self._on_horizon_changed)
        s_layout.addWidget(self.horizon_spin)

        for spin in (self.skill_level_spin, self.faction_input, self.corp_input, self.horizon_spin):
            spin.setKeyboardTracking(False)

        self.fee_badge = QLabel()
        self.fee_badge.setStyleSheet("color: #34d399; font-weight: 600;")
        s_layout.addWidget(self.fee_badge)

        root.addWidget(search_bar)

        # Stacked View: Page 0 = Market Workbench, Page 1 = Settings & Formulae
        self.main_stack = QStackedWidget()

        workbench = QWidget()
        wb_layout = QVBoxLayout(workbench)
        wb_layout.setContentsMargins(0, 0, 0, 0)
        wb_layout.setSpacing(0)

        # KPI Strip (4 Cards: Top Risk-Adj ISK/Day, Best Margins, Best Profit / Time-to-Profit, Top Regional Haul Batch)
        kpi_wrap = QWidget()
        kpi_layout = QHBoxLayout(kpi_wrap)
        kpi_layout.setContentsMargins(14, 10, 14, 6)
        kpi_layout.setSpacing(12)

        self.kpi_top_opp = self._make_kpi_card("Top Risk-Adj ISK / Day", "—")
        self.kpi_best_margins = self._make_kpi_card("Best Margins", "—")
        self.kpi_best_profit_ttp = self._make_kpi_card("Best Profit / Time-to-Profit", "—")
        self.kpi_best_haul = self._make_kpi_card("Top Regional Haul Batch", "—")

        for card, _ in (
            self.kpi_top_opp,
            self.kpi_best_margins,
            self.kpi_best_profit_ttp,
            self.kpi_best_haul,
        ):
            kpi_layout.addWidget(card)
        wb_layout.addWidget(kpi_wrap)

        # 5 Trading Tabs
        self.tabs = QTabWidget()

        self.page_margin = SpreadsheetPage(
            "Margin Finder: Station spreads net of Sales Tax & Broker Fees (filtered by Min Daily Volume in Settings).",
            self.open_inspector,
        )
        self.page_trends = SpreadsheetPage(
            "Undervalued Trend Predictor: Multi-horizon (365d/90d/30d/7d) Ridge regression + EVE Monthly Economic Report ISK adjustment.",
            self.open_inspector,
        )
        self.page_hauling = SpreadsheetPage(
            "Regional Arbitrage: Cross-hub spreads, ISK/m³ cargo density, Sell Prob % & destination Time-to-Profit.",
            self.open_inspector,
        )
        self.page_hubs = SpreadsheetPage(
            "Market Hub Metrics: Live orderbook depth and buy/sell liquidity ratios across major New Eden trade hubs.",
            self.open_inspector,
        )
        self.page_patches = PatchNotesPage(
            "Patch Notes: Checked automatically on every Sync ESI press. Select any row to read the full patch note entry.",
            self.open_inspector,
        )

        self.tabs.addTab(self.page_margin, "1. Margin Finder (Station)")
        self.tabs.addTab(self.page_trends, "2. Trend & Swing Predictor")
        self.tabs.addTab(self.page_hauling, "3. Regional Arbitrage (Hauling)")
        self.tabs.addTab(self.page_hubs, "4. Market Hub Metrics")
        self.tabs.addTab(self.page_patches, "5. Patch Notes")

        tab_container = QWidget()
        tab_v = QVBoxLayout(tab_container)
        tab_v.setContentsMargins(14, 4, 14, 10)
        tab_v.addWidget(self.tabs)
        wb_layout.addWidget(tab_container)

        self.page_settings = SettingsPage(self.fee_profile)
        self.page_settings.theme_combo.setCurrentText(self.current_theme)
        self.page_settings.theme_changed.connect(self.apply_theme)
        self.page_settings.settings_updated.connect(self._on_settings_updated)
        self.page_settings.close_requested.connect(lambda: self.cog_btn.setChecked(False))

        for spin in (
            self.page_settings.min_vol_spin,
            self.page_settings.acc_spin,
            self.page_settings.br_spin,
            self.page_settings.adv_br_spin,
            self.page_settings.faction_spin,
            self.page_settings.corp_spin,
            self.page_settings.upwell_fee_spin,
        ):
            spin.setKeyboardTracking(False)

        self.main_stack.addWidget(workbench)
        self.main_stack.addWidget(self.page_settings)
        root.addWidget(self.main_stack)

        self.status_bar = QStatusBar()
        self.setStatusBar(self.status_bar)

        self.apply_theme(self.current_theme)
        self._sync_toolbar_from_profile()
        self._update_fee_label()
        self.recompute_analytics()
        self._refresh_search_completer()

        self._start_startup_sde_check()

        if self.db.get_meta("has_live_esi_data", "0") == "1":
            last_sync = self.db.get_meta("last_esi_sync_utc", "Unknown")
            self.status_bar.showMessage(
                f"Loaded persisted ESI market snapshot (Last synced: {last_sync}). Click 'Sync ESI' to refresh."
            )
        else:
            self.status_bar.showMessage("Initial demo dataset loaded — click 'Sync ESI' to fetch live New Eden prices.")

    def _load_saved_preferences(self) -> None:
        self.current_theme = self.db.get_meta("theme", "Dark") or "Dark"
        self.fee_profile.accounting_level = int(self.db.get_meta("accounting_level", "5") or "5")
        self.fee_profile.broker_relations_level = int(self.db.get_meta("broker_relations_level", "5") or "5")
        self.fee_profile.adv_broker_relations_level = int(
            self.db.get_meta("adv_broker_relations_level", "5") or "5"
        )
        self.fee_profile.faction_standing = float(self.db.get_meta("faction_standing", "10.0") or "10.0")
        self.fee_profile.corp_standing = float(self.db.get_meta("corp_standing", "10.0") or "10.0")
        self.fee_profile.use_upwell_structure = self.db.get_meta("use_upwell_structure", "0") == "1"
        self.fee_profile.upwell_owner_fee_pct = float(self.db.get_meta("upwell_owner_fee_pct", "0.5") or "0.5")
        self.fee_profile.min_daily_volume = float(self.db.get_meta("min_daily_volume", "20.0") or "20.0")

    def _save_preferences(self) -> None:
        self.db.set_meta("theme", self.current_theme)
        self.db.set_meta("accounting_level", str(self.fee_profile.accounting_level))
        self.db.set_meta("broker_relations_level", str(self.fee_profile.broker_relations_level))
        self.db.set_meta("adv_broker_relations_level", str(self.fee_profile.adv_broker_relations_level))
        self.db.set_meta("faction_standing", str(self.fee_profile.faction_standing))
        self.db.set_meta("corp_standing", str(self.fee_profile.corp_standing))
        self.db.set_meta("use_upwell_structure", "1" if self.fee_profile.use_upwell_structure else "0")
        self.db.set_meta("upwell_owner_fee_pct", str(self.fee_profile.upwell_owner_fee_pct))
        self.db.set_meta("min_daily_volume", str(self.fee_profile.min_daily_volume))
        self.db.set_meta("horizon_days", str(self.horizon_spin.value()))

    def _start_startup_sde_check(self) -> None:
        sde_local = SDEManager(self.db)
        if sde_local.import_bundled_seed_if_available():
            self._refresh_search_completer()

        self.sde_thread = SdeStartupWorker(self.db)
        self.sde_thread.status.connect(self.status_bar.showMessage)
        self.sde_thread.catalog_updated.connect(self._on_sde_catalog_updated)
        self.sde_thread.start()

    def _on_sde_catalog_updated(self) -> None:
        MarketAnalyticsEngine.invalidate_cache()
        self._refresh_search_completer()
        self.recompute_analytics()

    def _toggle_settings_view(self, checked: bool) -> None:
        self.main_stack.setCurrentIndex(1 if checked else 0)

    @staticmethod
    def _make_kpi_card(title: str, default_val: str) -> tuple[QFrame, QLabel]:
        card = QFrame()
        card.setObjectName("KpiCard")
        v = QVBoxLayout(card)
        v.setContentsMargins(12, 8, 12, 8)
        t_lbl = QLabel(title)
        t_lbl.setObjectName("KpiTitle")
        v_lbl = QLabel(default_val)
        v_lbl.setObjectName("KpiValue")
        v.addWidget(t_lbl)
        v.addWidget(v_lbl)
        return card, v_lbl

    def apply_theme(self, theme_name: str) -> None:
        self.current_theme = theme_name
        app = QApplication.instance()
        if app:
            app.setStyleSheet(LIGHT_STYLESHEET if theme_name == "Light" else DARK_STYLESHEET)
        for page in (self.page_margin, self.page_trends, self.page_hauling, self.page_hubs, self.page_patches):
            page.set_theme(theme_name)
        self._save_preferences()

    def _sync_toolbar_from_profile(self) -> None:
        self._syncing_controls = True
        selected = self.skill_select_combo.currentText()
        if selected == "Accounting":
            self.skill_level_spin.setValue(self.fee_profile.accounting_level)
        elif selected == "Broker Relations":
            self.skill_level_spin.setValue(self.fee_profile.broker_relations_level)
        else:
            self.skill_level_spin.setValue(self.fee_profile.adv_broker_relations_level)

        self.faction_input.setValue(self.fee_profile.faction_standing)
        self.corp_input.setValue(self.fee_profile.corp_standing)
        self.faction_input.setEnabled(not self.fee_profile.use_upwell_structure)
        self.corp_input.setEnabled(not self.fee_profile.use_upwell_structure)
        self._syncing_controls = False

    def _on_selected_skill_changed(self, skill_name: str) -> None:
        self._syncing_controls = True
        if skill_name == "Accounting":
            self.skill_level_spin.setValue(self.fee_profile.accounting_level)
        elif skill_name == "Broker Relations":
            self.skill_level_spin.setValue(self.fee_profile.broker_relations_level)
        else:
            self.skill_level_spin.setValue(self.fee_profile.adv_broker_relations_level)
        self._syncing_controls = False

    def _on_skill_level_changed(self, lvl: int) -> None:
        if self._syncing_controls:
            return
        skill_name = self.skill_select_combo.currentText()
        if skill_name == "Accounting":
            self.fee_profile.accounting_level = lvl
        elif skill_name == "Broker Relations":
            self.fee_profile.broker_relations_level = lvl
        else:
            self.fee_profile.adv_broker_relations_level = lvl

        self.page_settings.refresh_from_profile()
        self._save_preferences()
        self._update_fee_label()
        self._recompute_timer.start()

    def _on_standing_typed(self) -> None:
        if self._syncing_controls:
            return
        self.fee_profile.faction_standing = self.faction_input.value()
        self.fee_profile.corp_standing = self.corp_input.value()
        self.page_settings.refresh_from_profile()
        self._save_preferences()
        self._update_fee_label()
        self._recompute_timer.start()

    def _on_horizon_changed(self) -> None:
        self._save_preferences()
        self._recompute_timer.start()

    def _on_settings_updated(self) -> None:
        self._sync_toolbar_from_profile()
        self._save_preferences()
        self._update_fee_label()
        self._recompute_timer.start()

    def _update_fee_label(self) -> None:
        b_pct = self.fee_profile.broker_fee_rate * 100.0
        s_pct = self.fee_profile.sales_tax_rate * 100.0
        min_v = self.fee_profile.min_daily_volume
        self.fee_badge.setText(f"Broker: {b_pct:.2f}% | Tax: {s_pct:.3f}% | Min Vol: {min_v:.0f}/d")

    def _current_hub(self):
        return TRADE_HUBS[self.hub_combo.currentText()]

    def _refresh_search_completer(self) -> None:
        self._name_to_id = self.db.get_name_to_id_map()
        self.completer_model.setStringList(sorted(self._name_to_id.keys()))

    def _on_completer_selected(self, item_name: str) -> None:
        if item_name in self._name_to_id:
            self.open_inspector(self._name_to_id[item_name], item_name)

    def _on_global_module_search(self) -> None:
        query = self.global_search_input.text().strip()
        if not query:
            return
        if not self._name_to_id:
            self._refresh_search_completer()

        if query in self._name_to_id:
            self.open_inspector(self._name_to_id[query], query)
            return

        q_lower = query.lower()
        matches = [(name, tid) for name, tid in self._name_to_id.items() if q_lower in name.lower()]
        matches.sort(key=lambda pair: (not pair[0].lower().startswith(q_lower), len(pair[0])))

        if matches:
            best_name, best_tid = matches[0]
            self.global_search_input.setText(best_name)
            self.open_inspector(best_tid, best_name)
        else:
            QMessageBox.information(
                self,
                "Item Not Found",
                f"No EVE item matching '{query}' was found in the local SDE database.",
            )

    @staticmethod
    def _format_isk_compact(val: float) -> str:
        abs_v = abs(val)
        if abs_v >= 1_000_000_000:
            return f"{val / 1_000_000_000:,.2f}B"
        if abs_v >= 1_000_000:
            return f"{val / 1_000_000:,.1f}M"
        if abs_v >= 1_000:
            return f"{val / 1_000:,.1f}K"
        return f"{val:,.0f}"

    def recompute_analytics(self) -> None:
        hub = self._current_hub()
        horizon = self.horizon_spin.value()
        include_all = self.all_margins_chk.isChecked()
        engine = MarketAnalyticsEngine(
            self.db,
            self.fee_profile,
            target_horizon_days=horizon,
            include_all_margins=include_all,
        )
        views = engine.build_all_views(hub.region_id, hub.station_id)

        self.page_margin.update_data(views["margin"])
        self.page_trends.update_data(views["trends"])
        self.page_hauling.update_data(views["hauling"])
        self.page_hubs.update_data(views["hubs"])
        self.page_patches.update_data(views["patches"])

        m_df = views["margin"]
        if not m_df.empty:
            # 1. Top Risk-Adj ISK / Day
            top_m = m_df.iloc[0]
            self.kpi_top_opp[1].setText(
                f"{top_m['Item Name'][:20]} ({self._format_isk_compact(top_m['Risk-Adj ISK / Day'])}/d | {top_m['Time-to-Profit (Days)']}d)"
            )

            # 2. Best Margins (highest Net Margin % among liquid items)
            best_margin_row = m_df.sort_values(by="Net Margin %", ascending=False).iloc[0]
            self.kpi_best_margins[1].setText(
                f"{best_margin_row['Item Name'][:20]} ({best_margin_row['Net Margin %']:.1f}% | {self._format_isk_compact(best_margin_row['Net Profit / Unit'])}/u)"
            )

            # 3. Best Profit / Time-to-Profit (fastest high-profit velocity)
            ttp_safe = m_df["Time-to-Profit (Days)"].clip(lower=0.25)
            velocity_score = m_df["Risk-Adj ISK / Day"] / ttp_safe
            best_vel_row = m_df.iloc[int(velocity_score.idxmax())]
            self.kpi_best_profit_ttp[1].setText(
                f"{best_vel_row['Item Name'][:20]} ({self._format_isk_compact(best_vel_row['Risk-Adj ISK / Day'])}/d in {best_vel_row['Time-to-Profit (Days)']}d)"
            )
        else:
            self.kpi_top_opp[1].setText("—")
            self.kpi_best_margins[1].setText("—")
            self.kpi_best_profit_ttp[1].setText("—")

        # 4. Top Regional Haul Batch
        if not views["hauling"].empty:
            top_h = views["hauling"].iloc[0]
            self.kpi_best_haul[1].setText(
                f"{top_h['Item Name'][:18]} -> {top_h['Destination Hub']} ({self._format_isk_compact(top_h['Batch Profit (ISK)'])} | {top_h['Time-to-Profit (Days)']}d)"
            )
        else:
            self.kpi_best_haul[1].setText("—")

    def start_live_sync(self) -> None:
        if self.sync_thread and self.sync_thread.isRunning():
            return
        hub = self._current_hub()
        self.sync_btn.setEnabled(False)
        self.sync_btn.setText("Syncing...")
        self.sync_thread = SyncWorkerThread(self.db, hub.region_id)
        self.sync_thread.progress.connect(self.status_bar.showMessage)
        self.sync_thread.partial_ready.connect(self._on_partial_sync_ready)
        self.sync_thread.finished_sync.connect(self._on_sync_finished)
        self.sync_thread.start()

    def _on_partial_sync_ready(self) -> None:
        MarketAnalyticsEngine.invalidate_cache()
        self.recompute_analytics()

    def _on_sync_finished(self, ok: bool, msg: str) -> None:
        self.sync_btn.setEnabled(True)
        self.sync_btn.setText("Sync ESI")
        if ok:
            self.db.checkpoint()
            MarketAnalyticsEngine.invalidate_cache()
            last_sync = self.db.get_meta("last_esi_sync_utc", "Just now")
            patch_title = self.db.get_meta("latest_patch_note_title", "")
            patch_note_info = f" | Patch: {patch_title[:38]}" if patch_title else ""
            self.status_bar.showMessage(f"{msg} Saved ({last_sync}){patch_note_info}")
            self._refresh_search_completer()
            self.recompute_analytics()
        else:
            self.status_bar.showMessage(msg)
            QMessageBox.warning(self, "ESI Sync Notice", msg)

    def open_inspector(self, type_id: int, item_name: str) -> None:
        hub = self._current_hub()
        dlg = ItemInspectorDialog(
            self.db,
            hub.region_id,
            hub.station_id,
            type_id,
            item_name,
            fee_profile=self.fee_profile,
            horizon_days=self.horizon_spin.value(),
            theme=self.current_theme,
            parent=self,
        )
        dlg.exec()