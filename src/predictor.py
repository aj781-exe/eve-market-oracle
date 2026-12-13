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
    _cached_type_map: dict[int, dict] | None = None
    _cached_orders_df: pd.DataFrame | None = None
    _cached_patches_df: pd.DataFrame | None = None
    _cached_hist_by_region: dict[int, pd.DataFrame] = {}
    _cached_vol_stats_by_region: dict[int, dict[int, dict[str, float]]] = {}

    @classmethod
    def invalidate_cache(cls) -> None:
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
            # Purge any pre-v1.4 legacy demo history before reading history rows
            if self.db.get_meta("purged_legacy_demo_hist_v1", "0") != "1":
                conn = getattr(self.db, "conn", None) or getattr(self.db, "_conn", None)
                if conn is not None:
                    try:
                        with conn:
                            conn.execute("DELETE FROM market_history")
                            conn.execute("DELETE FROM http_cache WHERE url LIKE '%/history/%'")
                    except Exception:
                        pass
                self.db.set_meta("purged_legacy_demo_hist_v1", "1")
                self.db.set_meta("demo_history_seeded", "0")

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
        type_map, orders_df, hist_df, patches_raw_df, vol_stats = self._get_cached_tables(primary_region_id)

        patch_boost: dict[int, tuple[str, float]] = {}
        if not patches_raw_df.empty:
            for tid, sent, mult in zip(
                patches_raw_df["type_id"], patches_raw_df["sentiment"], patches_raw_df["score_multiplier"]
            ):
                tid_int = int(tid)
                if tid_int not in patch_boost:
                    patch_boost[tid_int] = (str(sent), float(mult))

        mer_isk_adj_pct = float(self.db.get_meta("mer_isk_adj_pct", "0.50") or "0.50")

        margin_df = self._compute_margin_finder(
            orders_df, vol_stats, type_map, patch_boost, primary_region_id, primary_station_id
        )
        trends_df = self._compute_trend_predictor(
            orders_df,
            hist_df,
            vol_stats,
            type_map,
            patch_boost,
            primary_region_id,
            primary_station_id,
            mer_isk_adj_pct=mer_isk_adj_pct,
        )
        hauling_df = self._compute_regional_arbitrage(
            orders_df, vol_stats, type_map, primary_region_id, primary_station_id
        )
        hubs_df = self._compute_hub_metrics(orders_df)
        patches_view_df = self._format_patches_view(patches_raw_df)

        return {
            "margin": margin_df,
            "trends": trends_df,
            "hauling": hauling_df,
            "hubs": hubs_df,
            "patches": patches_view_df,
        }

    @staticmethod
    def _format_patches_view(patches_raw_df: pd.DataFrame) -> pd.DataFrame:
        if patches_raw_df.empty:
            return pd.DataFrame(
                columns=[
                    "Patch Date",
                    "Patch Title",
                    "Type ID",
                    "Item Name",
                    "Impact",
                    "Multiplier",
                    "Patch Note Snippet",
                    "Patch URL",
                ]
            )
        return pd.DataFrame(
            {
                "Patch Date": patches_raw_df["patch_date"],
                "Patch Title": patches_raw_df["patch_title"],
                "Type ID": patches_raw_df["type_id"].astype(int),
                "Item Name": patches_raw_df["item_name"],
                "Impact": patches_raw_df["sentiment"],
                "Multiplier": patches_raw_df["score_multiplier"].round(2),
                "Patch Note Snippet": patches_raw_df["snippet"],
                "Patch URL": patches_raw_df["patch_url"],
            }
        )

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

    @staticmethod
    def _multi_horizon_ridge_fair_value(
        prices: np.ndarray, vols: np.ndarray, horizon_days: int
    ) -> tuple[float, float, float]:
        """
        Recency-weighted Ridge regression across yearly (365d), quarterly (90d),
        monthly (30d), and weekly (7d) rolling windows.
        Returns (predicted_fair_value, r2_fit_quality, mu_30).
        """
        n = len(prices)
        w_365 = prices[-365:]
        w_90 = prices[-90:]
        w_30 = prices[-30:]
        w_7 = prices[-7:]

        mu_365 = float(np.median(w_365))
        mu_90 = float(np.median(w_90))
        mu_30 = float(np.median(w_30))
        mu_7 = float(np.average(w_7, weights=np.maximum(1.0, vols[-7:])))

        structural_anchor = (0.15 * mu_365) + (0.20 * mu_90) + (0.35 * mu_30) + (0.30 * mu_7)

        if mu_365 > 0 and mu_30 < mu_365 * 0.80:
            structural_anchor = min(structural_anchor, mu_30 * 1.15)

        if n < 45:
            return structural_anchor, 0.55, mu_30

        h = min(horizon_days, max(3, n // 6))
        s = pd.Series(prices)
        v_s = pd.Series(np.maximum(1.0, vols))

        f_yr = s.rolling(min(365, n), min_periods=15).median().to_numpy()
        f_qtr = s.rolling(min(90, n), min_periods=10).median().to_numpy()
        f_mo = s.rolling(min(30, n), min_periods=7).median().to_numpy()
        f_wk = s.rolling(7, min_periods=3).mean().to_numpy()
        vol_ratio = (v_s.rolling(7, min_periods=1).mean() / v_s.rolling(60, min_periods=5).mean()).to_numpy()

        valid_end = n - h
        start_idx = 15
        if valid_end - start_idx < 20:
            return structural_anchor, 0.60, mu_30

        X = np.column_stack(
            [
                np.ones(valid_end - start_idx),
                f_yr[start_idx:valid_end],
                f_qtr[start_idx:valid_end],
                f_mo[start_idx:valid_end],
                f_wk[start_idx:valid_end],
                vol_ratio[start_idx:valid_end] * f_mo[start_idx:valid_end],
            ]
        )
        y = prices[start_idx + h : valid_end + h]

        sample_age = np.arange(len(y) - 1, -1, -1, dtype=float)
        sample_weights = np.exp(-sample_age / 60.0)
        W_sqrt = np.sqrt(sample_weights)[:, None]
        Xw = X * W_sqrt
        yw = y * np.sqrt(sample_weights)

        reg = np.eye(X.shape[1]) * 2.5
        reg[0, 0] = 0.0
        try:
            beta = np.linalg.solve(Xw.T @ Xw + reg, Xw.T @ yw)
            x_now = np.array([1.0, mu_365, mu_90, mu_30, mu_7, float(vol_ratio[-1]) * mu_30])
            reg_pred = float(x_now @ beta)

            y_hat = X @ beta
            ss_res = float(np.sum((y - y_hat) ** 2))
            ss_tot = float(np.sum((y - np.mean(y)) ** 2)) + 1e-9
            r2 = max(0.0, min(0.98, 1.0 - (ss_res / ss_tot)))
        except np.linalg.LinAlgError:
            reg_pred = structural_anchor
            r2 = 0.50

        blended = (0.45 * reg_pred) + (0.55 * structural_anchor)
        if mu_365 > 0 and mu_30 < mu_365 * 0.80:
            blended = min(blended, mu_30 * 1.20)
        return max(1.0, blended), r2, mu_30

    @staticmethod
    def _compute_regime_features(prices: np.ndarray, vols: np.ndarray) -> dict[str, float]:
        """Extracts multi-horizon log-slopes, EMA alignment, variance ratio, and volume flow."""
        n = len(prices)
        log_p = np.log(np.maximum(1e-6, prices))

        def _log_slope(window: int) -> float:
            seg = log_p[-window:]
            m = len(seg)
            if m < 5:
                return 0.0
            t = np.arange(m, dtype=float)
            t_mean = t.mean()
            denom = float(np.sum((t - t_mean) ** 2))
            if denom <= 0.0:
                return 0.0
            return float(np.sum((t - t_mean) * (seg - seg.mean())) / denom)

        slope_180 = _log_slope(min(180, n))
        slope_60 = _log_slope(min(60, n))
        slope_21 = _log_slope(min(21, n))

        s = pd.Series(prices)
        ema_5 = float(s.ewm(span=5, adjust=False).mean().iloc[-1])
        ema_20 = float(s.ewm(span=20, adjust=False).mean().iloc[-1])
        ema_60 = float(s.ewm(span=min(60, n), adjust=False).mean().iloc[-1])

        vr_5 = 1.0
        if n >= 25:
            r1 = np.diff(log_p[-90:])
            r5 = log_p[-90:][5:] - log_p[-90:][:-5]
            v1 = float(np.var(r1, ddof=1))
            v5 = float(np.var(r5, ddof=1))
            if v1 > 1e-12 and len(r5) >= 10:
                vr_5 = float(np.clip(v5 / (5.0 * v1), 0.25, 2.25))

        p_30 = prices[-30:]
        v_30 = vols[-30:]
        if len(p_30) >= 6:
            diffs = np.diff(p_30)
            v_tail = v_30[1:]
            up_vol = float(np.mean(v_tail[diffs > 0])) if np.any(diffs > 0) else 0.0
            dn_vol = float(np.mean(v_tail[diffs < 0])) if np.any(diffs < 0) else 0.0
            up_down_vol_ratio = (up_vol + 1.0) / (dn_vol + 1.0)
        else:
            up_down_vol_ratio = 1.0

        return {
            "slope_180": slope_180,
            "slope_60": slope_60,
            "slope_21": slope_21,
            "ema_5": ema_5,
            "ema_20": ema_20,
            "ema_60": ema_60,
            "vr_5": vr_5,
            "up_down_vol_ratio": up_down_vol_ratio,
        }

    def _compute_trend_predictor(
        self,
        orders_df: pd.DataFrame,
        hist_df: pd.DataFrame,
        vol_stats: dict[int, dict[str, float]],
        type_map: dict[int, dict],
        patch_boost: dict[int, tuple[str, float]],
        region_id: int,
        station_id: int,
        mer_isk_adj_pct: float = 0.50,
    ) -> pd.DataFrame:
        if hist_df.empty:
            return pd.DataFrame()

        hub_orders = orders_df[
            (orders_df["region_id"] == region_id) & (orders_df["location_id"] == station_id)
        ]
        if hub_orders.empty:
            hub_orders = orders_df[orders_df["region_id"] == region_id]

        sells_df = hub_orders[hub_orders["is_buy_order"] == 0].sort_values("price")
        buys_df = hub_orders[hub_orders["is_buy_order"] == 1].sort_values("price", ascending=False)

        robust_sells: dict[int, float] = {}
        for tid, grp in sells_df.groupby("type_id", sort=False):
            top3 = grp.head(3)
            robust_sells[int(tid)] = float(
                np.average(top3["price"], weights=np.maximum(1, top3["volume_remain"]))
            )

        book_imbalance: dict[int, float] = {}
        bid_depth_map: dict[int, float] = {}
        ask_depth_map: dict[int, float] = {}
        for tid, ask_p in robust_sells.items():
            sub_s = sells_df[(sells_df["type_id"] == tid) & (sells_df["price"] <= ask_p * 1.15)]
            ask_depth_map[tid] = float((sub_s["price"] * sub_s["volume_remain"]).sum())
        for tid, grp in buys_df.groupby("type_id", sort=False):
            tid_int = int(tid)
            ref_p = robust_sells.get(tid_int, float(grp["price"].iloc[0]))
            sub_b = grp[grp["price"] >= ref_p * 0.80]
            bid_depth_map[tid_int] = float((sub_b["price"] * sub_b["volume_remain"]).sum())
        for tid in robust_sells:
            bd = bid_depth_map.get(tid, 0.0)
            ad = ask_depth_map.get(tid, 0.0)
            book_imbalance[tid] = (bd - ad) / (bd + ad + 1e-9)

        comp_counts = hub_orders.groupby("type_id")["order_id"].count().to_dict()

        b_fee = self.fees.broker_fee_rate
        s_tax = self.fees.sales_tax_rate
        min_vol = self.fees.min_daily_volume
        prob_col = f"Sell Prob ({self.horizon_days}d) %"

        horizon_mer_pct = mer_isk_adj_pct * (self.horizon_days / 30.0)
        mer_mult = 1.0 + (max(-3.0, min(3.0, horizon_mer_pct)) / 100.0)

        parsed_dates = pd.to_datetime(hist_df["date"], errors="coerce")
        ref_latest_dt = parsed_dates.max()
        if pd.isna(ref_latest_dt):
            ref_latest_dt = pd.Timestamp.utcnow().tz_localize(None)

        rows = []
        for tid, group in hist_df.groupby("type_id", sort=False):
            tid = int(tid)
            if len(group) < 15 or tid not in robust_sells:
                continue

            grp_dates = pd.to_datetime(group["date"], errors="coerce")
            latest_item_dt = grp_dates.max()
            if pd.isna(latest_item_dt) or (ref_latest_dt - latest_item_dt).days > 7:
                continue

            prices = group["average"].to_numpy(dtype=float)
            highs = group["highest"].to_numpy(dtype=float)
            vols = group["volume"].to_numpy(dtype=float)

            mean_daily_vol = float(np.mean(vols[-30:]))
            if not self.include_all_margins and mean_daily_vol < min_vol:
                continue

            recent_prices = prices[-90:]
            recent_highs = highs[-90:]
            hist_p10 = float(np.percentile(recent_prices, 10))
            hist_p50 = float(np.percentile(recent_prices, 50))
            hist_p90 = float(np.percentile(recent_prices, 90))
            hist_ceiling = float(np.percentile(recent_highs, 90))

            raw_ask = float(robust_sells[tid])
            if raw_ask > hist_ceiling * 1.50 and not self.include_all_margins:
                continue
            curr_price = min(raw_ask, hist_ceiling)
            if curr_price <= 0:
                continue

            reg_feat = self._compute_regime_features(prices, vols)
            slope_180 = reg_feat["slope_180"]
            slope_60 = reg_feat["slope_60"]
            slope_21 = reg_feat["slope_21"]
            ema_5 = reg_feat["ema_5"]
            ema_20 = reg_feat["ema_20"]
            ema_60 = reg_feat["ema_60"]
            vr_5 = reg_feat["vr_5"]
            flow_ratio = reg_feat["up_down_vol_ratio"]
            imbalance = book_imbalance.get(tid, 0.0)

            catalyst_label, catalyst_mult = patch_boost.get(tid, ("—", 1.0))
            has_strong_catalyst = catalyst_mult >= 1.15

            is_secular_downtrend = (
                (slope_60 < -0.0015 and slope_21 < -0.0010 and ema_5 < ema_20)
                or (slope_180 < -0.0020 and slope_60 < -0.0012 and ema_20 < ema_60 and curr_price < ema_20)
            )

            reg_fair_raw, r2_quality, mu_30 = self._multi_horizon_ridge_fair_value(
                prices, vols, self.horizon_days
            )

            drift_decay = math.exp(min(0.0, slope_21) * self.horizon_days)
            fair_value_isk = reg_fair_raw * mer_mult * drift_decay

            fair_value_isk = max(hist_p10, min(hist_p90, fair_value_isk))
            if is_secular_downtrend and not has_strong_catalyst:
                fair_value_isk = min(fair_value_isk, ema_20)
            elif curr_price >= mu_30 * 0.85:
                fair_value_isk = min(fair_value_isk, curr_price * 1.25)
            else:
                fair_value_isk = min(fair_value_isk, mu_30 * 1.15)

            if not self.include_all_margins and fair_value_isk > curr_price * 2.50:
                continue

            undervalued_pct = (
                ((fair_value_isk - curr_price) / fair_value_isk) * 100.0 if fair_value_isk > 0 else 0.0
            )

            sma_30 = float(np.mean(prices[-30:]))
            std_30 = float(np.std(prices[-30:])) or (sma_30 * 0.03)
            z_score = (curr_price - sma_30) / std_30

            y = prices[-30:] - sma_30
            if len(y) >= 10 and np.std(y[:-1]) > 0:
                phi = float(np.corrcoef(y[:-1], y[1:])[0, 1])
                phi = min(0.95, max(0.15, phi))
                half_life = float(-np.log(2.0) / np.log(phi))
            else:
                half_life = 7.0

            regime_bonus = 0.0
            if vr_5 < 0.85:
                regime_bonus += 5.0
            elif vr_5 > 1.15:
                regime_bonus -= 6.0
            if flow_ratio >= 1.10:
                regime_bonus += 4.0
            elif flow_ratio < 0.75:
                regime_bonus -= 5.0
            regime_bonus += float(np.clip(imbalance * 8.0, -6.0, 6.0))

            if has_strong_catalyst and curr_price <= hist_p90 and fair_value_isk >= curr_price * 1.02:
                signal = "PATCH CATALYST UNDERVALUED"
                target_exit = min(
                    hist_ceiling, max(fair_value_isk, curr_price * 1.04) * min(1.12, catalyst_mult)
                )
                trend_window = min(28.0, max(5.0, half_life * 1.2))
                confidence = min(92.0, max(35.0, 62.0 + r2_quality * 22.0 + max(0.0, undervalued_pct) + regime_bonus))
            elif is_secular_downtrend:
                if not self.include_all_margins:
                    continue
                signal = "SECULAR DOWNTREND (AVOID)"
                target_exit = fair_value_isk
                trend_window = round(half_life, 1)
                confidence = round(max(20.0, 45.0 + regime_bonus), 1)
            elif undervalued_pct >= 3.5 and z_score <= -0.35 and vr_5 <= 1.15 and imbalance > -0.65:
                signal = "UNDERVALUED (MEAN-REVERTING)"
                target_exit = min(hist_p90, fair_value_isk)
                trend_window = min(25.0, max(3.0, half_life))
                confidence = min(
                    90.0, max(35.0, 55.0 + r2_quality * 25.0 + min(15.0, undervalued_pct) + regime_bonus)
                )
            elif undervalued_pct >= 2.5 and curr_price < hist_p50 and slope_60 >= -0.0010 and imbalance > -0.65:
                signal = "BELOW FAIR VALUE"
                target_exit = min(hist_p90, fair_value_isk)
                trend_window = min(21.0, max(3.0, half_life * 0.9))
                confidence = min(
                    85.0, max(35.0, 52.0 + r2_quality * 22.0 + min(12.0, undervalued_pct) + regime_bonus)
                )
            elif self.include_all_margins:
                if z_score >= 1.65 or curr_price > hist_p90 * 1.05:
                    signal = "OVERVALUED / AVOID"
                else:
                    signal = "FAIRLY VALUED"
                target_exit = fair_value_isk
                trend_window = round(half_life, 1)
                confidence = round(max(25.0, 50.0 + r2_quality * 20.0 + regime_bonus), 1)
            else:
                continue

            target_exit = min(hist_ceiling, target_exit)

            net_entry = curr_price * (1.0 + b_fee)
            net_exit = target_exit * (1.0 - b_fee - s_tax)
            expected_roi = ((net_exit - net_entry) / net_entry) * 100.0

            if not self.include_all_margins and (expected_roi < 1.0 or target_exit <= curr_price):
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
                    "Valuation Signal": signal,
                    "Current Ask (ISK)": round(curr_price, 2),
                    "Fair Value (ISK)": round(fair_value_isk, 2),
                    "Undervalued %": round(undervalued_pct, 2),
                    "Target Exit (ISK)": round(target_exit, 2),
                    "Expected Net ROI %": round(expected_roi, 2),
                    "MER Horizon Adj %": round(horizon_mer_pct, 2),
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
            dst_orders = orders_df[
                (orders_df["region_id"] == hub.region_id)
                & (orders_df["location_id"] == hub.station_id)
            ]
            if dst_orders.empty:
                continue

            dst_sells = dst_orders[dst_orders["is_buy_order"] == 0]
            dst_buys = dst_orders[dst_orders["is_buy_order"] == 1]
            if dst_sells.empty and dst_buys.empty:
                continue

            if not dst_sells.empty:
                dst_sell_agg = dst_sells.groupby("type_id").agg(
                    dst_sell_price=("price", "min"),
                    dst_orders=("order_id", "count"),
                )
            else:
                dst_sell_agg = pd.DataFrame(columns=["dst_sell_price", "dst_orders"])

            if not dst_buys.empty:
                dst_buy_agg = dst_buys.groupby("type_id").agg(
                    dst_buy_price=("price", "max"),
                )
            else:
                dst_buy_agg = pd.DataFrame(columns=["dst_buy_price"])

            dst_combined = dst_sell_agg.join(dst_buy_agg, how="outer")
            joined = src_agg.join(dst_combined, how="inner").fillna(0).reset_index()
            if joined.empty:
                continue

            buy_tiers_by_tid: dict[int, list[tuple[float, int]]] = {}
            if not dst_buys.empty:
                dst_buys_sorted = dst_buys.sort_values("price", ascending=False)
                for tid_val, grp in dst_buys_sorted.groupby("type_id", sort=False):
                    buy_tiers_by_tid[int(tid_val)] = list(
                        zip(
                            grp["price"].to_numpy(dtype=float),
                            grp["volume_remain"].to_numpy(dtype=int),
                        )
                    )

            src_p = joined["src_sell_price"].to_numpy(dtype=float)
            dst_p = joined["dst_sell_price"].to_numpy(dtype=float)
            dst_buy_p = joined["dst_buy_price"].to_numpy(dtype=float)
            src_avail = joined["src_avail"].to_numpy(dtype=int)
            dst_orders_cnt = joined["dst_orders"].to_numpy(dtype=int)
            tids = joined["type_id"].to_numpy(dtype=int)

            has_dst_sell = dst_p > 0.0
            net_dst_rev = dst_p * (1.0 - b_fee - s_tax)
            net_profit = np.where(has_dst_sell, net_dst_rev - src_p, 0.0)
            roi_pct = np.where(has_dst_sell & (src_p > 0.0), (net_profit / src_p) * 100.0, 0.0)

            has_dst_buy = dst_buy_p > 0.0
            inst_profit_unit = np.where(
                has_dst_buy, dst_buy_p * (1.0 - s_tax) - src_p, 0.0
            )
            inst_roi_pct = np.where(
                has_dst_buy & (src_p > 0.0), (inst_profit_unit / src_p) * 100.0, 0.0
            )

            buy_cap_units = np.zeros(len(tids), dtype=int)
            inst_batch_profit = np.zeros(len(tids), dtype=float)
            for idx, (tid_val, sp, avail) in enumerate(zip(tids, src_p, src_avail)):
                if inst_profit_unit[idx] <= 0.0 or avail <= 0:
                    continue
                tiers = buy_tiers_by_tid.get(int(tid_val))
                if not tiers:
                    continue
                rem = int(avail)
                filled = 0
                profit_sum = 0.0
                for b_price, b_vol in tiers:
                    unit_net = b_price * (1.0 - s_tax) - sp
                    if unit_net <= 0.0 or rem <= 0:
                        break
                    take = min(rem, int(b_vol))
                    filled += take
                    profit_sum += unit_net * take
                    rem -= take
                buy_cap_units[idx] = filled
                inst_batch_profit[idx] = profit_sum

            sell_route_ok = (dst_p > src_p * 1.08) & (roi_pct >= 6.0) & (roi_pct <= 500.0)
            buy_route_ok = (
                has_dst_buy
                & (inst_roi_pct >= 4.0)
                & (inst_roi_pct <= 500.0)
                & (buy_cap_units >= 1)
                & (inst_batch_profit >= 100_000.0)
            )

            if not self.include_all_margins:
                mask = (src_p > 0.0) & (sell_route_ok | buy_route_ok)
                if not np.any(mask):
                    continue
                tids = tids[mask]
                src_p = src_p[mask]
                dst_p = dst_p[mask]
                dst_buy_p = dst_buy_p[mask]
                src_avail = src_avail[mask]
                dst_orders_cnt = dst_orders_cnt[mask]
                net_profit = net_profit[mask]
                roi_pct = roi_pct[mask]
                inst_profit_unit = inst_profit_unit[mask]
                inst_roi_pct = inst_roi_pct[mask]
                buy_cap_units = buy_cap_units[mask]
                inst_batch_profit = inst_batch_profit[mask]
                sell_route_ok = sell_route_ok[mask]
                buy_route_ok = buy_route_ok[mask]

            v_scale = hub_vol_factor.get(hub.region_id, 0.20)
            pkg_vols = np.array(
                [max(0.01, float(type_map.get(int(t), {"volume": 1.0})["volume"])) for t in tids],
                dtype=float,
            )
            best_unit_profit = np.where(
                net_profit > 0.0, np.maximum(net_profit, inst_profit_unit), inst_profit_unit
            )
            isk_per_m3 = best_unit_profit / pkg_vols

            base_daily = np.array(
                [vol_stats[int(t)]["mean_vol"] if int(t) in vol_stats else 8.0 for t in tids],
                dtype=float,
            )
            batch_units = np.minimum(
                src_avail, np.maximum(1, np.round(base_daily * v_scale * 2.0).astype(int))
            )
            sell_batch_profit = np.where(dst_p > 0.0, net_profit * batch_units, 0.0)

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

            capture_share = np.clip(0.35 / (1.0 + np.maximum(1, dst_orders_cnt) * 0.06), 0.05, 0.45)
            daily_fill_mean = np.maximum(0.15, mean_v * capture_share)
            daily_fill_std = np.maximum(
                0.10, np.sqrt((std_v * capture_share) ** 2 + (0.25 * daily_fill_mean) ** 2)
            )
            cv = np.minimum(1.5, std_v / mean_v)
            dst_sell_days = np.clip((batch_units / daily_fill_mean) * (1.0 + 0.30 * cv), 0.4, 45.0)
            ttp_days = np.where(sell_route_ok, np.round(0.25 + dst_sell_days, 1), 0.3)

            expected_cap_h = self.horizon_days * daily_fill_mean
            std_cap_h = math.sqrt(self.horizon_days) * daily_fill_std
            z = (expected_cap_h - batch_units) / np.maximum(0.05, std_cap_h)
            sell_prob = np.where(
                sell_route_ok,
                np.round(np.clip(_norm_cdf_vec(z) * active_ratio * 100.0, 1.0, 99.5), 1),
                99.5,
            )

            exit_modes = []
            for s_ok, b_ok, s_bp, i_bp in zip(
                sell_route_ok, buy_route_ok, sell_batch_profit, inst_batch_profit
            ):
                if b_ok and (not s_ok or i_bp >= s_bp * 0.85):
                    exit_modes.append("INSTANT BUY ORDER")
                elif b_ok and s_ok:
                    exit_modes.append("BOTH (BUY OR SELL)")
                else:
                    exit_modes.append("RELIST SELL ORDER")

            item_names = [type_map.get(int(t), {"name": f"Type {t}"})["name"] for t in tids]
            best_sort_profit = np.maximum(sell_batch_profit, inst_batch_profit)

            frame = pd.DataFrame(
                {
                    "Type ID": tids,
                    "Item Name": item_names,
                    "Destination Hub": hub.short_name,
                    "Best Exit Mode": exit_modes,
                    "Source Sell (ISK)": np.round(src_p, 2),
                    "Dest. Sell (ISK)": np.round(dst_p, 2),
                    "Net Profit / Unit": np.round(net_profit, 2),
                    "Net ROI %": np.round(roi_pct, 2),
                    "Dest. Buy (ISK)": np.round(dst_buy_p, 2),
                    "Instant Profit / Unit": np.round(inst_profit_unit, 2),
                    "Instant ROI %": np.round(inst_roi_pct, 2),
                    "Buy Order Cap (Units)": buy_cap_units,
                    "Instant Batch Profit (ISK)": np.round(inst_batch_profit, 0),
                    "ISK / m³": np.round(isk_per_m3, 0),
                    "Batch Units": batch_units,
                    prob_col: sell_prob,
                    "Time-to-Profit (Days)": ttp_days,
                    "Batch Profit (ISK)": np.round(sell_batch_profit, 0),
                    "_sort_profit": best_sort_profit,
                }
            )
            frames.append(frame)

        if not frames:
            return pd.DataFrame()
        df = pd.concat(frames, ignore_index=True)
        df = df.sort_values(by="_sort_profit", ascending=False).drop(columns=["_sort_profit"])
        return df.reset_index(drop=True)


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
        # Only seed temporary preview orders before first live sync; never write synthetic history rows.
        demo_items = [
            (2048, "Damage Control II", 5.0, 615, 580_000.0),
            (31790, "Medium Core Defense Field Extender I", 10.0, 968, 1_150_000.0),
            (11269, "Multispectrum Energized Membrane II", 5.0, 549, 680_000.0),
            (2281, "Multispectrum Shield Hardener II", 5.0, 547, 740_000.0),
            (1952, "50MN Cold-Gas Enduring Microwarpdrive", 10.0, 542, 420_000.0),
            (14264, "Republic Fleet Large Shield Extender", 10.0, 545, 29_500_000.0),
            (15895, "Caldari Navy Warp Scrambler", 5.0, 591, 44_000_000.0),
            (3244, "Imperial Navy Stasis Webifier", 5.0, 588, 41_500_000.0),
            (13945, "Domination 100MN Afterburner", 25.0, 542, 165_000_000.0),
            (2456, "Hobgoblin II", 5.0, 837, 465_000.0),
            (28213, "Caldari Navy Vespa", 10.0, 837, 2_850_000.0),
            (40520, "Large Skill Injector", 0.01, 1888, 725_000_000.0),
        ]
        self.db.upsert_inv_types([(t, n, v, g) for t, n, v, g, _ in demo_items])

        rng = random.Random(42)
        orders = []
        oid = 9_000_000_000

        for hub_idx, hub in enumerate(TRADE_HUBS.values()):
            hub_markup = 1.0 + (hub_idx * 0.085)
            for tid, _name, _vol, _grp, ref_price in demo_items:
                base_price = ref_price * hub_markup
                high_buy = base_price * 0.89
                low_sell = base_price * 1.03

                for i in range(rng.randint(3, 8)):
                    oid += 1
                    orders.append(
                        {
                            "order_id": oid,
                            "location_id": hub.station_id,
                            "type_id": tid,
                            "is_buy_order": True,
                            "price": round(high_buy * (1.0 - i * 0.010), 2),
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
                            "price": round(low_sell * (1.0 + i * 0.012), 2),
                            "volume_remain": rng.randint(50, 220),
                            "volume_total": 250,
                        }
                    )

        self.db.replace_region_orders(10000002, [o for o in orders if o["location_id"] == 60003760])
        for hub in list(TRADE_HUBS.values())[1:]:
            self.db.replace_region_orders(
                hub.region_id, [o for o in orders if o["location_id"] == hub.station_id]
            )