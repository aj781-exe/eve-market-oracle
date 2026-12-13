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

            # Pre-index destination buy order tiers (descending price) for depth walking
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

            # Route A: Relist via Sell Order at destination (Broker Fee + Sales Tax)
            has_dst_sell = dst_p > 0.0
            net_dst_rev = dst_p * (1.0 - b_fee - s_tax)
            net_profit = np.where(has_dst_sell, net_dst_rev - src_p, 0.0)
            roi_pct = np.where(has_dst_sell & (src_p > 0.0), (net_profit / src_p) * 100.0, 0.0)

            # Route B: Instant Dump to Destination Buy Orders (Sales Tax only, depth-walked)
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