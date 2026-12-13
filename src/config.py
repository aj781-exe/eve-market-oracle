from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import sys

APP_NAME = "EVE Market Oracle"
APP_VERSION = "1.4.0"


def get_bundle_dir() -> Path:
    """Returns PyInstaller _MEIPASS directory when frozen, or project root when running from source."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent.parent


def get_data_dir() -> Path:
    """
    Uses a single persistent %LOCALAPPDATA%\\EVE Market Oracle\\data directory for both
    `python main.py` and `EVEMarketOracle.exe` so your last ESI sync always persists.
    """
    local_app_data = os.environ.get("LOCALAPPDATA")
    base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
    target_dir = base / APP_NAME / "data"
    target_dir.mkdir(parents=True, exist_ok=True)

    legacy_db = Path(__file__).resolve().parent.parent / "data" / "market_oracle.db"
    target_db = target_dir / "market_oracle.db"
    if legacy_db.exists() and not target_db.exists():
        try:
            shutil.copy2(legacy_db, target_db)
        except OSError:
            pass

    return target_dir


BUNDLE_DIR = get_bundle_dir()
DATA_DIR = get_data_dir()
ASSETS_DIR = BUNDLE_DIR / "assets"
BUNDLED_SDE_DB_PATH = ASSETS_DIR / "sde_seed.db"
APP_ICON_PATH = ASSETS_DIR / "app_icon.ico"

ESI_BASE_URL = "https://esi.evetech.net"
ESI_COMPATIBILITY_DATE = "2026-11-19"
USER_AGENT = f"EVE-Market-Oracle/{APP_VERSION} (https://github.com/aj781-exe/eve-market-oracle)"

CCP_SDE_META_URL = "https://sde.evetech.net/tranquility/latest/meta.json"
CCP_SDE_TYPES_JSONL_URL = "https://sde.evetech.net/tranquility/latest/types.jsonl"
FUZZWORK_INV_TYPES_URL = "https://www.fuzzwork.co.uk/dump/latest/invTypes.csv.bz2"

EVE_PATCH_NOTES_INDEX_URL = "https://www.eveonline.com/news/t/patch-notes"
EVE_MER_INDEX_URL = "https://www.eveonline.com/news/t/monthly-economic-report"
EVE_BASE_WEB_URL = "https://www.eveonline.com"


@dataclass(frozen=True)
class TradeHub:
    name: str
    short_name: str
    region_id: int
    station_id: int


TRADE_HUBS: dict[str, TradeHub] = {
    "Jita IV - Moon 4 (The Forge)": TradeHub(
        name="Jita IV - Moon 4 - Caldari Navy Assembly Plant",
        short_name="Jita",
        region_id=10000002,
        station_id=60003760,
    ),
    "Amarr VIII (Domain)": TradeHub(
        name="Amarr VIII (Oris) - Emperor Family Academy",
        short_name="Amarr",
        region_id=10000043,
        station_id=60008494,
    ),
    "Dodixie IX - Moon 20 (Sinq Laison)": TradeHub(
        name="Dodixie IX - Moon 20 - Federation Navy Assembly Plant",
        short_name="Dodixie",
        region_id=10000032,
        station_id=60011866,
    ),
    "Rens VI - Moon 8 (Heimatar)": TradeHub(
        name="Rens VI - Moon 8 - Brutor Tribe Treasury",
        short_name="Rens",
        region_id=10000030,
        station_id=60004588,
    ),
    "Hek VIII - Moon 12 (Metropolis)": TradeHub(
        name="Hek VIII - Moon 12 - Boundless Creation Factory",
        short_name="Hek",
        region_id=10000042,
        station_id=60005686,
    ),
}


@dataclass
class FeeProfile:
    accounting_level: int = 5
    broker_relations_level: int = 5
    adv_broker_relations_level: int = 5
    faction_standing: float = 10.0
    corp_standing: float = 10.0
    use_upwell_structure: bool = False
    upwell_owner_fee_pct: float = 0.5
    min_daily_volume: float = 20.0

    @property
    def sales_tax_rate(self) -> float:
        base_tax = 0.075
        reduction = 0.11 * self.accounting_level
        return base_tax * (1.0 - reduction)

    @property
    def broker_fee_rate(self) -> float:
        if self.use_upwell_structure:
            return (0.5 + self.upwell_owner_fee_pct) / 100.0
        fee = (
            0.03
            - (0.003 * self.broker_relations_level)
            - (0.0003 * self.faction_standing)
            - (0.0002 * self.corp_standing)
        )
        return max(0.01, fee)

    @property
    def relist_multiplier(self) -> float:
        discount = 0.50 + (0.06 * self.adv_broker_relations_level)
        return max(0.20, 1.0 - discount)