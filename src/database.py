from contextlib import contextmanager
from datetime import datetime, timezone
import sqlite3
from pathlib import Path
from typing import Iterable, Iterator
import pandas as pd


class MarketDatabase:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Opens a SQLite connection, commits on success, rolls back on error, and always closes."""
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def checkpoint(self) -> None:
        """Flushes WAL transactions directly into the main SQLite file on disk."""
        with self.connect() as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")

    def initialize(self) -> None:
        with self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS app_metadata (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS inv_types (
                    type_id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL,
                    volume REAL DEFAULT 0.01,
                    market_group_id INTEGER
                );

                CREATE INDEX IF NOT EXISTS idx_inv_types_name ON inv_types(name);

                CREATE TABLE IF NOT EXISTS market_orders (
                    order_id INTEGER PRIMARY KEY,
                    region_id INTEGER NOT NULL,
                    location_id INTEGER NOT NULL,
                    type_id INTEGER NOT NULL,
                    is_buy_order INTEGER NOT NULL,
                    price REAL NOT NULL,
                    volume_remain INTEGER NOT NULL,
                    volume_total INTEGER NOT NULL,
                    issued TEXT,
                    duration INTEGER
                );

                CREATE INDEX IF NOT EXISTS idx_orders_region_type
                    ON market_orders(region_id, type_id, is_buy_order);

                CREATE TABLE IF NOT EXISTS market_history (
                    region_id INTEGER NOT NULL,
                    type_id INTEGER NOT NULL,
                    date TEXT NOT NULL,
                    average REAL NOT NULL,
                    highest REAL NOT NULL,
                    lowest REAL NOT NULL,
                    volume INTEGER NOT NULL,
                    order_count INTEGER NOT NULL,
                    PRIMARY KEY (region_id, type_id, date)
                );

                CREATE TABLE IF NOT EXISTS history_sync_log (
                    region_id INTEGER NOT NULL,
                    type_id INTEGER NOT NULL,
                    fetched_at_utc TEXT NOT NULL,
                    PRIMARY KEY (region_id, type_id)
                );

                CREATE TABLE IF NOT EXISTS esi_http_cache (
                    cache_key TEXT PRIMARY KEY,
                    etag TEXT,
                    expires TEXT,
                    payload_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS patch_catalysts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    patch_title TEXT NOT NULL,
                    patch_date TEXT NOT NULL,
                    patch_url TEXT NOT NULL,
                    type_id INTEGER NOT NULL,
                    item_name TEXT NOT NULL,
                    sentiment TEXT NOT NULL,
                    score_multiplier REAL NOT NULL,
                    snippet TEXT NOT NULL,
                    UNIQUE(patch_title, type_id)
                );
                """
            )

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value FROM app_metadata WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO app_metadata (key, value) VALUES (?, ?)",
                (key, str(value)),
            )

    def get_inv_types_count(self) -> int:
        with self.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM inv_types").fetchone()
            return int(row["cnt"]) if row else 0

    def has_inv_types(self) -> bool:
        return self.get_inv_types_count() > 5000

    def upsert_inv_types(self, rows: Iterable[tuple[int, str, float, int | None]]) -> None:
        with self.connect() as conn:
            conn.executemany(
                """
                INSERT INTO inv_types (type_id, name, volume, market_group_id)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(type_id) DO UPDATE SET
                    name=excluded.name,
                    volume=excluded.volume,
                    market_group_id=excluded.market_group_id
                """,
                rows,
            )

    def get_type_lookup(self) -> dict[int, dict]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT type_id, name, volume, market_group_id FROM inv_types"
            ).fetchall()
            return {
                r["type_id"]: {
                    "name": r["name"],
                    "volume": r["volume"] or 0.01,
                    "market_group_id": r["market_group_id"],
                }
                for r in rows
            }

    def get_name_to_id_map(self) -> dict[str, int]:
        with self.connect() as conn:
            rows = conn.execute("SELECT type_id, name FROM inv_types").fetchall()
            return {r["name"]: r["type_id"] for r in rows}

    def get_http_cache(self, cache_key: str) -> tuple[str | None, str | None]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT etag, payload_json FROM esi_http_cache WHERE cache_key = ?",
                (cache_key,),
            ).fetchone()
            if row:
                return row["etag"], row["payload_json"]
            return None, None

    def set_http_cache(self, cache_key: str, etag: str | None, expires: str | None, payload_json: str) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO esi_http_cache (cache_key, etag, expires, payload_json)
                VALUES (?, ?, ?, ?)
                """,
                (cache_key, etag, expires, payload_json),
            )

    def get_recently_synced_history_ids(self, region_id: int, max_age_hours: float = 18.0) -> set[int]:
        cutoff = datetime.now(timezone.utc).timestamp() - (max_age_hours * 3600.0)
        recent: set[int] = set()
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT type_id, fetched_at_utc FROM history_sync_log WHERE region_id = ?",
                (region_id,),
            ).fetchall()
            for r in rows:
                try:
                    ts = datetime.fromisoformat(r["fetched_at_utc"]).timestamp()
                    if ts >= cutoff:
                        recent.add(int(r["type_id"]))
                except ValueError:
                    continue
        return recent

    def clear_demo_orders(self) -> None:
        """Removes synthetic demo orders (order_id >= 9,000,000,000) once real ESI data arrives."""
        with self.connect() as conn:
            conn.execute("DELETE FROM market_orders WHERE order_id >= 9000000000")

    def replace_region_orders(self, region_id: int, orders: list[dict]) -> None:
        if not orders:
            return
        with self.connect() as conn:
            conn.execute("DELETE FROM market_orders WHERE order_id >= 9000000000")
            conn.execute("DELETE FROM market_orders WHERE region_id = ?", (region_id,))
            conn.executemany(
                """
                INSERT OR REPLACE INTO market_orders (
                    order_id, region_id, location_id, type_id, is_buy_order,
                    price, volume_remain, volume_total, issued, duration
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        o["order_id"],
                        region_id,
                        o["location_id"],
                        o["type_id"],
                        1 if o["is_buy_order"] else 0,
                        o["price"],
                        o["volume_remain"],
                        o["volume_total"],
                        o.get("issued", ""),
                        o.get("duration", 90),
                    )
                    for o in orders
                ],
            )
            conn.execute(
                "INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('has_live_esi_data', '1')"
            )
            conn.execute(
                "INSERT OR REPLACE INTO app_metadata (key, value) VALUES ('last_esi_sync_utc', ?)",
                (datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),),
            )
        self.checkpoint()

    def upsert_history_batch(self, region_id: int, batch: list[tuple[int, list[dict]]]) -> None:
        if not batch:
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        hist_rows = []
        log_rows = []
        for tid, entries in batch:
            log_rows.append((region_id, tid, now_iso))
            for e in entries:
                hist_rows.append(
                    (
                        region_id,
                        tid,
                        e["date"],
                        e["average"],
                        e["highest"],
                        e["lowest"],
                        e["volume"],
                        e["order_count"],
                    )
                )
        with self.connect() as conn:
            if hist_rows:
                conn.executemany(
                    """
                    INSERT OR REPLACE INTO market_history (
                        region_id, type_id, date, average, highest, lowest, volume, order_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    hist_rows,
                )
            conn.executemany(
                """
                INSERT OR REPLACE INTO history_sync_log (region_id, type_id, fetched_at_utc)
                VALUES (?, ?, ?)
                """,
                log_rows,
            )

    def upsert_history(self, region_id: int, type_id: int, entries: list[dict]) -> None:
        self.upsert_history_batch(region_id, [(type_id, entries)])

    def replace_patch_catalysts(self, catalysts: list[dict]) -> None:
        with self.connect() as conn:
            conn.execute("DELETE FROM patch_catalysts")
            conn.executemany(
                """
                INSERT OR REPLACE INTO patch_catalysts (
                    patch_title, patch_date, patch_url, type_id, item_name,
                    sentiment, score_multiplier, snippet
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        c["patch_title"],
                        c["patch_date"],
                        c["patch_url"],
                        c["type_id"],
                        c["item_name"],
                        c["sentiment"],
                        c["score_multiplier"],
                        c["snippet"],
                    )
                    for c in catalysts
                ],
            )

    def load_orders_df(self, region_id: int | None = None) -> pd.DataFrame:
        query = "SELECT * FROM market_orders"
        params: tuple = ()
        if region_id is not None:
            query += " WHERE region_id = ?"
            params = (region_id,)
        with self.connect() as conn:
            return pd.read_sql_query(query, conn, params=params)

    def load_history_df(self, region_id: int, type_id: int | None = None) -> pd.DataFrame:
        query = "SELECT * FROM market_history WHERE region_id = ?"
        params: list = [region_id]
        if type_id is not None:
            query += " AND type_id = ?"
            params.append(type_id)
        query += " ORDER BY date ASC"
        with self.connect() as conn:
            return pd.read_sql_query(query, conn, params=params)

    def load_patch_catalysts_df(self) -> pd.DataFrame:
        with self.connect() as conn:
            return pd.read_sql_query(
                "SELECT * FROM patch_catalysts ORDER BY patch_date DESC, score_multiplier DESC",
                conn,
            )