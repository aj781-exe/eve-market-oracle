import asyncio
from datetime import datetime, timezone
import json
from typing import Callable
import httpx

from src.config import (
    ESI_BASE_URL,
    ESI_COMPATIBILITY_DATE,
    USER_AGENT,
)
from src.database import MarketDatabase
from src.sde_manager import SDEManager


class ESIMarketClient:
    """
    Optimized ESI Market Client:
    - Tuned concurrency (14 workers) to stay under CCP ESI rate-limit burst thresholds
    - Skips redundant http_cache disk writes for /orders/ pagination; uses batched ETag 304 caching for /history/
    - Milestone-based UI refreshes so Pandas/Qt analytics don't rebuild mid-stream
    - Balanced liquidity ranking (order activity + ISK depth) for 365-day history syncing
    """

    def __init__(
        self,
        db: MarketDatabase,
        progress_cb: Callable[[str], None] | None = None,
        partial_ready_cb: Callable[[], None] | None = None,
        concurrency: int = 14,
    ) -> None:
        self.db = db
        self.progress_cb = progress_cb or (lambda msg: None)
        self.partial_ready_cb = partial_ready_cb or (lambda: None)
        self.semaphore = asyncio.Semaphore(concurrency)
        self._throttle_until = 0.0

    def _log(self, msg: str) -> None:
        self.progress_cb(msg)

    def _default_headers(self) -> dict[str, str]:
        return {
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "X-Compatibility-Date": ESI_COMPATIBILITY_DATE,
        }

    def _purge_demo_history_if_present(self) -> None:
        """Removes legacy or seeded demo history rows so real ESI history replaces them cleanly."""
        needs_purge = (
            self.db.get_meta("demo_history_seeded", "0") == "1"
            or self.db.get_meta("purged_legacy_demo_hist_v1", "0") != "1"
        )
        if not needs_purge:
            return

        self.db.clear_market_history()
        self.db.set_meta("demo_history_seeded", "0")
        self.db.set_meta("purged_legacy_demo_hist_v1", "1")

    async def bootstrap_sde_if_needed(self) -> None:
        if self.db.has_inv_types():
            return
        sde = SDEManager(self.db, progress_cb=self.progress_cb)
        await sde.check_and_update_sde(force=False)

    async def resolve_missing_type_names_via_esi(
        self, client: httpx.AsyncClient, type_ids: set[int]
    ) -> None:
        known = self.db.get_type_lookup()
        missing = [tid for tid in type_ids if tid not in known]
        if not missing:
            return

        self._log(f"Resolving {len(missing):,} item names via ESI /universe/names/...")
        url = f"{ESI_BASE_URL}/universe/names/"
        resolved_rows: list[tuple[int, str, float, int | None]] = []

        for i in range(0, len(missing), 950):
            chunk = missing[i : i + 950]
            try:
                async with self.semaphore:
                    resp = await client.post(
                        url,
                        json=chunk,
                        headers=self._default_headers(),
                        timeout=20.0,
                    )
                if resp.status_code == 200:
                    for entry in resp.json():
                        if entry.get("category") == "inventory_type":
                            resolved_rows.append((int(entry["id"]), str(entry["name"]), 1.0, 1))
            except Exception:
                continue

        if resolved_rows:
            self.db.upsert_inv_types(resolved_rows)

    async def _get_json(
        self,
        client: httpx.AsyncClient,
        url: str,
        params: dict | None = None,
        use_cache: bool = False,
        retries: int = 3,
    ) -> tuple[dict | list, httpx.Headers, tuple[str, str | None, str | None, str] | None]:
        cache_key = ""
        cached_etag: str | None = None
        cached_payload: str | None = None

        if use_cache:
            cache_key = f"{url}?{json.dumps(params or {}, sort_keys=True)}"
            cached_etag, cached_payload = self.db.get_http_cache(cache_key)

        async with self.semaphore:
            for attempt in range(retries):
                loop_now = asyncio.get_running_loop().time()
                if self._throttle_until > loop_now:
                    await asyncio.sleep(self._throttle_until - loop_now)

                req_headers = self._default_headers()
                if use_cache and cached_etag:
                    req_headers["If-None-Match"] = cached_etag

                try:
                    resp = await client.get(url, params=params, headers=req_headers, timeout=20.0)

                    rl_remain = resp.headers.get("X-Ratelimit-Remaining")
                    if rl_remain is not None and int(rl_remain) < 20:
                        self._throttle_until = asyncio.get_running_loop().time() + 1.5

                    err_remain = resp.headers.get("X-ESI-Error-Limit-Remain")
                    if err_remain is not None and int(err_remain) < 20:
                        reset_sec = float(resp.headers.get("X-ESI-Error-Limit-Reset", "5"))
                        self._throttle_until = asyncio.get_running_loop().time() + reset_sec

                    if use_cache and resp.status_code == 304 and cached_payload:
                        return json.loads(cached_payload), resp.headers, None

                    if resp.status_code in (420, 429):
                        retry_after = float(resp.headers.get("Retry-After", 2.5 * (attempt + 1)))
                        self._throttle_until = asyncio.get_running_loop().time() + retry_after
                        await asyncio.sleep(retry_after)
                        continue

                    if resp.status_code in (502, 503, 504):
                        await asyncio.sleep(0.6 * (attempt + 1))
                        continue

                    resp.raise_for_status()
                    text_body = resp.text
                    cache_record: tuple[str, str | None, str | None, str] | None = None
                    if use_cache:
                        new_etag = resp.headers.get("ETag")
                        if new_etag:
                            cache_record = (cache_key, new_etag, resp.headers.get("Expires"), text_body)

                    return json.loads(text_body), resp.headers, cache_record

                except (httpx.RequestError, httpx.HTTPStatusError):
                    if attempt == retries - 1:
                        if use_cache and cached_payload:
                            return json.loads(cached_payload), httpx.Headers(), None
                        raise
                    await asyncio.sleep(0.5 * (attempt + 1))

        return [], httpx.Headers(), None

    async def fetch_region_orders(
        self, client: httpx.AsyncClient, region_id: int, label: str
    ) -> list[dict]:
        url = f"{ESI_BASE_URL}/markets/{region_id}/orders/"
        first_data, headers, _ = await self._get_json(
            client, url, params={"order_type": "all", "page": 1}, use_cache=False
        )
        total_pages = int(headers.get("X-Pages", "1"))
        all_orders = list(first_data) if isinstance(first_data, list) else []

        if total_pages > 1:
            tasks = [
                self._get_json(client, url, params={"order_type": "all", "page": p}, use_cache=False)
                for p in range(2, total_pages + 1)
            ]
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for res in results:
                if isinstance(res, tuple) and isinstance(res[0], list):
                    all_orders.extend(res[0])

        self.db.replace_region_orders(region_id, all_orders)
        self._log(f"[{label}] Loaded {len(all_orders):,} live orders ({total_pages} pages).")
        return all_orders

    async def fetch_histories_streamed(
        self,
        client: httpx.AsyncClient,
        region_id: int,
        type_ids: list[int],
        label: str,
    ) -> None:
        already_fresh = self.db.get_recently_synced_history_ids(region_id, max_age_hours=18.0)
        pending = [tid for tid in type_ids if tid not in already_fresh]

        if not pending:
            self._log(f"[{label}] 365-day histories already cached for all {len(type_ids)} liquid items.")
            return

        url = f"{ESI_BASE_URL}/markets/{region_id}/history/"
        self._log(f"[{label}] Syncing 365-day history for {len(pending)} active items...")

        async def _fetch_one(
            tid: int,
        ) -> tuple[int, list[dict], tuple[str, str | None, str | None, str] | None]:
            try:
                data, _, cache_rec = await self._get_json(
                    client, url, params={"type_id": tid}, use_cache=True
                )
                return tid, (data if isinstance(data, list) else []), cache_rec
            except Exception:
                return tid, [], None

        batch_size = 60
        saved_total = 0
        for i in range(0, len(pending), batch_size):
            chunk = pending[i : i + batch_size]
            results = await asyncio.gather(*[_fetch_one(tid) for tid in chunk])

            valid_batch: list[tuple[int, list[dict]]] = []
            cache_batch: list[tuple[str, str | None, str | None, str]] = []
            for tid, entries, cache_rec in results:
                if entries:
                    valid_batch.append((tid, entries[-365:]))
                if cache_rec is not None:
                    cache_batch.append(cache_rec)

            if cache_batch:
                self.db.set_http_cache_batch(cache_batch)
            if valid_batch:
                self.db.upsert_history_batch(region_id, valid_batch)
                saved_total += len(valid_batch)
                self._log(f"[{label}] Streamed 365d history for {saved_total}/{len(pending)} items...")

        if saved_total > 0:
            self.partial_ready_cb()

    async def sync_market_suite(
        self,
        primary_region_id: int,
        secondary_region_ids: list[int],
        patch_type_ids: list[int],
        max_history_items: int = 240,
    ) -> None:
        self._purge_demo_history_if_present()

        limits = httpx.Limits(max_connections=20, max_keepalive_connections=15)
        async with httpx.AsyncClient(
            headers=self._default_headers(),
            follow_redirects=True,
            limits=limits,
        ) as client:
            await self.bootstrap_sde_if_needed()

            self._log(f"Fetching primary hub orderbook (Region {primary_region_id})...")
            primary_orders = await self.fetch_region_orders(
                client, primary_region_id, f"Primary {primary_region_id}"
            )
            self.db.set_meta("has_live_esi_data", "1")
            self.db.set_meta(
                "last_esi_sync_utc", datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            )

            all_seen_types = {int(o["type_id"]) for o in primary_orders}
            await self.resolve_missing_type_names_via_esi(client, all_seen_types)
            self.partial_ready_cb()

            other_regions = [r for r in secondary_region_ids if r != primary_region_id]
            if other_regions:
                self._log(f"Fetching {len(other_regions)} secondary trade hubs in parallel...")
                sec_results = await asyncio.gather(
                    *[self.fetch_region_orders(client, reg_id, f"Hub {reg_id}") for reg_id in other_regions],
                    return_exceptions=True,
                )
                for res in sec_results:
                    if isinstance(res, list):
                        all_seen_types.update(int(o["type_id"]) for o in res)
                await self.resolve_missing_type_names_via_esi(client, all_seen_types)
                self.partial_ready_cb()

            isk_by_type: dict[int, float] = {}
            order_count_by_type: dict[int, int] = {}
            buy_types: set[int] = set()
            sell_types: set[int] = set()
            for o in primary_orders:
                tid = int(o["type_id"])
                isk_by_type[tid] = isk_by_type.get(tid, 0.0) + (o["price"] * o["volume_remain"])
                order_count_by_type[tid] = order_count_by_type.get(tid, 0) + 1
                if o["is_buy_order"]:
                    buy_types.add(tid)
                else:
                    sell_types.add(tid)

            two_sided = list(buy_types & sell_types)
            two_sided.sort(
                key=lambda t: (order_count_by_type.get(t, 1) ** 1.35) * (isk_by_type.get(t, 1.0) ** 0.35),
                reverse=True,
            )

            candidates = list(dict.fromkeys(patch_type_ids + two_sided[:max_history_items]))
            await self.fetch_histories_streamed(
                client, primary_region_id, candidates, f"Region {primary_region_id}"
            )