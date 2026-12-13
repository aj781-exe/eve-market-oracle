from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from src.config import FeeProfile

FORMULAE_HTML = """
<style>
  body { font-family: "Segoe UI", sans-serif; line-height: 1.5; }
  h3 { color: #38bdf8; margin-top: 14px; margin-bottom: 4px; }
  code { font-family: "Consolas", monospace; font-weight: bold; }
  .eq { padding: 6px 10px; border-left: 3px solid #0284c7; margin: 6px 0; font-family: "Consolas", monospace; }
</style>

<h3>1. Taxes, Broker Fees &amp; Relist Drag</h3>
<div class="eq">
  Sales Tax Rate = 7.5% &times; (1 &minus; 0.11 &times; Accounting_Level) &nbsp;[3.375% at Level V]<br>
  NPC Broker Fee = max(1.0%, 3.0% &minus; 0.3% &times; Broker_Relations &minus; 0.03% &times; Faction_Standing &minus; 0.02% &times; Corp_Standing)<br>
  Upwell Broker Fee = 0.50% (SCC Surcharge) + Structure_Owner_Fee%<br>
  Relist Multiplier = max(0.20, 1.0 &minus; (0.50 + 0.06 &times; Adv_Broker_Relations)) &nbsp;[80% discount at Level V]
</div>

<h3>2. Station Trading Net Margin, Volume Filter &amp; Risk-Adjusted Profit</h3>
<div class="eq">
  Liquidity Filter: Est_Daily_Volume &ge; Min_Daily_Volume (default 20 units/day)<br>
  Buy Acquisition Cost = Highest_Buy &times; (1 + Broker_Fee)<br>
  Est. Relist Drag = Lowest_Sell &times; Broker_Fee &times; Relist_Multiplier &times; min(3.0, Competitors / 15)<br>
  Net Sell Revenue = Lowest_Sell &times; (1 &minus; Broker_Fee &minus; Sales_Tax) &minus; Est_Relist_Drag<br>
  Net Profit / Unit = Net_Sell_Revenue &minus; Buy_Acquisition_Cost<br>
  Net Margin % = (Net_Profit_Per_Unit / Buy_Acquisition_Cost) &times; 100<br>
  Risk-Adj ISK / Day = Net_Profit_Per_Unit &times; Daily_Capture_Units &times; Patch_Multiplier &times; Sell_Prob(H)
</div>

<h3>3. Sell-Through Probability &amp; Time-to-Profit (Days)</h3>
<div class="eq">
  Competitive Capture Share (s) = clip(0.35 / (1 + 0.06 &times; Competitors), 0.05, 0.45)<br>
  Daily Fill Mean (&mu;_fill) = Daily_Volume_30d_Avg &times; s<br>
  Time-to-Profit (Days) = ((Queue_Units + Lot_Units) / &mu;_fill) &times; (1 + 0.30 &times; (&sigma;_vol / &mu;_vol))<br>
  Sell Prob (H days) % = Active_Day_Ratio &times; &Phi;( (H &times; &mu;_fill &minus; (Queue_Units + Lot_Units)) / (&radic;H &times; &sigma;_fill) ) &times; 100
</div>

<h3>4. Predictive Trend, Mean-Reversion Half-Life &amp; Momentum</h3>
<div class="eq">
  Bollinger Z-Score = (Current_Sell &minus; SMA_30d) / StdDev_30d<br>
  EMA Momentum % = ((EMA_7d &minus; EMA_21d) / EMA_21d) &times; 100<br>
  AR(1) Autocorrelation (&phi;) = corr(Price_t &minus; SMA_30d, Price_{t&minus;1} &minus; SMA_30d)<br>
  Ornstein&ndash;Uhlenbeck Half-Life (Days) = &minus;ln(2) / ln(&phi;)<br>
  Expected Swing Net ROI % = ((Target_Exit &times; (1 &minus; Broker_Fee &minus; Sales_Tax)) / (Entry_Bid &times; (1 + Broker_Fee)) &minus; 1) &times; 100
</div>

<h3>5. Regional Arbitrage (Hauling)</h3>
<div class="eq">
  Net Destination Revenue = Dest_Lowest_Sell &times; (1 &minus; Broker_Fee &minus; Sales_Tax)<br>
  Net Profit / Unit = Net_Destination_Revenue &minus; Source_Lowest_Sell<br>
  ISK / m&sup3; = Net_Profit_Per_Unit / Packaged_Volume_m3<br>
  Haul Time-to-Profit (Days) = 0.25 (Transit) + Destination_Liquidation_Days
</div>
"""


class SettingsPage(QWidget):
    theme_changed = Signal(str)
    settings_updated = Signal()
    close_requested = Signal()

    def __init__(self, fee_profile: FeeProfile) -> None:
        super().__init__()
        self.fee_profile = fee_profile
        self._syncing_ui = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)

        top_nav = QHBoxLayout()
        title_lbl = QLabel("<b>Settings, Market Filters &amp; Formulae</b>")
        title_lbl.setStyleSheet("font-size: 12pt; color: #38bdf8;")
        top_nav.addWidget(title_lbl)
        top_nav.addStretch()

        back_btn = QPushButton("← Back to Market Tables")
        back_btn.setObjectName("PrimaryButton")
        back_btn.clicked.connect(self.close_requested.emit)
        top_nav.addWidget(back_btn)
        outer.addLayout(top_nav)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setSpacing(14)

        # 1. Appearance & Market Liquidity Filter
        general_group = QGroupBox("Appearance & Market Liquidity Filters")
        general_form = QFormLayout(general_group)

        self.theme_combo = QComboBox()
        self.theme_combo.addItems(["Dark", "Light"])
        self.theme_combo.setFixedWidth(200)
        self.theme_combo.currentTextChanged.connect(self.theme_changed.emit)

        self.min_vol_spin = QDoubleSpinBox()
        self.min_vol_spin.setRange(0.0, 1_000_000.0)
        self.min_vol_spin.setDecimals(1)
        self.min_vol_spin.setSingleStep(5.0)
        self.min_vol_spin.setSuffix(" units/day")
        self.min_vol_spin.setValue(self.fee_profile.min_daily_volume)
        self.min_vol_spin.setFixedWidth(200)
        self.min_vol_spin.valueChanged.connect(self._on_control_changed)

        general_form.addRow("Application Color Theme:", self.theme_combo)
        general_form.addRow("Min Daily Volume (Margin List):", self.min_vol_spin)
        layout.addWidget(general_group)

        # 2. Granular Character Skills & Standings
        skills_group = QGroupBox("Character Trading Skills & Station Fees")
        skills_form = QFormLayout(skills_group)

        self.acc_spin = QSpinBox()
        self.acc_spin.setRange(0, 5)
        self.acc_spin.setValue(self.fee_profile.accounting_level)
        self.acc_spin.setFixedWidth(130)

        self.br_spin = QSpinBox()
        self.br_spin.setRange(0, 5)
        self.br_spin.setValue(self.fee_profile.broker_relations_level)
        self.br_spin.setFixedWidth(130)

        self.adv_br_spin = QSpinBox()
        self.adv_br_spin.setRange(0, 5)
        self.adv_br_spin.setValue(self.fee_profile.adv_broker_relations_level)
        self.adv_br_spin.setFixedWidth(130)

        self.faction_spin = QDoubleSpinBox()
        self.faction_spin.setRange(-10.0, 10.0)
        self.faction_spin.setDecimals(2)
        self.faction_spin.setSingleStep(0.25)
        self.faction_spin.setValue(self.fee_profile.faction_standing)
        self.faction_spin.setFixedWidth(130)

        self.corp_spin = QDoubleSpinBox()
        self.corp_spin.setRange(-10.0, 10.0)
        self.corp_spin.setDecimals(2)
        self.corp_spin.setSingleStep(0.25)
        self.corp_spin.setValue(self.fee_profile.corp_standing)
        self.corp_spin.setFixedWidth(130)

        self.upwell_chk = QCheckBox("Trade from Player-Owned Upwell Structure (ignores NPC standings)")
        self.upwell_chk.setChecked(self.fee_profile.use_upwell_structure)

        self.upwell_fee_spin = QDoubleSpinBox()
        self.upwell_fee_spin.setRange(0.0, 5.0)
        self.upwell_fee_spin.setSingleStep(0.1)
        self.upwell_fee_spin.setSuffix(" %")
        self.upwell_fee_spin.setValue(self.fee_profile.upwell_owner_fee_pct)
        self.upwell_fee_spin.setFixedWidth(130)

        self.effective_lbl = QLabel()
        self.effective_lbl.setStyleSheet("font-weight: 700; color: #38bdf8;")

        for w in (
            self.acc_spin,
            self.br_spin,
            self.adv_br_spin,
            self.faction_spin,
            self.corp_spin,
            self.upwell_fee_spin,
        ):
            w.valueChanged.connect(self._on_control_changed)
        self.upwell_chk.toggled.connect(self._on_control_changed)

        skills_form.addRow("Accounting Level (0–5):", self.acc_spin)
        skills_form.addRow("Broker Relations Level (0–5):", self.br_spin)
        skills_form.addRow("Advanced Broker Relations (0–5):", self.adv_br_spin)
        skills_form.addRow("Station Faction Standing (-10 to +10):", self.faction_spin)
        skills_form.addRow("Station Corp Standing (-10 to +10):", self.corp_spin)
        skills_form.addRow("", self.upwell_chk)
        skills_form.addRow("Upwell Structure Owner Tax:", self.upwell_fee_spin)
        skills_form.addRow("Effective Rates:", self.effective_lbl)
        layout.addWidget(skills_group)

        # 3. See Formulae Section
        formula_group = QGroupBox("See Formulae")
        formula_v = QVBoxLayout(formula_group)

        header_row = QHBoxLayout()
        desc = QLabel("Mathematical equations and tax assumptions used across all trading calculators:")
        header_row.addWidget(desc)
        header_row.addStretch()

        self.toggle_formula_btn = QPushButton("Hide Formulae")
        self.toggle_formula_btn.setCheckable(True)
        self.toggle_formula_btn.setChecked(True)
        self.toggle_formula_btn.toggled.connect(self._toggle_formula_visibility)
        header_row.addWidget(self.toggle_formula_btn)
        formula_v.addLayout(header_row)

        self.formula_browser = QTextBrowser()
        self.formula_browser.setHtml(FORMULAE_HTML)
        self.formula_browser.setMinimumHeight(340)
        formula_v.addWidget(self.formula_browser)
        layout.addWidget(formula_group)

        layout.addStretch()
        scroll.setWidget(container)
        outer.addWidget(scroll)
        self.refresh_from_profile()

    def _toggle_formula_visibility(self, visible: bool) -> None:
        self.formula_browser.setVisible(visible)
        self.toggle_formula_btn.setText("Hide Formulae" if visible else "Show Formulae")

    def refresh_from_profile(self) -> None:
        self._syncing_ui = True
        self.min_vol_spin.setValue(self.fee_profile.min_daily_volume)
        self.acc_spin.setValue(self.fee_profile.accounting_level)
        self.br_spin.setValue(self.fee_profile.broker_relations_level)
        self.adv_br_spin.setValue(self.fee_profile.adv_broker_relations_level)
        self.faction_spin.setValue(self.fee_profile.faction_standing)
        self.corp_spin.setValue(self.fee_profile.corp_standing)
        self.upwell_chk.setChecked(self.fee_profile.use_upwell_structure)
        self.upwell_fee_spin.setValue(self.fee_profile.upwell_owner_fee_pct)
        self.faction_spin.setEnabled(not self.fee_profile.use_upwell_structure)
        self.corp_spin.setEnabled(not self.fee_profile.use_upwell_structure)
        self.upwell_fee_spin.setEnabled(self.fee_profile.use_upwell_structure)
        self._update_effective_label()
        self._syncing_ui = False

    def _on_control_changed(self) -> None:
        if self._syncing_ui:
            return
        self.fee_profile.min_daily_volume = self.min_vol_spin.value()
        self.fee_profile.accounting_level = self.acc_spin.value()
        self.fee_profile.broker_relations_level = self.br_spin.value()
        self.fee_profile.adv_broker_relations_level = self.adv_br_spin.value()
        self.fee_profile.faction_standing = self.faction_spin.value()
        self.fee_profile.corp_standing = self.corp_spin.value()
        self.fee_profile.use_upwell_structure = self.upwell_chk.isChecked()
        self.fee_profile.upwell_owner_fee_pct = self.upwell_fee_spin.value()

        self.faction_spin.setEnabled(not self.fee_profile.use_upwell_structure)
        self.corp_spin.setEnabled(not self.fee_profile.use_upwell_structure)
        self.upwell_fee_spin.setEnabled(self.fee_profile.use_upwell_structure)
        self._update_effective_label()
        self.settings_updated.emit()

    def _update_effective_label(self) -> None:
        b = self.fee_profile.broker_fee_rate * 100.0
        t = self.fee_profile.sales_tax_rate * 100.0
        r = (1.0 - self.fee_profile.relist_multiplier) * 100.0
        self.effective_lbl.setText(
            f"Broker Fee: {b:.2f}%   |   Sales Tax: {t:.3f}%   |   Relist Discount: {r:.0f}%"
        )