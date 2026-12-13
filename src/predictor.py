from datetime import datetime, timedelta
import math
import random
import numpy as np
import pandas as pd

from src.config import FeeProfile, TRADE_HUBS
from src.database import MarketDatabase


def _norm_cdf(z: float) -> float:
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _norm_cdf_vec(z: np.ndarray) -> np.ndarray:
    return 0.5 * (1.0 + np.vectorize(math.erf)(z / math.sqrt(2.0)))


class MarketAnalyticsEngine:
    # In-memory cache so changing skills/standings never re-reads SQLite from disk
    _cached_type_map: dict[int, dict] | None = None
    _cached_orders_df: pd.DataFrame | None = None
    _cached_patches_df: pd.DataFrame | None = None
    _cached_hist_by_region: dict[int, pd.DataFrame] = {}
    _cached_vol_stats_by_region: dict[int, dict[int, dict[str, float]]] = {}

    @classmethod
    def invalidate_cache(cls) -> None:
        """Call only after a live ESI sync or SDE catalog update."""
        cls._cached_type_map = None
        cls._cached_orders_df = None
        cls._cached_patches_df = None
        cls._cached_hist_by_region.clear()
        cls._cached_vol_stats_by_region.clear()

    def __init__(
        self,
        db: MarketDatabase,
        fee_profile: FeeProfile,
        target_horizon_days: int = 7,
        include_all_margins: bool = False,
    ) -> None:
        self.db = db
        self.fees = fee_profile
        self.horizon_days = max(1, int(target_horizon_days))
        self.include_all_margins = include_all_margins

    def _get_cached_tables(
        self, primary_region_id: int
    ) -> tuple[dict[int, dict], pd.DataFrame, pd.DataFrame, pd.DataFrame, dict[int, dict[str, float]]]:
        if MarketAnalyticsEngine._cached_orders_df is None:
            orders_df = self.db.load_orders_df()
            has_live_data = self.db.get_meta("has_live_esi_data", "0") == "1"
            if orders_df.empty and not has_live_data:
                self.seed_demo_data()
                orders_df = self.db.load_orders_df()
            MarketAnalyticsEngine._cached_orders_df = orders_df

        if MarketAnalyticsEngine._cached_type_map is None:
            MarketAnalyticsEngine._cached_type_map = self.db.get_type_lookup()

        if MarketAnalyticsEngine._cached_patches_df is None:
            MarketAnalyticsEngine._cached_patches_df = self.db.load_patch_catalysts_df()

        if primary_region_id not in MarketAnalyticsEngine._cached_hist_by_region:
            hist_df = self.db.load_history_df(primary_region_id)
            MarketAnalyticsEngine._cached_hist_by_region[primary_region_id] = hist_df
            MarketAnalyticsEngine._cached_vol_stats_by_region[primary_region_id] = (
                self._build_volume_stats(hist_df)
            )

        return (
            MarketAnalyticsEngine._cached_type_map,
            MarketAnalyticsEngine._cached_orders_df,
            MarketAnalyticsEngine._cached_hist_by_region[primary_region_id],
            MarketAnalyticsEngine._cached_patches_df,
            MarketAnalyticsEngine._cached_vol_stats_by_region[primary_region_id],
        )

    def build_all_views(self, primary_region_id: int, primary_station_id: int) -> dict[str, pd.DataFrame]:
        type_map, orders_df, hist_df, patches_df, vol_stats = self._get_cached_tables(primary_region_id)

        patch_boost: dict[int, tuple[str, float]] = {}
        if not patches_df.empty:
            for tid, sent, mult in zip(
                patches_df["type_id"], patches_df["sentiment"], patches_df["score_multiplier"]
            ):
                tid_int = int(tid)
                if tid_int not in patch_boost:
                    patch_boost[tid_int] = (str(sent), float(mult))

        margin_df = self._compute_margin_finder(
            orders_df, vol_stats, type_map, patch_boost, primary_region_id, primary_station_id
        )
        trends_df = self._compute_trend_predictor(
            orders_df, hist_df, vol_stats, type_map, patch_boost, primary_region_id, primary_station_id
        )
        hauling_df = self._compute_regional_arbitrage(
            orders_df, vol_stats, type_map, primary_region_id, primary_station_id
        )
        hubs_df = self._compute_hub_metrics(orders_df)

        return {
            "margin": margin_df,
            "trends": trends_df,
            "hauling": hauling_df,
            "hubs": hubs_df,
            "patches": patches_df,
        }

    def get_item_snapshot(self, region_id: int, station_id: int, type_id: int) -> dict:
        """Computes live metrics for ANY module/item regardless of margin or daily volume."""
        _, orders_df, _, _, vol_stats = self._get_cached_tables(region_id)
        reg_orders = orders_df[orders_df["region_id"] == region_id]

        hub_orders = reg_orders[
            (reg_orders["type_id"] == type_id) & (reg_orders["location_id"] == station_id)
        ]
        if hub_orders.empty:
            hub_orders = reg_orders[reg_orders["type_id"] == type_id]

        buys = hub_orders[hub_orders["is_buy_order"] == 1]
        sells = hub_orders[hub_orders["is_buy_order"] == 0]

        high_buy = float(buys["price"].max()) if not buys.empty else 0.0
        low_sell = float(sells["price"].min()) if not sells.empty else 0.0
        competitors = int(len(buys) + len(sells))

        b_fee = self.fees.broker_fee_rate
        s_tax = self.fees.sales_tax_rate
        relist_mult = self.fees.relist_multiplier

        if high_buy > 0 and low_sell > 0:
            est_relist_drag = low_sell * b_fee * relist_mult * min(3.0, competitors / 15.0)
            buy_cost = high_buy * (1.0 + b_fee)
            sell_net = low_sell * (1.0 - b_fee - s_tax) - est_relist_drag
            net_profit = sell_net - buy_cost
            net_margin_pct = (net_profit / buy_cost) * 100.0
        else:
            net_profit = 0.0
            net_margin_pct = 0.0

        daily_vol = vol_stats[type_id]["mean_vol"] if type_id in vol_stats else 0.0
        sell_prob, ttp_days, _ = self._estimate_liquidation_metrics(
            tid=type_id,
            lot_units=max(1.0, round(max(1.0, daily_vol) * 0.15)),
            competitors=max(1, competitors),
            queue_units=0.5,
            vol_stats=vol_stats,
            fallback_daily_vol=max(1.0, daily_vol),
        )

        return {
            "high_buy": high_buy,
            "low_sell": low_sell,
            "net_profit": net_profit,
            "net_margin_pct": net_margin_pct,
            "daily_vol": daily_vol,
            "competitors": competitors,
            "sell_prob": sell_prob,
            "ttp_days": ttp_days,
        }

    @staticmethod
    def _build_volume_stats(hist_df: pd.DataFrame) -> dict[int, dict[str, float]]:
        stats: dict[int, dict[str, float]] = {}
        if hist_df.empty:
            return stats
        for tid, group in hist_df.groupby("type_id", sort=False):
            vols = group["volume"].to_numpy(dtype=float)[-30:]
            mean_v = float(np.mean(vols))
            std_v = float(np.std(vols)) if len(vols) > 1 else mean_v * 0.45
            active_ratio = float(np.mean(vols > 0))
            stats[int(tid)] = {
                "mean_vol": max(0.0, mean_v),
                "std_vol": max(0.15, std_v),
                "active_ratio": max(0.10, active_ratio),
            }
        return stats

    def _estimate_liquidation_metrics(
        self,
        tid: int,
        lot_units: float,
        competitors: int,
        queue_units: float,
        vol_stats: dict[int, dict[str, float]],
        fallback_daily_vol: float,
        vol_scale: float = 1.0,
    ) -> tuple[float, float, float]:
        st = vol_stats.get(tid)
        if st:
            mean_v = max(0.25, st["mean_vol"] * vol_scale)
            std_v = st["std_vol"] * vol_scale
            active_ratio = st["active_ratio"]
        else:
            mean_v = max(0.5, fallback_daily_vol * vol_scale)
            std_v = mean_v * 0.55
            active_ratio = 0.85

        capture_share = min(0.45, max(0.05, 0.35 / (1.0 + competitors * 0.06)))
        daily_fill_mean = max(0.15, mean_v * capture_share)
        daily_fill_std = max(0.10, math.sqrt((std_v * capture_share) ** 2 + (0.25 * daily_fill_mean) ** 2))

        cv = min(1.5, std_v / max(0.25, mean_v))
        raw_days = ((queue_units + lot_units) / daily_fill_mean) * (1.0 + 0.30 * cv)
        ttp_days = round(max(0.4, min(45.0, raw_days)), 1)

        expected_cap_h = self.horizon_days * daily_fill_mean
        std_cap_h = math.sqrt(self.horizon_days) * daily_fill_std
        z = (expected_cap_h - (queue_units + lot_units)) / max(0.05, std_cap_h)
        prob_pct = round(min(99.5, max(1.0, _norm_cdf(z) * active_ratio * 100.0)), 1)

        return prob_pct, ttp_days, daily_fill_mean

    def _compute_margin_finder(
        self,
        orders_df: pd.DataFrame,
        vol_stats: dict[int, dict[str, float]],
        type_map: dict[int, dict],
        patch_boost: dict[int, tuple[str, float]],
        region_id: int,
        station_id: int,
    ) -> pd.DataFrame:
        hub_orders = orders_df[
            (orders_df["region_id"] == region_id) & (orders_df["location_id"] == station_id)
        ]
        if hub_orders.empty:
            hub_orders = orders_df[orders_df["region_id"] == region_id]
        if hub_orders.empty:
            return pd.DataFrame()

        buys = hub_orders[hub_orders["is_buy_order"] == 1]
        sells = hub_orders[hub_orders["is_buy_order"] == 0]

        buy_agg = buys.groupby("type_id").agg(
            high_buy=("price", "max"),
            buy_vol=("volume_remain", "sum"),
            buy_orders=("order_id", "count"),
        )
        sell_agg = sells.groupby("type_id").agg(
            low_sell=("price", "min"),
            sell_vol=("volume_remain", "sum"),
            sell_orders=("order_id", "count"),
        )
        join_how = "outer" if self.include_all_margins else "inner"
        book = buy_agg.join(sell_agg, how=join_how).fillna(0).reset_index()
        if book.empty:
            return pd.DataFrame()

        high_buy = book["high_buy"].to_numpy(dtype=float)
        low_sell = book["low_sell"].to_numpy(dtype=float)
        buy_vol = book["buy_vol"].to_numpy(dtype=float)
        sell_vol = book["sell_vol"].to_numpy(dtype=float)
        competitors = (book["buy_orders"] + book["sell_orders"]).to_numpy(dtype=int)
        tids = book["type_id"].to_numpy(dtype=int)

        b_fee = self.fees.broker_fee_rate
        s_tax = self.fees.sales_tax_rate
        relist_mult = self.fees.relist_multiplier
        min_vol = self.fees.min_daily_volume

        valid_spread = (high_buy > 0.0) & (low_sell > 0.0)
        est_relist_drag = low_sell * b_fee * relist_mult * np.minimum(3.0, competitors / 15.0)
        buy_cost = np.where(valid_spread, high_buy * (1.0 + b_fee), 1.0)
        sell_net = low_sell * (1.0 - b_fee - s_tax) - est_relist_drag
        net_profit = np.where(valid_spread, sell_net - buy_cost, 0.0)
        net_margin_pct = np.where(valid_spread, (net_profit / buy_cost) * 100.0, 0.0)

        fallback_vol = np.minimum(buy_vol, sell_vol) * 0.12
        daily_vol = np.array(
            [vol_stats[t]["mean_vol"] if t in vol_stats else fv for t, fv in zip(tids, fallback_vol)],
            dtype=float,
        )

        if not self.include_all_margins:
            mask = (
                (low_sell > high_buy)
                & (high_buy > 0.0)
                & (net_margin_pct >= 1.5)
                & (net_margin_pct <= 450.0)
                & (daily_vol >= min_vol)
            )
            if not np.any(mask):
                return pd.DataFrame()
            tids = tids[mask]
            high_buy = high_buy[mask]
            low_sell = low_sell[mask]
            buy_vol = buy_vol[mask]
            competitors = competitors[mask]
            net_profit = net_profit[mask]
            net_margin_pct = net_margin_pct[mask]
            daily_vol = daily_vol[mask]
            fallback_vol = fallback_vol[mask]

        mid_price = np.where(
            (high_buy > 0.0) & (low_sell > 0.0),
            (high_buy + low_sell) / 2.0,
            np.maximum(high_buy, low_sell),
        )
        daily_isk_turnover = daily_vol * mid_price
        lot_units = np.maximum(1.0, np.round(daily_vol * 0.15))
        queue_units = np.minimum(buy_vol, daily_vol * 1.2) * 0.25

        mean_v = np.maximum(0.25, daily_vol)
        std_v = np.array(
            [vol_stats[t]["std_vol"] if t in vol_stats else max(0.5, fv) * 0.55 for t, fv in zip(tids, fallback_vol)],
            dtype=float,
        )
        active_ratio = np.array(
            [vol_stats[t]["active_ratio"] if t in vol_stats else 0.85 for t in tids],
            dtype=float,
        )

        comp_safe = np.maximum(1, competitors)
        capture_share = np.clip(0.35 / (1.0 + comp_safe * 0.06), 0.05, 0.45)
        daily_fill_mean = np.maximum(0.15, mean_v * capture_share)
        daily_fill_std = np.maximum(
            0.10, np.sqrt((std_v * capture_share) ** 2 + (0.25 * daily_fill_mean) ** 2)
        )

        cv = np.minimum(1.5, std_v / np.maximum(0.25, mean_v))
        raw_days = ((queue_units + lot_units) / daily_fill_mean) * (1.0 + 0.30 * cv)
        ttp_days = np.round(np.clip(raw_days, 0.4, 45.0), 1)

        expected_cap_h = self.horizon_days * daily_fill_mean
        std_cap_h = math.sqrt(self.horizon_days) * daily_fill_std
        z = (expected_cap_h - (queue_units + lot_units)) / np.maximum(0.05, std_cap_h)
        sell_prob = np.round(np.clip(_norm_cdf_vec(z) * active_ratio * 100.0, 1.0, 99.5), 1)

        catalyst_labels = [patch_boost.get(int(t), ("—", 1.0))[0] for t in tids]
        catalyst_mults = np.array([patch_boost.get(int(t), ("—", 1.0))[1] for t in tids], dtype=float)
        item_names = [type_map.get(int(t), {"name": f"Type {t}"})["name"] for t in tids]

        est_daily_profit = net_profit * daily_fill_mean * catalyst_mults * (sell_prob / 100.0)
        prob_col = f"Sell Prob ({self.horizon_days}d) %"

        df = pd.DataFrame(
            {
                "Type ID": tids,
                "Item Name": item_names,
                "Highest Buy (ISK)": np.round(high_buy, 2),
                "Lowest Sell (ISK)": np.round(low_sell, 2),
                "Net Profit / Unit": np.round(net_profit, 2),
                "Net Margin %": np.round(net_margin_pct, 2),
                "Est. Daily Vol": np.round(daily_vol, 1),
                "Competitors": competitors,
                prob_col: sell_prob,
                "Time-to-Profit (Days)": ttp_days,
                "Risk-Adj ISK / Day": np.round(est_daily_profit, 0),
                "Daily Turnover (ISK)": np.round(daily_isk_turnover, 0),
                "Patch Catalyst": catalyst_labels,
            }
        )
        return df.sort_values(by="Risk-Adj ISK / Day", ascending=False).reset_index(drop=True)

    def _compute_trend_predictor(
        self,
        orders_df: pd.DataFrame,
        hist_df: pd.DataFrame,
        vol_stats: dict[int, dict[str, float]],
        type_map: dict[int, dict],
        patch_boost: dict[int, tuple[str, float]],
        region_id: int,
        station_id: int,
    ) -> pd.DataFrame:
        if hist_df.empty:
            return pd.DataFrame()

        hub_orders = orders_df[
            (orders_df["region_id"] == region_id) & (orders_df["location_id"] == station_id)
        ]
        if hub_orders.empty:
            hub_orders = orders_df[orders_df["region_id"] == region_id]

        low_sells = hub_orders[hub_orders["is_buy_order"] == 0].groupby("type_id")["price"].min().to_dict()
        high_buys = hub_orders[hub_orders["is_buy_order"] == 1].groupby("type_id")["price"].max().to_dict()
        comp_counts = hub_orders.groupby("type_id")["order_id"].count().to_dict()

        b_fee = self.fees.broker_fee_rate
        s_tax = self.fees.sales_tax_rate
        min_vol = self.fees.min_daily_volume
        prob_col = f"Sell Prob ({self.horizon_days}d) %"

        rows = []
        for tid, group in hist_df.groupby("type_id", sort=False):
            tid = int(tid)
            if len(group) < 15:
                continue

            prices = group["average"].to_numpy(dtype=float)
            vols = group["volume"].to_numpy(dtype=float)
            mean_daily_vol = float(np.mean(vols[-30:]))
            if not self.include_all_margins and mean_daily_vol < min_vol:
                continue

            sma_30 = float(np.mean(prices[-30:]))
            std_30 = float(np.std(prices[-30:])) or (sma_30 * 0.03)
            ema_7 = float(pd.Series(prices).ewm(span=7).mean().iloc[-1])
            ema_21 = float(pd.Series(prices).ewm(span=21).mean().iloc[-1])

            curr_price = float(low_sells.get(tid, prices[-1]))
            entry_price = float(high_buys.get(tid, curr_price * 0.96))

            z_score = (curr_price - sma_30) / std_30
            momentum_pct = ((ema_7 - ema_21) / ema_21) * 100.0 if ema_21 > 0 else 0.0

            y = prices[-30:] - sma_30
            if len(y) >= 10 and np.std(y[:-1]) > 0:
                phi = float(np.corrcoef(y[:-1], y[1:])[0, 1])
                phi = min(0.96, max(0.15, phi))
                half_life = float(-np.log(2.0) / np.log(phi))
            else:
                half_life = 7.0

            catalyst_label, catalyst_mult = patch_boost.get(tid, ("—", 1.0))

            if catalyst_mult >= 1.15:
                signal = "PATCH CATALYST BUY"
                target_exit = max(curr_price, sma_30) * catalyst_mult
                trend_window = min(28.0, max(5.0, half_life * 1.3))
                confidence = min(92.0, 68.0 + abs(z_score) * 6.0)
            elif z_score <= -1.15 and np.mean(vols[-7:]) >= 0.7 * np.mean(vols[-30:]):
                signal = "DIP MEAN-REVERSION"
                target_exit = sma_30 + (0.25 * std_30)
                trend_window = min(25.0, max(3.0, half_life))
                confidence = min(89.0, 60.0 + abs(z_score) * 10.0)
            elif momentum_pct >= 3.5 and z_score < 1.8:
                signal = "MOMENTUM BREAKOUT"
                target_exit = curr_price * (1.0 + min(0.18, momentum_pct / 100.0 * 1.5))
                trend_window = min(14.0, max(2.0, half_life * 0.7))
                confidence = min(84.0, 58.0 + momentum_pct * 2.0)
            elif z_score >= 1.6:
                signal = "OVERBOUGHT / SELL"
                target_exit = sma_30
                trend_window = 0.5
                confidence = min(88.0, 62.0 + z_score * 8.0)
            elif self.include_all_margins:
                signal = "RANGE / NEUTRAL"
                target_exit = sma_30
                trend_window = round(half_life, 1)
                confidence = 50.0
            else:
                continue

            net_entry = entry_price * (1.0 + b_fee)
            net_exit = target_exit * (1.0 - b_fee - s_tax)
            expected_roi = ((net_exit - net_entry) / net_entry) * 100.0

            if not self.include_all_margins and expected_roi < 3.0 and signal != "OVERBOUGHT / SELL":
                continue

            competitors = int(comp_counts.get(tid, 6))
            sell_prob, exec_days, _ = self._estimate_liquidation_metrics(
                tid=tid,
                lot_units=1.0,
                competitors=competitors,
                queue_units=0.5,
                vol_stats=vol_stats,
                fallback_daily_vol=float(np.mean(vols[-14:])),
            )
            ttp_days = round(max(trend_window, exec_days), 1)

            meta = type_map.get(tid, {"name": f"Type {tid}", "volume": 1.0})
            rows.append(
                {
                    "Type ID": tid,
                    "Item Name": meta["name"],
                    "Signal": signal,
                    "Entry Bid (ISK)": round(entry_price, 2),
                    "Current Sell (ISK)": round(curr_price, 2),
                    "Target Exit (ISK)": round(target_exit, 2),
                    "Expected Net ROI %": round(expected_roi, 2),
                    "Z-Score": round(z_score, 2),
                    prob_col: sell_prob,
                    "Time-to-Profit (Days)": ttp_days,
                    "Confidence %": round(confidence, 1),
                    "Patch Catalyst": catalyst_label,
                }
            )

        df = pd.DataFrame(rows)
        if not df.empty:
            df = df.sort_values(by="Expected Net ROI %", ascending=False).reset_index(drop=True)
        return df

    def _compute_regional_arbitrage(
        self,
        orders_df: pd.DataFrame,
        vol_stats: dict[int, dict[str, float]],
        type_map: dict[int, dict],
        source_region_id: int,
        source_station_id: int,
    ) -> pd.DataFrame:
        src_sells = orders_df[
            (orders_df["region_id"] == source_region_id)
            & (orders_df["location_id"] == source_station_id)
            & (orders_df["is_buy_order"] == 0)
        ]
        if src_sells.empty:
            return pd.DataFrame()

        src_agg = src_sells.groupby("type_id").agg(
            src_sell_price=("price", "min"),
            src_avail=("volume_remain", "sum"),
        )

        b_fee = self.fees.broker_fee_rate
        s_tax = self.fees.sales_tax_rate
        prob_col = f"Sell Prob ({self.horizon_days}d) %"

        hub_vol_factor = {
            10000002: 1.00,
            10000043: 0.32,
            10000032: 0.22,
            10000030: 0.14,
            10000042: 0.12,
        }

        frames: list[pd.DataFrame] = []
        for hub in TRADE_HUBS.values():
            if hub.region_id == source_region_id:
                continue
            dst_sells = orders_df[
                (orders_df["region_id"] == hub.region_id)
                & (orders_df["location_id"] == hub.station_id)
                & (orders_df["is_buy_order"] == 0)
            ]
            if dst_sells.empty:
                continue

            dst_agg = dst_sells.groupby("type_id").agg(
                dst_sell_price=("price", "min"),
                dst_orders=("order_id", "count"),
            )
            joined = src_agg.join(dst_agg, how="inner").reset_index()
            if joined.empty:
                continue

            src_p = joined["src_sell_price"].to_numpy(dtype=float)
            dst_p = joined["dst_sell_price"].to_numpy(dtype=float)
            src_avail = joined["src_avail"].to_numpy(dtype=float)
            dst_orders = joined["dst_orders"].to_numpy(dtype=int)
            tids = joined["type_id"].to_numpy(dtype=int)

            net_dst_rev = dst_p * (1.0 - b_fee - s_tax)
            net_profit = net_dst_rev - src_p
            roi_pct = np.where(src_p > 0.0, (net_profit / src_p) * 100.0, 0.0)

            if not self.include_all_margins:
                mask = (src_p > 0.0) & (dst_p > src_p * 1.08) & (roi_pct >= 6.0) & (roi_pct <= 500.0)
                if not np.any(mask):
                    continue
                tids = tids[mask]
                src_p = src_p[mask]
                dst_p = dst_p[mask]
                src_avail = src_avail[mask]
                dst_orders = dst_orders[mask]
                net_profit = net_profit[mask]
                roi_pct = roi_pct[mask]

            v_scale = hub_vol_factor.get(hub.region_id, 0.20)
            pkg_vols = np.array(
                [max(0.01, float(type_map.get(int(t), {"volume": 1.0})["volume"])) for t in tids],
                dtype=float,
            )
            isk_per_m3 = net_profit / pkg_vols

            base_daily = np.array(
                [vol_stats[int(t)]["mean_vol"] if int(t) in vol_stats else 8.0 for t in tids],
                dtype=float,
            )
            batch_units = np.minimum(src_avail, np.maximum(1.0, np.round(base_daily * v_scale * 2.0))).astype(int)

            mean_v = np.maximum(0.25, base_daily * v_scale)
            std_v = np.array(
                [
                    (vol_stats[int(t)]["std_vol"] * v_scale)
                    if int(t) in vol_stats
                    else (8.0 * v_scale * 0.55)
                    for t in tids
                ],
                dtype=float,
            )
            active_ratio = np.array(
                [vol_stats[int(t)]["active_ratio"] if int(t) in vol_stats else 0.85 for t in tids],
                dtype=float,
            )

            capture_share = np.clip(0.35 / (1.0 + np.maximum(1, dst_orders) * 0.06), 0.05, 0.45)
            daily_fill_mean = np.maximum(0.15, mean_v * capture_share)
            daily_fill_std = np.maximum(
                0.10, np.sqrt((std_v * capture_share) ** 2 + (0.25 * daily_fill_mean) ** 2)
            )
            cv = np.minimum(1.5, std_v / mean_v)
            dst_sell_days = np.clip((batch_units / daily_fill_mean) * (1.0 + 0.30 * cv), 0.4, 45.0)
            ttp_days = np.round(0.25 + dst_sell_days, 1)

            expected_cap_h = self.horizon_days * daily_fill_mean
            std_cap_h = math.sqrt(self.horizon_days) * daily_fill_std
            z = (expected_cap_h - batch_units) / np.maximum(0.05, std_cap_h)
            sell_prob = np.round(np.clip(_norm_cdf_vec(z) * active_ratio * 100.0, 1.0, 99.5), 1)

            item_names = [type_map.get(int(t), {"name": f"Type {t}"})["name"] for t in tids]
            frames.append(
                pd.DataFrame(
                    {
                        "Type ID": tids,
                        "Item Name": item_names,
                        "Destination Hub": hub.short_name,
                        "Source Sell (ISK)": np.round(src_p, 2),
                        "Dest. Sell (ISK)": np.round(dst_p, 2),
                        "Net Profit / Unit": np.round(net_profit, 2),
                        "Net ROI %": np.round(roi_pct, 2),
                        "ISK / m³": np.round(isk_per_m3, 0),
                        "Batch Units": batch_units,
                        prob_col: sell_prob,
                        "Time-to-Profit (Days)": ttp_days,
                        "Batch Profit (ISK)": np.round(net_profit * batch_units, 0),
                    }
                )
            )

        if not frames:
            return pd.DataFrame()
        df = pd.concat(frames, ignore_index=True)
        return df.sort_values(by="Batch Profit (ISK)", ascending=False).reset_index(drop=True)

    def _compute_hub_metrics(self, orders_df: pd.DataFrame) -> pd.DataFrame:
        rows = []
        for hub in TRADE_HUBS.values():
            sub = orders_df[
                (orders_df["region_id"] == hub.region_id)
                & (orders_df["location_id"] == hub.station_id)
            ]
            if sub.empty:
                sub = orders_df[orders_df["region_id"] == hub.region_id]
            buys = sub[sub["is_buy_order"] == 1]
            sells = sub[sub["is_buy_order"] == 0]

            buy_isk = float((buys["price"] * buys["volume_remain"]).sum())
            sell_isk = float((sells["price"] * sells["volume_remain"]).sum())
            ratio = (buy_isk / sell_isk * 100.0) if sell_isk > 0 else 0.0

            rows.append(
                {
                    "Hub Station": hub.name,
                    "Short Name": hub.short_name,
                    "Region ID": hub.region_id,
                    "Active Buy Orders": int(len(buys)),
                    "Active Sell Orders": int(len(sells)),
                    "Unique Items Listed": int(sub["type_id"].nunique()),
                    "Buy Order Depth (ISK)": round(buy_isk, 0),
                    "Sell Order Depth (ISK)": round(sell_isk, 0),
                    "Buy/Sell Liquidity %": round(ratio, 2),
                }
            )
        return pd.DataFrame(rows)

    def seed_demo_data(self) -> None:
        demo_items = [
            (2048, "Damage Control II", 5.0, 615),
            (31790, "Medium Core Defense Field Extender II", 10.0, 968),
            (11269, "Multispectrum Energized Membrane II", 5.0, 549),
            (2281, "Multispectrum Shield Hardener II", 5.0, 547),
            (1952, "50MN Cold-Gas Enduring Microwarpdrive", 10.0, 542),
            (14264, "Republic Fleet Large Shield Extender", 10.0, 545),
            (15895, "Caldari Navy Warp Scrambler", 5.0, 591),
            (3244, "Imperial Navy Stasis Webifier", 5.0, 588),
            (13945, "Domination 100MN Afterburner", 25.0, 542),
            (19323, "Dread Guristas Multispectrum Shield Hardener", 5.0, 547),
            (29001, "Gist X-Type X-Large Shield Booster", 50.0, 546),
            (18881, "Corpus X-Type Large Armor Repairer", 25.0, 536),
            (44992, "Pithum C-Type Multispectrum Shield Hardener", 5.0, 547),
            (2456, "Hobgoblin II", 5.0, 837),
            (28213, "Caldari Navy Vespa", 10.0, 837),
            (40520, "Large Skill Injector", 0.01, 1888),
        ]
        self.db.upsert_inv_types(demo_items)

        rng = random.Random(42)
        orders = []
        oid = 9_000_000_000
        today = datetime.utcnow().date()

        for hub_idx, hub in enumerate(TRADE_HUBS.values()):
            hub_markup = 1.0 + (hub_idx * 0.085)
            for tid, name, vol, _ in demo_items:
                base_price = (tid % 500 + 25) * 185_000.0 * hub_markup
                if tid == 40520:
                    base_price = 715_000_000.0 * (1.0 + hub_idx * 0.012)

                high_buy = base_price * 0.87
                low_sell = base_price * 1.04

                for i in range(rng.randint(3, 8)):
                    oid += 1
                    orders.append(
                        {
                            "order_id": oid,
                            "location_id": hub.station_id,
                            "type_id": tid,
                            "is_buy_order": True,
                            "price": round(high_buy * (1.0 - i * 0.012), 2),
                            "volume_remain": rng.randint(40, 180),
                            "volume_total": 200,
                        }
                    )
                    oid += 1
                    orders.append(
                        {
                            "order_id": oid,
                            "location_id": hub.station_id,
                            "type_id": tid,
                            "is_buy_order": False,
                            "price": round(low_sell * (1.0 + i * 0.015), 2),
                            "volume_remain": rng.randint(50, 220),
                            "volume_total": 250,
                        }
                    )

                if hub.region_id == 10000002:
                    hist_entries = []
                    walk = base_price * 1.08
                    for d in range(60, -1, -1):
                        dt = (today - timedelta(days=d)).isoformat()
                        drift = -0.0025 if tid in (15895, 3244, 44992) else 0.0005
                        walk = max(1000.0, walk * (1.0 + drift + rng.uniform(-0.025, 0.025)))
                        hist_entries.append(
                            {
                                "date": dt,
                                "average": round(walk, 2),
                                "highest": round(walk * 1.04, 2),
                                "lowest": round(walk * 0.96, 2),
                                "volume": rng.randint(45, 420),
                                "order_count": rng.randint(15, 95),
                            }
                        )
                    self.db.upsert_history(hub.region_id, tid, hist_entries)

        self.db.replace_region_orders(10000002, [o for o in orders if o["location_id"] == 60003760])
        for hub in list(TRADE_HUBS.values())[1:]:
            self.db.replace_region_orders(
                hub.region_id, [o for o in orders if o["location_id"] == hub.station_id]
            )

        self.db.replace_patch_catalysts(
            [
                {
                    "patch_title": "Patch Notes - Version 24.02 (Demo Seed)",
                    "patch_date": today.isoformat(),
                    "patch_url": "https://www.eveonline.com/news/t/patch-notes",
                    "type_id": 3244,
                    "item_name": "Imperial Navy Stasis Webifier",
                    "sentiment": "SUPPLY COST UP (BULLISH)",
                    "score_multiplier": 1.25,
                    "snippet": "Increased the LP store costs of the 5-run Imperial Navy Stasis Webifier blueprint copies.",
                },
                {
                    "patch_title": "Patch Notes - Version 24.02 (Demo Seed)",
                    "patch_date": today.isoformat(),
                    "patch_url": "https://www.eveonline.com/news/t/patch-notes",
                    "type_id": 15895,
                    "item_name": "Caldari Navy Warp Scrambler",
                    "sentiment": "BUFF / META DEMAND UP",
                    "score_multiplier": 1.20,
                    "snippet": "Factional Warfare frigate and destroyer adjustments increasing tackle module turnover.",
                },
            ]
        )