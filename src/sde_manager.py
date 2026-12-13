import bz2
import csv
import gzip
import io
import json
import sqlite3
from pathlib import Path
from typing import Callable
import httpx

from src.config import (
    BUNDLED_SDE_DB_PATH,
    CCP_SDE_META_URL,
    CCP_SDE_TYPES_JSONL_URL,
    FUZZWORK_INV_TYPES_URL,
    USER_AGENT,
)
from src.database import MarketDatabase


class SDEManager:
    """
    Manages the built-in EVE Static Data Export (SDE) item catalog:
    1. Imports any bundled offline SQLite seed (assets/sde_seed.db) on first launch.
    2. Checks CCP's sde.evetech.net version metadata on every app startup and
       updates inv_types automatically whenever a newer SDE build is released.
    """

    def __init__(self, db: MarketDatabase, progress_cb: Callable[[str], None] | None = None) -> None:
        self.db = db
        self.progress_cb = progress_cb or (lambda msg: None)

    def import_bundled_seed_if_available(self) -> bool:
        """Copies pre-built item catalog from assets/sde_seed.db into user SQLite if present."""
        if self.db.has_inv_types() or not BUNDLED_SDE_DB_PATH.exists():
            return False

        try:
            src_conn = sqlite3.connect(BUNDLED_SDE_DB_PATH)
            rows = src_conn.execute(
                "SELECT type_id, name, volume, market_group_id FROM inv_types"
            ).fetchall()
            ver_row = src_conn.execute(
                "SELECT value FROM app_metadata WHERE key = 'sde_version'"
            ).fetchone()
            src_conn.close()

            if rows:
                self.db.upsert_inv_types(rows)
                if ver_row:
                    self.db.set_meta("sde_version", str(ver_row[0]))
                self.progress_cb(f"Loaded {len(rows):,} EVE items from built-in SDE database.")
                return True
        except Exception:
            pass
        return False

    async def check_and_update_sde(self, force: bool = False) -> tuple[bool, str]:
        """
        Checks CCP's SDE endpoint for a newer build/ETag on startup.
        Returns (was_updated, status_message).
        """
        self.import_bundled_seed_if_available()

        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        current_ver = self.db.get_meta("sde_version", "")
        has_catalog = self.db.has_inv_types()

        async with httpx.AsyncClient(headers=headers, follow_redirects=True, timeout=30.0) as client:
            remote_ver = await self._fetch_remote_sde_version(client)

            if (
                not force
                and has_catalog
                and remote_ver
                and current_ver == remote_ver
            ):
                return False, f"SDE item catalog up-to-date ({self.db.get_inv_types_count():,} items)."

            if not force and has_catalog and not remote_ver:
                # Offline or endpoint unreachable; keep existing local catalog
                return False, f"Using local SDE catalog ({self.db.get_inv_types_count():,} items)."

            self.progress_cb("Updating EVE SDE item catalog in background...")
            rows = await self._download_ccp_types_jsonl(client)
            if not rows:
                rows = await self._download_fuzzwork_fallback(client)

            if rows:
                self.db.upsert_inv_types(rows)
                new_ver = remote_ver or f"count-{len(rows)}"
                self.db.set_meta("sde_version", new_ver)
                msg = f"SDE item catalog updated ({len(rows):,} items, build: {new_ver})."
                self.progress_cb(msg)
                return True, msg

        return False, "Could not reach SDE update server; using cached items."

    async def _fetch_remote_sde_version(self, client: httpx.AsyncClient) -> str:
        try:
            resp = await client.get(CCP_SDE_META_URL, timeout=10.0)
            if resp.status_code == 200:
                data = resp.json()
                build = data.get("buildNumber") or data.get("version") or data.get("releaseDate")
                if build:
                    return str(build)
        except Exception:
            pass

        try:
            head_resp = await client.head(CCP_SDE_TYPES_JSONL_URL, timeout=10.0)
            if head_resp.status_code == 200:
                etag = head_resp.headers.get("ETag") or head_resp.headers.get("Last-Modified")
                if etag:
                    return etag.strip('"')
        except Exception:
            pass
        return ""

    @staticmethod
    async def _download_ccp_types_jsonl(
        client: httpx.AsyncClient,
    ) -> list[tuple[int, str, float, int | None]]:
        try:
            resp = await client.get(CCP_SDE_TYPES_JSONL_URL, timeout=60.0)
            resp.raise_for_status()
            raw_bytes = resp.content
            if raw_bytes[:2] == b"\x1f\x8b":
                raw_bytes = gzip.decompress(raw_bytes)
            text_stream = io.StringIO(raw_bytes.decode("utf-8", errors="replace"))

            rows: list[tuple[int, str, float, int | None]] = []
            for line in text_stream:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                    if not rec.get("published", False):
                        continue
                    type_id = int(rec["typeID"])
                    raw_name = rec.get("name", "")
                    if isinstance(raw_name, dict):
                        name = str(raw_name.get("en") or next(iter(raw_name.values()), "")).strip()
                    else:
                        name = str(raw_name).strip()
                    if not name:
                        continue
                    vol_val = rec.get("packagedVolume") or rec.get("volume") or 0.01
                    vol = float(vol_val)
                    mg_raw = rec.get("marketGroupID")
                    mg_id = int(mg_raw) if mg_raw is not None else None
                    rows.append((type_id, name, vol, mg_id))
                except (ValueError, KeyError, TypeError):
                    continue
            return rows
        except Exception:
            return []

    @staticmethod
    async def _download_fuzzwork_fallback(
        client: httpx.AsyncClient,
    ) -> list[tuple[int, str, float, int | None]]:
        try:
            resp = await client.get(FUZZWORK_INV_TYPES_URL, timeout=60.0)
            resp.raise_for_status()
            raw_csv = bz2.decompress(resp.content).decode("utf-8", errors="replace")
            reader = csv.DictReader(io.StringIO(raw_csv))
            rows: list[tuple[int, str, float, int | None]] = []
            for row in reader:
                try:
                    if row.get("published", "0") != "1":
                        continue
                    type_id = int(row["typeID"])
                    name = row["typeName"].strip()
                    vol = float(row["volume"]) if row.get("volume") not in (None, "", "None") else 0.01
                    mg_raw = row.get("marketGroupID")
                    mg_id = int(mg_raw) if mg_raw not in (None, "", "None") else None
                    rows.append((type_id, name, vol, mg_id))
                except (ValueError, KeyError):
                    continue
            return rows
        except Exception:
            return []


def build_seed_database(target_path: Path) -> int:
    """Helper used at build time to embed a complete offline SDE database inside assets/sde_seed.db."""
    import asyncio

    target_path.parent.mkdir(parents=True, exist_ok=True)
    if target_path.exists():
        target_path.unlink()
    db = MarketDatabase(target_path)
    db.initialize()
    mgr = SDEManager(db, progress_cb=print)
    asyncio.run(mgr.check_and_update_sde(force=True))
    return db.get_inv_types_count()