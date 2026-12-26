#!/usr/bin/env python3
"""
Antigravity Division 4: Quant Strategy Lab
Combined 4-Market Equal-Weight Portfolio Equity Curve & 4x4 Correlation Matrix (2021-2026)

Replays the 4 PRO-approved champion strategies strictly causally (Ex-Ante 5-slot, normal friction)
to measure cross-market diversification benefits, combined Sharpe/CAGR/MaxDD, and pairwise correlation.
Outputs `results/portfolio_analytics.json` for the public dashboard.
"""
from __future__ import annotations

import json
import math
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Dict, List

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import research_loop as rl

TWT = timezone(timedelta(hours=8))
ANALYTICS_PATH = ROOT / "results" / "portfolio_analytics.json"

CHAMPION_SPECS = [
    ("TW_50_1D", "TW50_G9_VN_A50_BZ08_Z10_OPEN_H10", "🇹🇼 台股 1D (TW-80)", "#38bdf8"),
    ("US_50_1D", "US50_G7R_B2050_BR2_15_RS5_VSP12_OPEN_H5", "🇺🇸 美股 1D (US-100)", "#a78bfa"),
    ("CRYPTO_50_1D", "CRYPTO50_G6_B50_R22_A10_LIM06_S5", "🪙 加密 1D (Crypto-50)", "#10b981"),
    ("CRYPTO_50_4H", "CRYPTO4H_G11_B40_K125_Z12_V20_RS_S36", "⚡ 加密 4H (Crypto-50)", "#f59e0b"),
]

EVAL_SLICES = {"Y2021", "BEAR_2022", "Y2023", "CAL_2024", "Y2025", "Y2026_OOS"}


def _simulate_daily_equity_series(universe: dict, hyp: dict, slot_weight: float = 0.20, max_slots: int = 5) -> dict:
    """Exact Ex-Ante 5-slot replay returning daily end-of-day close-MTM equity and summary metrics."""
    mkey = hyp["market"]
    entry_fn = rl.FN_REGISTRY[hyp["entry"]]
    exit_fn = rl.FN_REGISTRY[hyp["exit"]]
    params = hyp["params"]

    sigs = rl.collect_ex_ante_signals(universe, entry_fn, params)
    all_dates = [d for d in universe["all_dates"] if rl.classify_slice(d) in EVAL_SLICES]
    if not all_dates:
        return {"daily_eq": {}, "trades": 0, "win_rate_pct": 0.0, "profit_factor": 0.0, "mdd_pct": 0.0}

    max_per_day = int(params.get("max_entries_per_day", 2))
    accepted = []
    active = []
    realized_eq = 1.0
    peak_mtm = 1.0
    mtm_mdd = 0.0
    last_close: Dict[str, float] = {}
    entries_today: Dict[str, int] = {}
    daily_eq: Dict[str, float] = {}

    start_d, end_d = all_dates[0], all_dates[-1]
    for d in universe["all_dates"]:
        if d < start_d:
            continue
        if d > end_d and not active:
            break
        day_key = d[:10]
        if d <= end_d and rl.classify_slice(d) in EVAL_SLICES:
            free_slots = max_slots - len(active)
            day_rem = max(0, max_per_day - entries_today.get(day_key, 0))
            order_cap = min(free_slots, day_rem)
            if order_cap > 0 and d in sigs:
                active_syms = {p["sym"] for p in active}
                day_cands = [c for c in sigs[d] if c[1] not in active_syms and c[3] in EVAL_SLICES]
                for _, sym, sig_i, sl_id in day_cands[:order_cap]:
                    sdata = universe["data"][sym]
                    res = rl._execute_causal_trade(mkey, sym, sdata["bars"], sdata["ind"], hyp["id"], exit_fn, params, sig_i, sl_id)
                    if res is not None:
                        tr, _ = res
                        entries_today[day_key] = entries_today.get(day_key, 0) + 1
                        norm_c, _ = rl.round_trip_costs_pct(mkey, sym)
                        active.append({"sym": sym, "trade": tr, "cost_pct": norm_c})
                        last_close[sym] = tr.entry_price

        if active:
            still_open = []
            for p in active:
                tr = p["trade"]
                if tr.exit_dt <= d:
                    realized_eq *= (1.0 + slot_weight * (tr.net_ret_pct / 100.0))
                    accepted.append(tr)
                else:
                    still_open.append(p)
            active = still_open

            unr_frac = 0.0
            for p in active:
                sym = p["sym"]
                sdata = universe["data"][sym]
                idx = sdata["date_to_idx"].get(d)
                if idx is not None:
                    c_val = sdata["bars"][idx].close
                    last_close[sym] = c_val
                else:
                    c_val = last_close.get(sym, p["trade"].entry_price)
                unr_pct = (c_val - p["trade"].entry_price) / p["trade"].entry_price * 100.0 - p["cost_pct"]
                unr_frac += slot_weight * (unr_pct / 100.0)
            mtm_eq = realized_eq * max(0.05, 1.0 + unr_frac)
        else:
            mtm_eq = realized_eq

        peak_mtm = max(peak_mtm, mtm_eq)
        mtm_mdd = max(mtm_mdd, (peak_mtm - mtm_eq) / peak_mtm * 100.0)
        # Keep the last bar of each calendar day (handles both 1D and 4H seamlessly)
        daily_eq[day_key] = mtm_eq

    m = rl.compute_metrics(accepted, use_stress_cost=False, slot_weight=slot_weight)
    return {
        "daily_eq": daily_eq,
        "trades": m["trades"],
        "win_rate_pct": m["win_rate_pct"],
        "profit_factor": m["profit_factor"],
        "mdd_pct": round(mtm_mdd, 2),
    }


def _pearson(xs: List[float], ys: List[float]) -> float:
    n = len(xs)
    if n < 10:
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
    dx = math.sqrt(sum((a - mx) ** 2 for a in xs))
    dy = math.sqrt(sum((b - my) ** 2 for b in ys))
    if dx <= 1e-12 or dy <= 1e-12:
        return 0.0
    return round(num / (dx * dy), 3)


def _series_stats(eq_list: List[float], dates: List[str], ann_factor: float = 365.0) -> dict:
    if len(eq_list) < 2:
        return {"totalReturnPct": 0.0, "cagrPct": 0.0, "maxDrawdownPct": 0.0, "sharpe": 0.0, "calmar": 0.0, "activeDaysPct": 0.0}
    rets = []
    peak = eq_list[0]
    mdd = 0.0
    active_days = 0
    for i in range(1, len(eq_list)):
        r = (eq_list[i] / eq_list[i - 1]) - 1.0 if eq_list[i - 1] > 0 else 0.0
        rets.append(r)
        if abs(r) > 1e-9:
            active_days += 1
        peak = max(peak, eq_list[i])
        mdd = max(mdd, (peak - eq_list[i]) / peak * 100.0)

    total_ret = (eq_list[-1] / eq_list[0] - 1.0) * 100.0
    d0 = datetime.strptime(dates[0], "%Y-%m-%d")
    d1 = datetime.strptime(dates[-1], "%Y-%m-%d")
    yrs = max(0.5, (d1 - d0).days / 365.25)
    cagr = ((eq_list[-1] / eq_list[0]) ** (1.0 / yrs) - 1.0) * 100.0 if eq_list[-1] > 0 else -100.0
    mean_r = sum(rets) / len(rets)
    var_r = sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets) - 1)
    sd_r = math.sqrt(var_r)
    sharpe = (mean_r / sd_r) * math.sqrt(ann_factor) if sd_r > 1e-12 else 0.0
    calmar = (cagr / mdd) if mdd > 0.01 else 99.0

    # Per-calendar-year returns
    yearly: Dict[str, float] = {}
    by_yr: Dict[str, List[float]] = {}
    for dt_s, eq_v in zip(dates, eq_list):
        by_yr.setdefault(dt_s[:4], []).append(eq_v)
    prev_end = eq_list[0]
    for yr in sorted(by_yr):
        end_v = by_yr[yr][-1]
        yearly[yr] = round((end_v / prev_end - 1.0) * 100.0, 2) if prev_end > 0 else 0.0
        prev_end = end_v

    return {
        "totalReturnPct": round(total_ret, 2),
        "cagrPct": round(cagr, 2),
        "maxDrawdownPct": round(mdd, 2),
        "sharpe": round(sharpe, 2),
        "calmar": round(calmar, 2),
        "activeDaysPct": round(active_days / max(1, len(rets)) * 100.0, 1),
        "yearlyReturnsPct": yearly,
    }


def build_portfolio_analytics() -> dict:
    hyp_map = {h["id"]: h for h in rl.HYPOTHESIS_QUEUE}
    per_market_raw = {}
    all_day_set = set()

    for mkey, hid, label, color in CHAMPION_SPECS:
        hyp = hyp_map.get(hid)
        if not hyp:
            raise RuntimeError(f"Champion hypothesis {hid} not found in HYPOTHESIS_QUEUE")
        print(f"[ANALYTICS] Replaying {mkey} champion {hid}...")
        u = rl.load_market_universe(mkey)
        sim = _simulate_daily_equity_series(u, hyp)
        per_market_raw[mkey] = {"sim": sim, "id": hid, "label": label, "color": color}
        all_day_set.update(sim["daily_eq"].keys())

    all_days = sorted(d for d in all_day_set if d >= "2021-01-01")
    if len(all_days) < 30:
        raise RuntimeError("Insufficient aligned calendar days for portfolio analytics")

    aligned_eq: Dict[str, List[float]] = {}
    daily_rets: Dict[str, List[float]] = {}
    for mkey, _, _, _ in CHAMPION_SPECS:
        dm = per_market_raw[mkey]["sim"]["daily_eq"]
        cur = 1.0
        series = []
        for d in all_days:
            if d in dm:
                cur = dm[d]
            series.append(cur)
        aligned_eq[mkey] = series
        daily_rets[mkey] = [
            ((series[i] / series[i - 1]) - 1.0) if series[i - 1] > 0 else 0.0
            for i in range(1, len(series))
        ]

    # Equal-weight 4-market combined portfolio (25% each, daily rebalanced)
    mkeys = [x[0] for x in CHAMPION_SPECS]
    comb_eq = [1.0]
    for i in range(len(all_days) - 1):
        avg_r = sum(daily_rets[m][i] for m in mkeys) / len(mkeys)
        comb_eq.append(comb_eq[-1] * (1.0 + avg_r))

    # 4x4 Correlation Matrix on daily returns
    corr_matrix: Dict[str, Dict[str, float]] = {}
    off_diag = []
    for m1 in mkeys:
        corr_matrix[m1] = {}
        for m2 in mkeys:
            c = 1.0 if m1 == m2 else _pearson(daily_rets[m1], daily_rets[m2])
            corr_matrix[m1][m2] = c
            if m1 < m2:
                off_diag.append(c)
    avg_pairwise_corr = round(sum(off_diag) / len(off_diag), 3) if off_diag else 0.0

    # Downsample to weekly (every 5th day + final day) for sleek lightweight SVG plotting
    step = 5
    idxs = list(range(0, len(all_days), step))
    if idxs[-1] != len(all_days) - 1:
        idxs.append(len(all_days) - 1)

    market_summaries = []
    for mkey, hid, label, color in CHAMPION_SPECS:
        st = _series_stats(aligned_eq[mkey], all_days)
        sim = per_market_raw[mkey]["sim"]
        market_summaries.append({
            "market": mkey,
            "strategyId": hid,
            "label": label,
            "color": color,
            "trades": sim["trades"],
            "winRatePct": sim["win_rate_pct"],
            "profitFactor": sim["profit_factor"],
            **st,
        })

    comb_stats = _series_stats(comb_eq, all_days)
    payload = {
        "generatedAt": datetime.now(TWT).strftime("%Y-%m-%d %H:%M:%S"),
        "timezone": "Asia/Taipei",
        "window": {"start": all_days[0], "end": all_days[-1], "calendarDays": len(all_days)},
        "weighting": "Equal-Weight 4-Market (25% TW 1D / 25% US 1D / 25% Crypto 1D / 25% Crypto 4H · Ex-Ante 5-Slot Normal Cost)",
        "combined": {
            **comb_stats,
            "avgPairwiseCorrelation": avg_pairwise_corr,
        },
        "markets": market_summaries,
        "correlationMatrix": {
            "order": mkeys,
            "labels": {m: lbl for m, _, lbl, _ in CHAMPION_SPECS},
            "values": corr_matrix,
        },
        "series": {
            "dates": [all_days[i] for i in idxs],
            "combined": [round(comb_eq[i] * 100.0, 2) for i in idxs],
            "markets": {
                m: [round(aligned_eq[m][i] * 100.0, 2) for i in idxs]
                for m in mkeys
            },
        },
    }
    ANALYTICS_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"[ANALYTICS] Saved results/portfolio_analytics.json | Combined Ret={comb_stats['totalReturnPct']:+.1f}% "
        f"CAGR={comb_stats['cagrPct']:+.1f}% MDD={comb_stats['maxDrawdownPct']:.2f}% Sharpe={comb_stats['sharpe']:.2f} "
        f"AvgCorr={avg_pairwise_corr:+.3f}"
    )
    return payload


def ensure_fresh_portfolio_analytics(max_age_days: int = 7) -> dict | None:
    if ANALYTICS_PATH.exists():
        age_sec = time.time() - ANALYTICS_PATH.stat().st_mtime
        if age_sec < max_age_days * 86400:
            return None
    return build_portfolio_analytics()


if __name__ == "__main__":
    if "--force" in sys.argv or not ANALYTICS_PATH.exists():
        build_portfolio_analytics()
    else:
        res = ensure_fresh_portfolio_analytics(max_age_days=7)
        if res is None:
            print("[ANALYTICS] results/portfolio_analytics.json is fresh (<7d); pass --force to rebuild.")
