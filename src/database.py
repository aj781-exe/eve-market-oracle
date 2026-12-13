from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import threading
from typing import Iterable
import pandas as pd


class MarketDatabase:
    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=30.0)
        self.conn.row_factory = sqlite3.Row
        self._type_name_col = "type_name"
        self._cache_key_col = "cache_key"
        with self._lock:
            self.conn.execute("PRAGMA journal_mode=WAL;")
            self.conn.execute("PRAGMA synchronous=NORMAL;")
            self.conn.execute("PRAGMA temp_store=MEMORY;")
            self.conn.execute("PRAGMA cache_size=-65536;")
            self.conn.execute("PRAGMA busy_timeout=10000;")

    def _get_table_columns(self, table_name: str) -> set[str]:
        rows = self.conn.execute(f"PRAGMA table_info({table_name});").fetchall()
        return {str(r["name"]) for r in rows}

    def _ensure_column(self, table_name: str, col_name: str, col_def: str) -> None:
        cols = self._get_table_columns(table_name)
        if col_name not in cols:
            self.conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def};")

    def initialize(self) -> None:
        with self._lock, self.conn:
            self.conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (
                    key TEXT PRIMARY KEY,
                    value TEXT
                );

                CREATE TABLE IF NOT EXISTS inv_types (
                    type_id INTEGER PRIMARY KEY,
                    type_name TEXT NOT NULL,
                    volume REAL DEFAULT 1.0,
                    group_id INTEGER
                );

                CREATE TABLE IF NOT EXISTS http_cache (
                    cache_key TEXT PRIMARY KEY,
                    etag TEXT,
                    expires TEXT,
                    payload TEXT,
                    updated_at TEXT
                );

                CREATE TABLE IF NOT EXISTS market_orders (
                    order_id INTEGER PRIMARY KEY,
                    region_id INTEGER NOT NULL,
                    location_id INTEGER NOT NULL,
                    type_id INTEGER NOT NULL,
                    is_buy_order INTEGER NOT NULL,
                    price REAL NOT NULL,
                    volume_remain INTEGER NOT NULL,
                    volume_total INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_orders_reg_loc_type
                    ON market_orders(region_id, location_id, type_id);
                CREATE INDEX IF NOT EXISTS idx_orders_reg_type
                    ON market_orders(region_id, type_id);

                CREATE TABLE IF NOT EXISTS market_history (
                    region_id INTEGER NOT NULL,
                    type_id INTEGER NOT NULL,
                    date TEXT NOT NULL,
                    average REAL NOT NULL,
                    highest REAL NOT NULL,
                    lowest REAL NOT NULL,
                    volume INTEGER NOT NULL,
                    order_count INTEGER NOT NULL,
                    synced_at TEXT,
                    PRIMARY KEY (region_id, type_id, date)
                );
                CREATE INDEX IF NOT EXISTS idx_history_reg_type_date
                    ON market_history(region_id, type_id, date);

                CREATE TABLE IF NOT EXISTS patch_catalysts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    patch_title TEXT,
                    patch_date TEXT,
                    patch_url TEXT,
                    type_id INTEGER,
                    item_name TEXT,
                    sentiment TEXT,
                    score_multiplier REAL,
                    snippet TEXT
                );
                """
            )

            inv_cols = self._get_table_columns("inv_types")
            if "name" in inv_cols and "type_name" not in inv_cols:
                self._type_name_col = "name"
            else:
                self._type_name_col = "type_name"
            self._ensure_column("inv_types", "volume", "REAL DEFAULT 1.0")
            self._ensure_column("inv_types", "group_id", "INTEGER")
            self.conn.execute(
                f"CREATE INDEX IF NOT EXISTS idx_inv_types_name ON inv_types({self._type_name_col});"
            )

            cache_cols = self._get_table_columns("http_cache")
            if "url" in cache_cols and "cache_key" not in cache_cols:
                self._cache_key_col = "url"
            else:
                self._cache_key_col = "cache_key"
            self._ensure_column("http_cache", "updated_at", "TEXT")

            self._ensure_column("market_orders", "volume_total", "INTEGER DEFAULT 0")
            self._ensure_column("market_history", "order_count", "INTEGER DEFAULT 0")
            self._ensure_column("market_history", "synced_at", "TEXT")
            self._ensure_column("patch_catalysts", "patch_url", "TEXT")
            self._ensure_column("patch_catalysts", "snippet", "TEXT")

        # One-time migration: wipe any pre-v1.4 synthetic demo history rows & cached history payloads
        if self.get_meta("purged_legacy_demo_hist_v1", "0") != "1":
            self.clear_market_history()
            self.set_meta("demo_history_seeded", "0")
            self.set_meta("purged_legacy_demo_hist_v1", "1")

        # One-time cleanup: purge bulky /orders/ raw JSON blobs from http_cache
        if self.get_meta("purged_order_http_cache_v1", "0") != "1":
            with self._lock, self.conn:
                self.conn.execute(
                    f"DELETE FROM http_cache WHERE {self._cache_key_col} LIKE '%/orders/%';"
                )
            self.set_meta("purged_order_http_cache_v1", "1")
            self.checkpoint()

    def clear_market_history(self) -> None:
        """Clears all stored price history and cached ESI /history/ responses."""
        with self._lock, self.conn:
            self.conn.execute("DELETE FROM market_history;")
            self.conn.execute(
                f"DELETE FROM http_cache WHERE {self._cache_key_col} LIKE '%/history/%';"
            )

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self.conn.execute("SELECT value FROM meta WHERE key = ?;", (key,)).fetchone()
            return row["value"] if row and row["value"] is not None else default

    def set_meta(self, key: str, value: str) -> None:
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value;",
                (key, str(value)),
            )

    def has_inv_types(self) -> bool:
        with self._lock:
            row = self.conn.execute("SELECT 1 FROM inv_types LIMIT 1;").fetchone()
            return row is not None

    def get_inv_types_count(self) -> int:
        with self._lock:
            row = self.conn.execute("SELECT COUNT(*) AS cnt FROM inv_types;").fetchone()
            return int(row["cnt"]) if row else 0

    def upsert_inv_types(self, rows: Iterable[tuple[int, str, float, int | None]]) -> None:
        data = [(int(tid), str(name), float(vol or 1.0), grp) for tid, name, vol, grp in rows]
        if not data:
            return
        col = self._type_name_col
        with self._lock, self.conn:
            self.conn.executemany(
                f"""
                INSERT INTO inv_types (type_id, {col}, volume, group_id)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(type_id) DO UPDATE SET
                    {col} = excluded.{col},
                    volume = excluded.volume,
                    group_id = COALESCE(excluded.group_id, inv_types.group_id);
                """,
                data,
            )

    def get_type_lookup(self) -> dict[int, dict]:
        col = self._type_name_col
        with self._lock:
            rows = self.conn.execute(
                f"SELECT type_id, {col} AS type_name, volume, group_id FROM inv_types;"
            ).fetchall()
            return {
                int(r["type_id"]): {
                    "name": str(r["type_name"]),
                    "volume": float(r["volume"] or 1.0),
                    "group_id": r["group_id"],
                }
                for r in rows
            }

    def get_name_to_id_map(self) -> dict[str, int]:
        col = self._type_name_col
        with self._lock:
            rows = self.conn.execute(
                f"SELECT type_id, {col} AS type_name FROM inv_types;"
            ).fetchall()
            return {str(r["type_name"]): int(r["type_id"]) for r in rows}

    def get_http_cache(self, cache_key: str) -> tuple[str | None, str | None]:
        key_col = self._cache_key_col
        with self._lock:
            row = self.conn.execute(
                f"SELECT etag, payload FROM http_cache WHERE {key_col} = ?;",
                (cache_key,),
            ).fetchone()
            if not row:
                return None, None
            return row["etag"], row["payload"]

    def set_http_cache(
        self, cache_key: str, etag: str | None, expires: str | None, payload: str
    ) -> None:
        self.set_http_cache_batch([(cache_key, etag, expires, payload)])

    def set_http_cache_batch(
        self, entries: list[tuple[str, str | None, str | None, str]]
    ) -> None:
        if not entries:
            return
        key_col = self._cache_key_col
        now_iso = datetime.now(timezone.utc).isoformat()
        rows = [(k, etag, exp, payload, now_iso) for k, etag, exp, payload in entries]
        with self._lock, self.conn:
            self.conn.executemany(
                f"""
                INSERT INTO http_cache ({key_col}, etag, expires, payload, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT({key_col}) DO UPDATE SET
                    etag = excluded.etag,
                    expires = excluded.expires,
                    payload = excluded.payload,
                    updated_at = excluded.updated_at;
                """,
                rows,
            )

    def replace_region_orders(self, region_id: int, orders: list[dict]) -> None:
        rows = [
            (
                int(o["order_id"]),
                int(region_id),
                int(o["location_id"]),
                int(o["type_id"]),
                1 if o["is_buy_order"] else 0,
                float(o["price"]),
                int(o["volume_remain"]),
                int(o.get("volume_total", o["volume_remain"])),
            )
            for o in orders
        ]
        bulk_reindex = len(rows) > 25_000
        with self._lock, self.conn:
            if bulk_reindex:
                self.conn.execute("DROP INDEX IF EXISTS idx_orders_reg_loc_type;")
                self.conn.execute("DROP INDEX IF EXISTS idx_orders_reg_type;")

            self.conn.execute("DELETE FROM market_orders WHERE region_id = ?;", (int(region_id),))
            if rows:
                self.conn.executemany(
                    """
                    INSERT OR REPLACE INTO market_orders (
                        order_id, region_id, location_id, type_id,
                        is_buy_order, price, volume_remain, volume_total
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    rows,
                )

            if bulk_reindex:
                self.conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_orders_reg_loc_type "
                    "ON market_orders(region_id, location_id, type_id);"
                )
                self.conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_orders_reg_type "
                    "ON market_orders(region_id, type_id);"
                )

    def get_recently_synced_history_ids(self, region_id: int, max_age_hours: float = 18.0) -> set[int]:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=max_age_hours)).isoformat()
        with self._lock:
            rows = self.conn.execute(
                """
                SELECT type_id
                FROM market_history
                WHERE region_id = ?
                GROUP BY type_id
                HAVING MAX(synced_at) >= ?;
                """,
                (int(region_id), cutoff),
            ).fetchall()
            return {int(r["type_id"]) for r in rows}

    def upsert_history(self, region_id: int, type_id: int, entries: list[dict]) -> None:
        self.upsert_history_batch(region_id, [(type_id, entries)])

    def upsert_history_batch(
        self, region_id: int, batch: list[tuple[int, list[dict]]]
    ) -> None:
        if not batch:
            return
        now_iso = datetime.now(timezone.utc).isoformat()
        cutoff_date = (datetime.now(timezone.utc).date() - timedelta(days=400)).isoformat()

        rows = []
        for tid, entries in batch:
            tid_int = int(tid)
            for e in entries:
                dt_str = str(e["date"])[:10]
                if dt_str < cutoff_date:
                    continue
                rows.append(
                    (
                        int(region_id),
                        tid_int,
                        dt_str,
                        float(e["average"]),
                        float(e["highest"]),
                        float(e["lowest"]),
                        int(e["volume"]),
                        int(e.get("order_count", 0)),
                        now_iso,
                    )
                )

        if not rows:
            return

        with self._lock, self.conn:
            self.conn.executemany(
                """
                INSERT INTO market_history (
                    region_id, type_id, date, average, highest, lowest, volume, order_count, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(region_id, type_id, date) DO UPDATE SET
                    average = excluded.average,
                    highest = excluded.highest,
                    lowest = excluded.lowest,
                    volume = excluded.volume,
                    order_count = excluded.order_count,
                    synced_at = excluded.synced_at;
                """,
                rows,
            )
            self.conn.execute(
                "DELETE FROM market_history WHERE region_id = ? AND date < ?;",
                (int(region_id), cutoff_date),
            )

    def replace_patch_catalysts(self, catalysts: list[dict]) -> None:
        deduped: dict[tuple[str, int], dict] = {}
        for c in catalysts:
            key = (str(c.get("patch_url", "")), int(c["type_id"]))
            if key not in deduped:
                deduped[key] = dict(c)
            else:
                existing_snip = str(deduped[key].get("snippet", ""))
                new_snip = str(c.get("snippet", ""))
                if new_snip and new_snip not in existing_snip:
                    deduped[key]["snippet"] = f"{existing_snip}\n\n{new_snip}".strip()

        rows = [
            (
                str(c.get("patch_title", "")),
                str(c.get("patch_date", "")),
                str(c.get("patch_url", "")),
                int(c["type_id"]),
                str(c.get("item_name", "")),
                str(c.get("sentiment", "PATCH MENTION")),
                float(c.get("score_multiplier", 1.08)),
                str(c.get("snippet", "")),
            )
            for c in deduped.values()
        ]

        with self._lock, self.conn:
            self.conn.execute("DELETE FROM patch_catalysts;")
            if rows:
                self.conn.executemany(
                    """
                    INSERT INTO patch_catalysts (
                        patch_title, patch_date, patch_url, type_id,
                        item_name, sentiment, score_multiplier, snippet
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    rows,
                )

    def load_orders_df(self) -> pd.DataFrame:
        with self._lock:
            return pd.read_sql_query(
                """
                SELECT order_id, region_id, location_id, type_id,
                       is_buy_order, price, volume_remain, volume_total
                FROM market_orders;
                """,
                self.conn,
            )

    def load_history_df(self, region_id: int) -> pd.DataFrame:
        with self._lock:
            return pd.read_sql_query(
                """
                SELECT region_id, type_id, date, average, highest, lowest, volume, order_count
                FROM market_history
                WHERE region_id = ?
                ORDER BY type_id ASC, date ASC;
                """,
                self.conn,
                params=(int(region_id),),
            )

    def load_patch_catalysts_df(self) -> pd.DataFrame:
        with self._lock:
            return pd.read_sql_query(
                """
                SELECT patch_title, patch_date, patch_url, type_id,
                       item_name, sentiment, score_multiplier, snippet
                FROM patch_catalysts
                ORDER BY patch_date DESC, id ASC;
                """,
                self.conn,
            )

    def checkpoint(self) -> None:
        with self._lock:
            try:
                self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
            except Exception:
                pass

    def close(self) -> None:
        with self._lock:
            try:
                self.conn.close()
            except Exception:
                pass