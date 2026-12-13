================================================================================
EVE MARKET ORACLE (v1.1.0)
Open-Source Predictive Market Workbench & Trading Analyzer for EVE Online
================================================================================

1. OVERVIEW
--------------------------------------------------------------------------------
EVE Market Oracle is a standalone desktop market analysis application modeled
on Adam4EVE's multi-view spreadsheet workflow. It combines live EVE Stable
Infrastructure (ESI) orderbooks, historical daily market data, statistical
price-trend modeling, liquidation probability estimates, and EVE Online patch
note scanning in a single windowed interface.

2. KEY FEATURES
--------------------------------------------------------------------------------
* Tab 1 - Margin Finder (Station Trading):
  Calculates station buy-to-sell spreads after Sales Tax, Broker Fees, and
  estimated order-relist drag, ranked by Risk-Adjusted ISK / Day.

* Tab 2 - Trend & Swing Predictor:
  Uses 30-day Bollinger Z-scores, 7d/21d Exponential Moving Averages (EMA),
  and Ornstein-Uhlenbeck AR(1) mean-reversion half-life estimates to flag dip
  buys, momentum breakouts, overbought exits, and patch-driven opportunities.

* Tab 3 - Regional Arbitrage (Hauling):
  Compares lowest sell prices from your selected source hub against Jita,
  Amarr, Dodixie, Rens, and Hek, computing net ROI %, ISK/m3 cargo density,
  and destination sell-through times.

* Tab 4 - Market Hub Metrics:
  Summarizes active buy/sell order counts, unique listed items, total ISK
  orderbook depth, and buy-to-sell liquidity ratios across major trade hubs.

* Tab 5 - Patch Notes Catalysts:
  Scans official EVE Online patch notes for item/module buffs, nerfs, drop-rate
  adjustments, and LP store cost changes, linking matched Type IDs directly to
  market projections.

* Interactive Item Inspector:
  Double-click any item row (or right-click for options) to view a 60-day
  average price & 14-day moving average chart alongside top 10 buy/sell walls.

3. INSTALLATION & RUNNING
--------------------------------------------------------------------------------
Option A: Windows Installer (.exe)
  1. Download EVE-Market-Oracle-Setup-<version>.exe from the GitHub Releases
     page.
  2. Run the installer and launch "EVE Market Oracle" from your Start Menu or
     Desktop shortcut.
  3. Local database and cache files are stored automatically in:
     %LOCALAPPDATA%\EVE Market Oracle\data\

Option B: Running from Python Source (Windows / macOS / Linux)
  1. Ensure Python 3.11 or newer is installed.
  2. Open a terminal in the repository root and run:
       python -m venv .venv
       .venv\Scripts\activate      (macOS/Linux: source .venv/bin/activate)
       pip install -r requirements.txt
       python main.py

4. TRADING METRICS & MODEL ASSUMPTIONS
--------------------------------------------------------------------------------
* Max-Skill Tax & Fee Defaults:
  - Sales Tax: 3.375% (7.5% base reduced by 55% via Accounting V).
  - NPC Broker Fee: 1.00% at 10.0 Faction & Corp standing (1.50% at 0.0
    standing with Broker Relations V).
  - Upwell Structure Mode: Toggleable in the top toolbar (0.5% SCC surcharge +
    configurable structure owner fee, defaulting to 1.0% total).
  - Relist Drag: Accounts for the 80% modification fee discount from Advanced
    Broker Relations V scaled by competing order density.

* Sell Prob (Hd) % & Time-to-Profit (Days):
  - Models empirical 30-day daily volume mean and standard deviation alongside
    active orderbook competition to estimate realistic daily capture share.
  - Sell Prob (Hd) % estimates the probability of liquidating a standard lot
    within your chosen Sell Horizon (1 to 30 days, adjustable in the top bar).
  - Time-to-Profit (Days) combines order-queue fill time, volume volatility
    buffers, and (for swing/patch trades) expected mean-reversion windows.

5. ESI COMPLIANCE & CACHING
--------------------------------------------------------------------------------
* Uses unversioned ESI routes with the X-Compatibility-Date header.
* Stores ETag headers in SQLite and sends If-None-Match on repeat syncs so
  unchanged orderbook pages return lightweight 304 Not Modified responses.
* Paces historical endpoint requests (~250 req/min) and skips items whose
  daily history was already refreshed within the past 18 hours.

6. DISCLAIMER
--------------------------------------------------------------------------------
EVE Online and all related logos, item names, and data are trademarks of CCP
hf. This open-source tool is not affiliated with or endorsed by CCP Games. All
projected margins, hold durations, and sell-through probabilities are
statistical estimates based on historical and live orderbook snapshots, not
guarantees of in-game ISK returns.
================================================================================