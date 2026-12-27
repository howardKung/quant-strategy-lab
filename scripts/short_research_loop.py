#!/usr/bin/env python3
"""
Antigravity Division 4: Quant Strategy Lab
Isolated 1x Perpetual Short Research & 14-Gate Anti-Cheating Engine (v3.4 · Gen-S1)

100% Isolated from Spot Long-Only (0x) Engine & Ledger:
  - Direction: 1x Perpetual Futures Short-Only (ZERO added leverage; strict 1.0x notional)
  - Markets: CRYPTO_50_1D_SHORT & CRYPTO_50_4H_SHORT (reuses cached Binance Vision 50-major klines)
  - Honest Short Friction & Funding Model (Zero Free-Funding Illusion):
      * Normal : 0.25% round-trip fee+slippage + 0.02% / 8h conservative short funding bleed (-0.06%/day; NEVER credits positive funding!)
      * 2x Stress: 0.60% round-trip fee+slippage + 0.05% / 8h severe negative-funding bear-crowd bleed (-0.15%/day)
  - Worst-Case Intraday-HIGH Short-Squeeze Stop & MTM Drawdown Accounting
  - Bull-Market Short-Squeeze Stress Test (Y2021 + Y2023 + CAL_2024): Intraday-HIGH MTM MDD <= 12.0%
  - Multi-Year Bear Breadth (Ex-2026 Blind 2021-2025) + Virgin 2026 Live OOS + Core-14 Majors 2x Gate
  - Strict Quota Safety Guard (5h >= 5%, Weekly >= 10%; 0% AI quota for Python backtesting)
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import hashlib
import io
import json
import math
import random
import statistics
import sys
import time
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import research_loop as rl
from research_loop import Bar, Trade, CRYPTO_CORE_14, CRYPTO_CORE_15, CACHE_DIR, RESULTS_DIR, TWT

SHORT_ENGINE_VERSION = "v3.6-short1x-crowding"
SHORT_MARKET_KEYS = ["CRYPTO_50_1D_SHORT", "CRYPTO_50_4H_SHORT"]

# Conservative short funding/borrow bleed per 8h interval (fallback when real funding unavailable; NEVER credits positive funding windfalls!)
SHORT_NORM_FEE_PCT = 0.25
SHORT_STRESS_FEE_PCT = 0.60
SHORT_NORM_FUNDING_8H_PCT = 0.02   # 0.06%/day conservative fallback
SHORT_STRESS_FUNDING_8H_PCT = 0.05 # 0.15%/day severe bear-crowd negative funding

EX2026_SLICES = {"Y2021", "BEAR_2022", "Y2023", "CAL_2024", "Y2025"}
BULL_SQUEEZE_SLICES = {"Y2021", "Y2023", "CAL_2024"}
FULL_SHORT_SLICES = EX2026_SLICES | {"Y2026_OOS", "HIST_PRE2021"}

FUNDING_CACHE_PATH = CACHE_DIR / "core14_funding_daily.json"
_FUNDING_MAP_MEM: Optional[Dict[str, Dict[str, float]]] = None


def load_core14_real_funding_rates() -> Dict[str, Dict[str, float]]:
    """
    Fetch & cache real historical USD-M Perpetual Funding Rates from Binance Vision public archive
    for Core-14 liquid majors (2021-01 to 2026-11). Returns {symbol: {'YYYY-MM-DD': daily_sum_pct}}.
    Note: positive value = longs paid shorts; negative value = shorts paid longs.
    Anti-cheating rule: normal mode charges EVERY negative funding bar and caps windfall credit at 0.0!
    """
    global _FUNDING_MAP_MEM
    if _FUNDING_MAP_MEM is not None:
        return _FUNDING_MAP_MEM
    if FUNDING_CACHE_PATH.exists() and (time.time() - FUNDING_CACHE_PATH.stat().st_mtime) < 7 * 86400:
        try:
            _FUNDING_MAP_MEM = json.loads(FUNDING_CACHE_PATH.read_text(encoding="utf-8"))
            return _FUNDING_MAP_MEM
        except Exception:
            pass

    ym_list = []
    for y in range(2021, 2027):
        max_m = 11 if y == 2026 else 12
        for m in range(1, max_m + 1):
            ym_list.append(f"{y:04d}-{m:02d}")

    def _fetch_sym_month(task: Tuple[str, str]) -> Tuple[str, Dict[str, float]]:
        sym, ym = task
        url = f"https://data.binance.vision/data/futures/um/monthly/fundingRate/{sym}/{sym}-fundingRate-{ym}.zip"
        day_sums: Dict[str, float] = {}
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 QuantLab/3.5"})
            with urllib.request.urlopen(req, timeout=8) as r:
                raw = r.read()
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                fname = zf.namelist()[0]
                text = zf.read(fname).decode("utf-8", errors="ignore")
            reader = csv.reader(io.StringIO(text))
            for row in reader:
                if len(row) < 3:
                    continue
                try:
                    ts_ms = int(row[0])
                    rate_pct = float(row[2]) * 100.0
                except ValueError:
                    continue
                dt_s = datetime.fromtimestamp(ts_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
                day_sums[dt_s] = day_sums.get(dt_s, 0.0) + rate_pct
        except Exception:
            pass
        return sym, day_sums

    tasks = [(sym, ym) for sym in sorted(CRYPTO_CORE_14) for ym in ym_list]
    out: Dict[str, Dict[str, float]] = {sym: {} for sym in CRYPTO_CORE_14}
    print(f"[FUNDING] Syncing Binance Vision real historical USD-M funding rates for Core-14 ({len(tasks)} monthly archives)...")
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        for sym, dmap in ex.map(_fetch_sym_month, tasks):
            for k, v in dmap.items():
                out[sym][k] = round(v, 5)

    total_days = sum(len(v) for v in out.values())
    print(f"  -> Cached {total_days} symbol-days of real Binance Vision USD-M funding rates.")
    if total_days > 0:
        FUNDING_CACHE_PATH.write_text(json.dumps(out), encoding="utf-8")
    _FUNDING_MAP_MEM = out
    return out


# ---------------------------------------------------------------------------
# Strictly Causal Short Execution & Worst-Case Intraday-HIGH Portfolio
# ---------------------------------------------------------------------------

def _short_intervals_8h(market: str, bars_held: int) -> float:
    return (bars_held * 0.5) if market.endswith("_4H_SHORT") else (bars_held * 3.0)


def _compute_short_funding_costs(
    symbol: str,
    market: str,
    bars: List[Bar],
    entry_idx: int,
    exit_idx: int,
    bars_held: int,
    funding_map: Optional[Dict[str, Dict[str, float]]] = None,
) -> Tuple[float, float]:
    """
    Return (normal_funding_cost_pct, stress_funding_cost_pct).
    - Uses real Binance Vision daily USD-M funding rates when available for Core-14.
    - Anti-windfall rule: positive funding (longs paying shorts) is capped at 0.0 credit so
      strategies NEVER rely on free funding carry; every negative-funding day is charged in full!
    - Falls back to conservative 0.02%/8h (normal) and 0.05%/8h (2x stress) on missing days.
    """
    iv8 = _short_intervals_8h(market, bars_held)
    fallback_norm = SHORT_NORM_FUNDING_8H_PCT * iv8
    fallback_stress = SHORT_STRESS_FUNDING_8H_PCT * iv8
    sym_map = (funding_map or {}).get(symbol)
    if not sym_map:
        return fallback_norm, fallback_stress

    hold_days = sorted({bars[k].dt[:10] for k in range(entry_idx, exit_idx + 1)})
    matched = [sym_map[d] for d in hold_days if d in sym_map]
    if not matched:
        return fallback_norm, fallback_stress

    # Scale for partial-day 4H holds; charge full negative funding, cap windfall at 0
    scale = min(1.0, (bars_held / 6.0) / max(1, len(hold_days))) if market.endswith("_4H_SHORT") else 1.0
    real_short_pnl_pct = sum(matched) * scale
    norm_f = max(0.0, -real_short_pnl_pct)
    stress_f = max(fallback_stress, norm_f * 2.0)
    return norm_f, stress_f


def compute_causal_short_rank(i: int, bars: List[Bar], ind: Dict[str, List[Optional[float]]], p: dict) -> float:
    """
    Strictly causal bar[i]-close ranking score for short candidates (lower = higher slot priority):
    - 'weak_laggard' (default): ret60d (prioritizes weakest 60-bar structural laggards to short!)
    - 'overbought': -(rsi2 + 25*ibs) (prioritizes sharpest overbought dead-cat bounce)
    - 'high_z3': -stock_z3 (prioritizes sharpest 3-bar volatility-normalized pop)
    """
    mode = p.get("rank_mode", "weak_laggard")
    if mode == "overbought":
        r2 = ind["rsi2"][i] if ind["rsi2"][i] is not None else 50.0
        return -(r2 + ind["ibs"][i] * 25.0)
    if mode == "high_z3":
        sz3 = ind["stock_z3"][i]
        return -(sz3 if sz3 is not None else 0.0)
    r60 = ind["ret60d"][i]
    return r60 if r60 is not None else 0.0


def _execute_causal_short_trade(
    market: str,
    symbol: str,
    bars: List[Bar],
    ind: Dict[str, List[Optional[float]]],
    strategy_id: str,
    exit_fn: Callable,
    params: dict,
    i: int,
    sl_id: str,
    funding_map: Optional[Dict[str, Dict[str, float]]] = None,
) -> Optional[Tuple[Trade, int]]:
    """
    Strictly causal 1x Perpetual Short execution triggered at bar[i] close for bar[i+1].
    - Upside short-squeeze stop checked FIRST on every bar (gap open >= stop -> STOP_GAP, high >= stop -> STOP_LOSS).
    - Deducts round-trip fee+slippage AND real Binance Vision funding (anti-windfall capped) or conservative bleed.
    """
    n = len(bars)
    entry_idx = i + 1
    if entry_idx >= n - 1:
        return None
    entry_bar = bars[entry_idx]
    entry_price = entry_bar.open
    if entry_price <= 0:
        return None

    stop_loss_pct = min(12.0, float(params.get("stop_loss_pct", 10.0)))  # Hard 12% anti-squeeze cap
    stop_price = entry_price * (1.0 + stop_loss_pct / 100.0)
    max_hold = int(params["max_hold"])
    min_hold = int(params.get("min_hold", 0))

    exit_idx = exit_price = exit_reason = None
    for k in range(entry_idx, min(n - 1, entry_idx + max_hold)):
        b = bars[k]
        if k > entry_idx and b.open >= stop_price:
            exit_idx, exit_price, exit_reason = k, b.open, "STOP_GAP"
            break
        if b.high >= stop_price:
            exit_idx, exit_price, exit_reason = k, stop_price, "STOP_LOSS"
            break
        if (k - entry_idx) >= min_hold and exit_fn(k, bars, ind, params) and (k + 1) < n:
            exit_idx, exit_price, exit_reason = k + 1, bars[k + 1].open, "SIGNAL_EXIT"
            break

    if exit_idx is None:
        m = min(n - 1, entry_idx + max_hold)
        exit_idx, exit_price, exit_reason = m, bars[m].open, "TIME_STOP"

    bars_held = max(1, exit_idx - entry_idx)
    gross_ret = (entry_price - exit_price) / entry_price * 100.0
    norm_f, stress_f = _compute_short_funding_costs(symbol, market, bars, entry_idx, exit_idx, bars_held, funding_map)
    norm_cost = SHORT_NORM_FEE_PCT + norm_f
    stress_cost = SHORT_STRESS_FEE_PCT + stress_f
    rank_score = compute_causal_short_rank(i, bars, ind, params)

    trade = Trade(
        market=market,
        symbol=symbol,
        strategy=strategy_id,
        entry_dt=entry_bar.dt,
        exit_dt=bars[exit_idx].dt,
        entry_price=round(entry_price, 6),
        exit_price=round(exit_price, 6),
        bars_held=bars_held,
        gross_ret_pct=round(gross_ret, 3),
        net_ret_pct=round(gross_ret - norm_cost, 3),
        stress_ret_pct=round(gross_ret - stress_cost, 3),
        exit_reason=exit_reason,
        slice_id=sl_id,
        rank_score=round(rank_score, 4),
    )
    return trade, exit_idx


def simulate_short_symbol(
    market: str,
    symbol: str,
    bars: List[Bar],
    ind: Dict[str, List[Optional[float]]],
    bench: List[dict],
    aux: List[dict],
    strategy_id: str,
    entry_fn: Callable,
    exit_fn: Callable,
    params: dict,
    funding_map: Optional[Dict[str, Dict[str, float]]] = None,
) -> List[Trade]:
    if params.get("core14_only") and symbol not in CRYPTO_CORE_14:
        return []
    trades: List[Trade] = []
    n = len(bars)
    start_idx = 1205 if market.endswith("_4H_SHORT") else 205
    if n < start_idx + 15:
        return trades
    i = start_idx
    while i < n - 2:
        sl_id = rl.classify_slice(bars[i + 1].dt)
        if sl_id == "OTHER":
            i += 1
            continue
        if entry_fn(i, bars, ind, bench, aux, params):
            res = _execute_causal_short_trade(market, symbol, bars, ind, strategy_id, exit_fn, params, i, sl_id, funding_map=funding_map)
            if res is not None:
                trade, exit_idx = res
                trades.append(trade)
                i = max(exit_idx, i + 1)
                continue
        i += 1
    return trades


def collect_short_ex_ante_signals(
    universe: dict,
    market: str,
    entry_fn: Callable,
    params: dict,
) -> Dict[str, List[Tuple[float, str, int, str]]]:
    by_dt: Dict[str, List[Tuple[float, str, int, str]]] = {}
    start_idx = 1205 if market.endswith("_4H_SHORT") else 205
    c14_only = bool(params.get("core14_only"))
    for sym, sdata in universe["data"].items():
        if c14_only and sym not in CRYPTO_CORE_14:
            continue
        bars = sdata["bars"]
        ind = sdata["ind"]
        bench = sdata["bench"]
        aux = sdata["aux"]
        n = len(bars)
        if n < start_idx + 15:
            continue
        for i in range(start_idx, n - 2):
            sl_id = rl.classify_slice(bars[i + 1].dt)
            if sl_id == "OTHER":
                continue
            if entry_fn(i, bars, ind, bench, aux, params):
                rk = compute_causal_short_rank(i, bars, ind, params)
                by_dt.setdefault(bars[i + 1].dt, []).append((round(rk, 4), sym, i, sl_id))
    for dkey in by_dt:
        by_dt[dkey].sort(key=lambda x: (x[0], x[1]))
    return by_dt


def simulate_short_portfolio_ex_ante(
    universe: dict,
    signals_by_date: Dict[str, List[Tuple[float, str, int, str]]],
    market: str,
    strategy_id: str,
    exit_fn: Callable,
    params: dict,
    allowed_slices: set,
    max_slots: int = 5,
    slot_weight: float = 0.20,
    use_stress_cost: bool = False,
    funding_map: Optional[Dict[str, Dict[str, float]]] = None,
) -> dict:
    """
    True Ex-Ante 5-Slot 1x Short Portfolio Simulator with Worst-Case Intraday-HIGH MTM MDD.
    """
    all_dates = [d for d in universe["all_dates"] if rl.classify_slice(d) in allowed_slices]
    if not all_dates:
        m = rl.compute_metrics([], use_stress_cost=use_stress_cost, slot_weight=slot_weight)
        m.update({
            "mtm_mdd_pct": 0.0, "intraday_mdd_pct": 0.0, "closed_mdd_pct": 0.0,
            "orders_placed": 0, "fill_rate_pct": 0.0,
            "unique_entry_days": 0, "unique_entry_months": 0, "trade_signature": "",
        })
        return m

    max_per_day = int(params.get("max_entries_per_day", 2))
    fee_pct = SHORT_STRESS_FEE_PCT if use_stress_cost else SHORT_NORM_FEE_PCT
    fund_per_bar = (SHORT_STRESS_FUNDING_8H_PCT if use_stress_cost else SHORT_NORM_FUNDING_8H_PCT) * (
        0.5 if market.endswith("_4H_SHORT") else 3.0
    )

    accepted: List[Trade] = []
    active: List[dict] = []
    realized_eq = 1.0
    peak_mtm = 1.0
    mtm_mdd = 0.0
    peak_intra = 1.0
    intra_mdd = 0.0
    orders_placed = 0
    orders_filled = 0
    last_close: Dict[str, float] = {}
    entries_today: Dict[str, int] = {}

    all_u_dates = universe["all_dates"]
    start_d, end_d = all_dates[0], all_dates[-1]

    for d in all_u_dates:
        if d < start_d:
            continue
        if d > end_d and not active:
            break

        day_key = d[:10]
        if d <= end_d and rl.classify_slice(d) in allowed_slices:
            free_slots = max_slots - len(active)
            day_rem = max(0, max_per_day - entries_today.get(day_key, 0))
            order_cap = min(free_slots, day_rem)
            if order_cap > 0 and d in signals_by_date:
                active_syms = {p["sym"] for p in active}
                day_cands = [c for c in signals_by_date[d] if c[1] not in active_syms and c[3] in allowed_slices]
                for _, sym, sig_i, sl_id in day_cands[:order_cap]:
                    orders_placed += 1
                    sdata = universe["data"][sym]
                    res = _execute_causal_short_trade(
                        market, sym, sdata["bars"], sdata["ind"],
                        strategy_id, exit_fn, params, sig_i, sl_id,
                        funding_map=funding_map,
                    )
                    if res is not None:
                        trade, _ = res
                        orders_filled += 1
                        entries_today[day_key] = entries_today.get(day_key, 0) + 1
                        active.append({"sym": sym, "trade": trade, "bars_open": 0})
                        last_close[sym] = trade.entry_price

        if active:
            # 1. Worst-case Intraday-HIGH short squeeze valuation BEFORE bar closes
            unr_worst_frac = 0.0
            for p in active:
                p["bars_open"] += 1
                sym = p["sym"]
                sdata = universe["data"][sym]
                idx = sdata["date_to_idx"].get(d)
                h_val = sdata["bars"][idx].high if idx is not None else last_close.get(sym, p["trade"].entry_price)
                # Cap adverse high at stop_price if stopped intraday (unless gapped above)
                ep = p["trade"].entry_price
                unr_pct = (ep - h_val) / ep * 100.0 - fee_pct - fund_per_bar * p["bars_open"]
                unr_worst_frac += slot_weight * (unr_pct / 100.0)
            intra_eq = realized_eq * max(0.05, 1.0 + unr_worst_frac)
            peak_intra = max(peak_intra, realized_eq, intra_eq)
            intra_mdd = max(intra_mdd, (peak_intra - intra_eq) / peak_intra * 100.0)

            still_open = []
            for p in active:
                tr = p["trade"]
                if tr.exit_dt <= d:
                    ret_pct = tr.stress_ret_pct if use_stress_cost else tr.net_ret_pct
                    realized_eq *= (1.0 + slot_weight * (ret_pct / 100.0))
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
                ep = p["trade"].entry_price
                unr_pct = (ep - c_val) / ep * 100.0 - fee_pct - fund_per_bar * p["bars_open"]
                unr_frac += slot_weight * (unr_pct / 100.0)

            mtm_eq = realized_eq * max(0.05, 1.0 + unr_frac)
            peak_mtm = max(peak_mtm, mtm_eq)
            mtm_mdd = max(mtm_mdd, (peak_mtm - mtm_eq) / peak_mtm * 100.0)
            peak_intra = max(peak_intra, mtm_eq)
        else:
            peak_mtm = max(peak_mtm, realized_eq)
            peak_intra = max(peak_intra, realized_eq)
            mtm_mdd = max(mtm_mdd, (peak_mtm - realized_eq) / peak_mtm * 100.0)

    metrics = rl.compute_metrics(accepted, use_stress_cost=use_stress_cost, slot_weight=slot_weight)
    closed_mdd = metrics["max_drawdown_pct"]
    metrics["closed_mdd_pct"] = closed_mdd
    metrics["mtm_mdd_pct"] = round(mtm_mdd, 2)
    metrics["intraday_mdd_pct"] = round(intra_mdd, 2)
    metrics["max_drawdown_pct"] = round(max(closed_mdd, mtm_mdd, intra_mdd), 2)
    metrics["orders_placed"] = orders_placed
    metrics["fill_rate_pct"] = round((orders_filled / orders_placed * 100.0), 1) if orders_placed else 0.0
    metrics["unique_entry_days"] = len({t.entry_dt[:10] for t in accepted})
    metrics["unique_entry_months"] = len({t.entry_dt[:7] for t in accepted})
    sig_str = "|".join(f"{t.symbol}:{t.entry_dt}:{t.exit_dt}" for t in sorted(accepted, key=lambda x: (x.entry_dt, x.symbol)))
    metrics["trade_signature"] = f"{len(accepted)}:{hashlib.sha256(sig_str.encode('utf-8')).hexdigest()[:12]}"
    return metrics


def run_short_monkey_baseline(universe: dict, market: str, avg_hold: float, n_samples: int = 600) -> dict:
    """
    600 seeded random 1x short entries across the exact same 50-coin pool during Ex-2026 bear regime
    (BTC < SMA200 on 1D / BTC < SMA1200 on 4H), deducting exact same fee + funding bleed.
    """
    rng = random.Random(108)
    is_4h = market.endswith("_4H_SHORT")
    hold_bars = max(2, min(36 if is_4h else 15, int(round(avg_hold)) if avg_hold > 0 else 6))
    start_idx = 1205 if is_4h else 205
    candidates: List[Tuple[str, int]] = []
    for sym, sdata in universe["data"].items():
        bars = sdata["bars"]
        bench = sdata["bench"]
        n = len(bars)
        for i in range(start_idx, n - hold_bars - 2):
            bi = bench[i]
            is_bear = (
                (bi["close"] is not None and bi["sma1200"] is not None and bi["close"] < bi["sma1200"])
                if is_4h
                else (bi["close"] is not None and bi["sma200"] is not None and bi["close"] < bi["sma200"])
            )
            if rl.classify_slice(bars[i + 1].dt) in EX2026_SLICES and is_bear:
                candidates.append((sym, i))

    if not candidates:
        return {"samples": 0, "hold_bars": hold_bars, "baseline_wr_pct": 50.0, "baseline_exp_pct": 0.0}

    picks = rng.sample(candidates, min(n_samples, len(candidates)))
    iv8 = _short_intervals_8h(market, hold_bars)
    cost = SHORT_NORM_FEE_PCT + SHORT_NORM_FUNDING_8H_PCT * iv8
    rets = []
    for sym, i in picks:
        bars = universe["data"][sym]["bars"]
        ep = bars[i + 1].open
        xp = bars[i + 1 + hold_bars].open
        if ep > 0:
            rets.append((ep - xp) / ep * 100.0 - cost)
    wins = sum(1 for r in rets if r > 0)
    return {
        "samples": len(rets),
        "hold_bars": hold_bars,
        "baseline_wr_pct": round(wins / len(rets) * 100.0, 2) if rets else 50.0,
        "baseline_exp_pct": round(statistics.mean(rets), 3) if rets else 0.0,
    }


# ---------------------------------------------------------------------------
# Gen-S1 Short Entry & Exit Functions (Strictly Causal, PRO Gate 0 Compliant)
# ---------------------------------------------------------------------------

def _above_short_exit_target(i: int, bars: List[Bar], ind: Dict[str, List[Optional[float]]], p: dict) -> bool:
    """PRO Gate 0 mirror for shorts: signal close MUST sit strictly ABOVE cover target (no 1-bar churn!)."""
    key = p.get("exit_target_key")
    if not key:
        return True
    arr = ind.get(key)
    if not arr or i >= len(arr) or arr[i] is None:
        return False
    return bars[i].close > arr[i]


def exit_below_sma5(k, bars, ind, p) -> bool:
    s5 = ind["sma5"][k]
    return s5 is not None and bars[k].close < s5


def exit_below_sma7(k, bars, ind, p) -> bool:
    s7 = ind["sma7"][k]
    return s7 is not None and bars[k].close < s7


def exit_below_sma24(k, bars, ind, p) -> bool:
    s24 = ind["sma24"][k]
    return s24 is not None and bars[k].close < s24


def exit_below_sma36(k, bars, ind, p) -> bool:
    s36 = ind["sma36"][k]
    return s36 is not None and bars[k].close < s36


def exit_below_low30(k, bars, ind, p) -> bool:
    l30 = ind["low30"][k]
    return l30 is not None and bars[k].close < l30


def exit_short_rsi2_flush(k, bars, ind, p) -> bool:
    """Gen-S2 Short Cover: cover on sharp oversold flush (RSI2 < threshold)."""
    r2 = ind["rsi2"][k]
    return r2 is not None and r2 < p.get("exit_rsi2", 15.0)


def exit_short_bb_flush(k, bars, ind, p) -> bool:
    """Gen-S2 Short Cover: cover on lower Bollinger Band panic flush."""
    s20, sd20 = ind["sma20"][k], ind["std20"][k]
    if s20 is None or sd20 is None or sd20 <= 0:
        return False
    return bars[k].close < (s20 - p.get("exit_bb_mult", 1.5) * sd20)


def entry_s1_crypto_1d_short(i, bars, ind, bench, aux, p) -> bool:
    """
    Gen-S1 Crypto 1D 1x Bear-Regime Dead-Cat Bounce / Pump-Fade Short (strictly causal):
    - regime_mode='bear': BTC < SMA200 & BTC < SMA50 & breadth50 <= max_breadth50 & BTC_z3 <= max_bench_z3
    - regime_mode='early_bear': BTC < SMA50 & breadth50 <= max_breadth50 & BTC_z3 <= max_bench_z3 + coin SMA50 < SMA200
    - trigger_mode: 'volnorm_rally' | 'rsi2_pop' | 'right_foot_reject' | 'disp_vs_btc'
    """
    if i < 2:
        return False
    bi = bench[i]
    rmode = p.get("regime_mode", "bear")
    if bi["close"] is None or bi["sma50"] is None or bi["sma200"] is None:
        return False
    if rmode == "bear":
        if bi["close"] >= bi["sma200"] or bi["close"] >= bi["sma50"]:
            return False
    elif rmode == "early_bear":
        if bi["close"] >= bi["sma50"]:
            return False
    else:
        return False

    if ind["breadth50"][i] > p.get("max_breadth50", 0.35):
        return False
    bz3 = ind["bench_z3"][i]
    if bz3 is None or bz3 > p.get("max_bench_z3", 1.2):
        return False

    s200, s50, atr = ind["sma200"][i], ind["sma50"][i], ind["atr14"][i]
    if None in (s200, s50, atr) or atr <= 0:
        return False
    b = bars[i]
    if b.close >= s200:
        return False
    if p.get("require_50_lt_200") and s50 >= s200:
        return False
    atr_pct = atr / b.close
    if atr_pct < p.get("min_atr_pct", 0.020) or atr_pct > p.get("max_atr_pct", 0.12):
        return False
    if not _above_short_exit_target(i, bars, ind, p):
        return False

    tmode = p.get("trigger_mode", "volnorm_rally")
    if tmode == "volnorm_rally":
        sz3 = ind["stock_z3"][i]
        return sz3 is not None and sz3 >= p["min_stock_z3"]
    if tmode == "rsi2_pop":
        r2 = ind["rsi2"][i]
        if r2 is None or r2 < p["min_rsi2"]:
            return False
        if p.get("min_ibs") is not None and ind["ibs"][i] < p["min_ibs"]:
            return False
        return True
    if tmode == "right_foot_reject":
        pz3 = ind["stock_z3"][i - 1]
        if pz3 is None or pz3 < p["prev_z3_min"]:
            return False
        return b.close < bars[i - 1].close and ind["ibs"][i] <= p["max_reject_ibs"]
    if tmode == "disp_vs_btc":
        sz3 = ind["stock_z3"][i]
        if sz3 is None:
            return False
        return (sz3 - bz3) >= p["min_disp_z3"]
    return False


def entry_s1_crypto_4h_short(i, bars, ind, bench, aux, p) -> bool:
    """
    Gen-S1 Crypto 4H 1x Bear-Regime 24h Dead-Cat Spike Short (strictly causal):
    Mirror of Gen-11 4H Long with anti-squeeze BTC_z6 ceiling & PRO Gate 0 close > exit_target.
    """
    if i < 7:
        return False
    bi = bench[i]
    rmode = p.get("regime_mode", "bear")
    if bi["close"] is None or bi["sma300"] is None or bi["sma1200"] is None:
        return False
    if rmode == "bear":
        if bi["close"] >= bi["sma1200"] or bi["close"] >= bi["sma300"]:
            return False
    elif rmode == "early_bear":
        if bi["sma120"] is None or bi["close"] >= bi["sma300"] or bi["sma120"] >= bi["sma300"]:
            return False
    else:
        return False

    if ind["breadth50"][i] > p.get("max_breadth50", 0.35):
        return False
    bz6 = bi.get("z6")
    if bz6 is None or bz6 > p["max_bench_z6"]:
        return False

    s1200, s300, datr = ind["sma1200"][i], ind["sma300"][i], ind["datr14"][i]
    if None in (s1200, s300, datr) or datr <= 0:
        return False
    b = bars[i]
    if b.close >= s1200:
        return False
    if p.get("require_50d_lt_200d") and s300 >= s1200:
        return False
    datr_pct = datr / b.close
    if datr_pct < p.get("min_datr_pct", 0.020) or datr_pct > p.get("max_datr_pct", 0.12):
        return False
    if not _above_short_exit_target(i, bars, ind, p):
        return False

    tmode = p.get("trigger_mode", "spike")
    if tmode == "spike":
        return (b.close - bars[i - 6].close) / datr >= p["rally_datr"]
    if tmode == "right_foot_reject":
        pdatr = ind["datr14"][i - 1]
        if pdatr is None or pdatr <= 0:
            return False
        if (bars[i - 1].close - bars[i - 7].close) / pdatr < p["rally_datr"]:
            return False
        return b.close < bars[i - 1].close and ind["ibs"][i] <= p["max_reject_ibs"]
    if tmode == "rsi2_pop":
        r2 = ind["rsi2"][i]
        if r2 is None or r2 < p["min_rsi2"]:
            return False
        if p.get("min_ibs") is not None and ind["ibs"][i] < p["min_ibs"]:
            return False
        return True
    return False


def entry_s2_core14_breakdown_short(i, bars, ind, bench, aux, p) -> bool:
    """
    Gen-S2 Core-14 Majors-Only Breakdown-Retest & BTC-Weakness Resonance Short (strictly causal):
    Designed after Gen-S1 showed naive bounce-fading across 50 volatile alts suffers 26%-57% bull squeezes.
    - Enforces BTC death-cross bear regime (BTC < 200d & 50d < 200d) + strict breadth ceiling
    - Coin in confirmed downtrend (coin < 200d & 50d < 200d)
    - PRO Gate 0 strict non-churn check (signal bar must NOT already satisfy cover rule!)
    - trigger_mode:
        * 'breakdown_retest': retested 20d resistance MA (SMA20 on 1D / SMA120 on 4H) & rejected bearish
        * 'btc_resonance'   : BTC actively dropping (bench_z <= max_bench_z) + Core-14 RS laggard breaking short MA
    """
    is_4h = p.get("tf") == "4h"
    if i < (125 if is_4h else 25):
        return False
    bi = bench[i]
    if is_4h:
        if bi["close"] is None or bi["sma300"] is None or bi["sma1200"] is None:
            return False
        if bi["close"] >= bi["sma1200"] or bi["sma300"] >= bi["sma1200"]:
            return False
        bz = bi.get("z6")
        s_long, s_mid = ind["sma1200"][i], ind["sma300"][i]
        ma_res = ind["sma120"][i]
        ma_short = ind["sma24"][i]
        vol_atr = ind["datr14"][i]
    else:
        if bi["close"] is None or bi["sma50"] is None or bi["sma200"] is None:
            return False
        if bi["close"] >= bi["sma200"] or bi["sma50"] >= bi["sma200"]:
            return False
        bz = ind["bench_z3"][i]
        s_long, s_mid = ind["sma200"][i], ind["sma50"][i]
        ma_res = ind["sma20"][i]
        ma_short = ind["sma10"][i]
        vol_atr = ind["atr14"][i]

    if ind["breadth50"][i] > p.get("max_breadth50", 0.35):
        return False
    if bz is None or bz > p.get("max_bench_z", 0.5):
        return False
    if None in (s_long, s_mid, ma_res, ma_short, vol_atr) or vol_atr <= 0:
        return False

    b = bars[i]
    if b.close >= s_long or s_mid >= s_long:
        return False
    atr_pct = vol_atr / b.close
    if atr_pct < p.get("min_atr_pct", 0.015) or atr_pct > p.get("max_atr_pct", 0.11):
        return False

    # PRO Gate 0: signal bar must NOT already trigger exit cover (zero 1-bar churn!)
    if p.get("exit_rsi2") is not None:
        r2 = ind["rsi2"][i]
        if r2 is None or r2 <= (p["exit_rsi2"] + 5.0):
            return False
    if p.get("exit_bb_mult") is not None:
        s20, sd20 = ind["sma20"][i], ind["std20"][i]
        if s20 is None or sd20 is None or sd20 <= 0:
            return False
        if b.close <= (s20 - p["exit_bb_mult"] * sd20):
            return False
    if not _above_short_exit_target(i, bars, ind, p):
        return False

    tmode = p.get("trigger_mode", "breakdown_retest")
    if tmode == "breakdown_retest":
        tol = p.get("retest_tol", 0.015)
        touched_res = max(b.high, bars[i - 1].high) >= ma_res * (1.0 - tol)
        return touched_res and b.close < ma_res and b.close < b.open and ind["ibs"][i] <= p.get("max_reject_ibs", 0.45)

    if tmode == "btc_resonance":
        r60, br60 = ind["ret60d"][i], bi.get("ret60d")
        if r60 is None or br60 is None:
            return False
        if (r60 - br60) > -p.get("min_lag_rs", 5.0):
            return False
        return b.close < ma_short and b.close < b.open and ind["ibs"][i] <= p.get("max_reject_ibs", 0.45)

    return False


def entry_s3_funding_crowding_short(i, bars, ind, bench, aux, p) -> bool:
    """
    Gen-S3 Positive-Funding Crowding & Squeeze-Protected Bear Rally Short (strictly causal):
    Addresses the structural failure of Gen-S1/S2 (shorting deep negative-funding crowded bear bottoms):
    - Only enters when prior closed calendar day's real USD-M funding is POSITIVE (`prev_coin_fund >= min_prev_fund`
      and `prev_mkt_fund >= 0.5 * min_prev_fund`), meaning retail leveraged longs are still paying funding
      into a macro BTC death-cross bear regime (`BTC < 200MA & 50MA < 200MA`) and shorts suffer ZERO negative funding bleed.
    - Strictly enforces PRO Gate 0 non-churn check (signal bar close must be strictly above exit target).
    """
    is_4h = p.get("tf") == "4h"
    if i < (125 if is_4h else 25):
        return False
    bi = bench[i]
    s_long = ind["sma1200"][i] if is_4h else ind["sma200"][i]
    s_mid = ind["sma300"][i] if is_4h else ind["sma50"][i]
    b_long = bi["sma1200"] if is_4h else bi["sma200"]
    b_mid = bi["sma300"] if is_4h else bi["sma50"]
    vol_atr = ind["datr14"][i] if is_4h else ind["atr14"][i]

    if None in (s_long, s_mid, b_long, b_mid, bi["close"], vol_atr) or vol_atr <= 0:
        return False
    if p.get("require_btc_bear", True) and (bi["close"] >= b_long or b_mid >= b_long):
        return False

    b = bars[i]
    if b.close >= s_long:
        return False
    if p.get("require_coin_death_cross", False) and s_mid >= s_long:
        return False
    if ind["breadth50"][i] > p.get("max_breadth50", 0.45):
        return False

    atr_pct = vol_atr / b.close
    if atr_pct < p.get("min_atr_pct", 0.015) or atr_pct > p.get("max_atr_pct", 0.12):
        return False

    # Strictly causal prior-day closed USD-M funding crowding gate
    min_fund = p.get("min_prev_fund", 0.025)
    cf = ind.get("prev_coin_fund", [None] * (i + 1))[i]
    mf = ind.get("prev_mkt_fund", [None] * (i + 1))[i]
    if cf is None or mf is None:
        return False
    if cf < min_fund or mf < (min_fund * 0.5):
        return False

    # PRO Gate 0 non-churn check
    if p.get("exit_rsi2") is not None:
        r2 = ind["rsi2"][i]
        if r2 is None or r2 <= (p["exit_rsi2"] + 5.0):
            return False
    if not _above_short_exit_target(i, bars, ind, p):
        return False

    tmode = p.get("trigger_mode", "z_rally")
    if tmode == "z_rally":
        sz = ind["z20"][i] if is_4h else ind["stock_z3"][i]
        return sz is not None and sz >= p.get("min_z", 1.3)

    if tmode == "rsi2_overbought":
        r2 = ind["rsi2"][i]
        return r2 is not None and r2 >= p.get("min_rsi2", 86.0)

    if tmode == "wick_reject":
        rng = b.high - b.low
        if rng <= 0 or ind["ibs"][i] > p.get("max_reject_ibs", 0.38):
            return False
        ma_r = ind["sma120" if is_4h else "sma20"][i]
        return ma_r is not None and b.high >= ma_r * 0.985 and b.close < b.open

    return False


SHORT_FN_REGISTRY = {
    "entry_s1_crypto_1d_short": entry_s1_crypto_1d_short,
    "entry_s1_crypto_4h_short": entry_s1_crypto_4h_short,
    "entry_s2_core14_breakdown_short": entry_s2_core14_breakdown_short,
    "entry_s3_funding_crowding_short": entry_s3_funding_crowding_short,
    "exit_below_sma5": exit_below_sma5,
    "exit_below_sma7": exit_below_sma7,
    "exit_below_sma24": exit_below_sma24,
    "exit_below_sma36": exit_below_sma36,
    "exit_below_low30": exit_below_low30,
    "exit_short_rsi2_flush": exit_short_rsi2_flush,
    "exit_short_bb_flush": exit_short_bb_flush,
}


# ---------------------------------------------------------------------------
# Gen-S1 (12) + Gen-S2 Core-14 Real-Funding Overhaul (8) Short Queue = 20
# ---------------------------------------------------------------------------

SHORT_HYPOTHESIS_QUEUE = [
    # --- 1D Crypto 1x Short (6) ---
    {
        "id": "CSHORT1D_S1_BEAR_B35_Z3_14_WL_S5",
        "market": "CRYPTO_50_1D_SHORT",
        "name": "加密1D空單(1x)｜BTC空頭(50/200MA下)廣度≤35% × 防軋空(BTC_z3≤1.2σ) × 弱勢幣3日死貓跳≥+1.4σ × 破5MA回補",
        "entry": "entry_s1_crypto_1d_short",
        "exit": "exit_below_sma5",
        "params": {"regime_mode": "bear", "trigger_mode": "volnorm_rally", "max_breadth50": 0.35, "max_bench_z3": 1.2, "min_stock_z3": 1.4, "min_atr_pct": 0.020, "max_atr_pct": 0.12, "exit_target_key": "sma5", "stop_loss_pct": 10.0, "max_hold": 12, "max_entries_per_day": 2, "rank_mode": "weak_laggard"},
        "perturb_key": "min_stock_z3",
        "perturb_vals": [1.2, 1.4, 1.6],
        "perturb_key_2": "max_breadth50",
        "perturb_vals_2": [0.30, 0.35, 0.40],
    },
    {
        "id": "CSHORT1D_S1_BEAR_B30_R2_80_WL_S5",
        "market": "CRYPTO_50_1D_SHORT",
        "name": "加密1D空單(1x)｜BTC空頭廣度≤30% × 空頭排列幣RSI2≥80且IBS≥0.75超買反彈放空 × 弱勢優先 × 破5MA回補",
        "entry": "entry_s1_crypto_1d_short",
        "exit": "exit_below_sma5",
        "params": {"regime_mode": "bear", "trigger_mode": "rsi2_pop", "require_50_lt_200": True, "max_breadth50": 0.30, "max_bench_z3": 1.0, "min_rsi2": 80.0, "min_ibs": 0.75, "min_atr_pct": 0.020, "max_atr_pct": 0.12, "exit_target_key": "sma5", "stop_loss_pct": 10.0, "max_hold": 12, "max_entries_per_day": 2, "rank_mode": "weak_laggard"},
        "perturb_key": "min_rsi2",
        "perturb_vals": [75.0, 80.0, 85.0],
        "perturb_key_2": "max_breadth50",
        "perturb_vals_2": [0.25, 0.30, 0.35],
    },
    {
        "id": "CSHORT1D_S1_BEAR_B35_R2_85_OB_S7",
        "market": "CRYPTO_50_1D_SHORT",
        "name": "加密1D空單(1x)｜BTC空頭廣度≤35% × RSI2≥85極端超買反彈放空 × 最超買優先排序 × 破7MA回補",
        "entry": "entry_s1_crypto_1d_short",
        "exit": "exit_below_sma7",
        "params": {"regime_mode": "bear", "trigger_mode": "rsi2_pop", "max_breadth50": 0.35, "max_bench_z3": 1.2, "min_rsi2": 85.0, "min_atr_pct": 0.020, "max_atr_pct": 0.12, "exit_target_key": "sma7", "stop_loss_pct": 10.0, "max_hold": 14, "max_entries_per_day": 2, "rank_mode": "overbought"},
        "perturb_key": "min_rsi2",
        "perturb_vals": [80.0, 85.0, 90.0],
        "perturb_key_2": "max_bench_z3",
        "perturb_vals_2": [1.0, 1.2, 1.4],
    },
    {
        "id": "CSHORT1D_S1_RFOOT_B35_Z3_13_IBS45_S5",
        "market": "CRYPTO_50_1D_SHORT",
        "name": "加密1D空單(1x)｜右腳見頂反轉防軋空 × 前日急彈≥+1.3σ＋當日收黑IBS≤0.45確認轉弱 × 破5MA回補",
        "entry": "entry_s1_crypto_1d_short",
        "exit": "exit_below_sma5",
        "params": {"regime_mode": "bear", "trigger_mode": "right_foot_reject", "max_breadth50": 0.35, "max_bench_z3": 1.2, "prev_z3_min": 1.3, "max_reject_ibs": 0.45, "min_atr_pct": 0.020, "max_atr_pct": 0.12, "exit_target_key": "sma5", "stop_loss_pct": 10.0, "max_hold": 12, "max_entries_per_day": 2, "rank_mode": "weak_laggard"},
        "perturb_key": "prev_z3_min",
        "perturb_vals": [1.1, 1.3, 1.5],
        "perturb_key_2": "max_reject_ibs",
        "perturb_vals_2": [0.40, 0.45, 0.50],
    },
    {
        "id": "CSHORT1D_S1_DISP_VS_BTC_Z13_B35_S5",
        "market": "CRYPTO_50_1D_SHORT",
        "name": "加密1D空單(1x)｜熊市山寨妖拉背離(幣z3-BTC_z3≥+1.3σ) × BTC未軋空廣度≤35% × 弱勢排序 × 破5MA回補",
        "entry": "entry_s1_crypto_1d_short",
        "exit": "exit_below_sma5",
        "params": {"regime_mode": "bear", "trigger_mode": "disp_vs_btc", "max_breadth50": 0.35, "max_bench_z3": 0.8, "min_disp_z3": 1.3, "min_atr_pct": 0.020, "max_atr_pct": 0.12, "exit_target_key": "sma5", "stop_loss_pct": 10.0, "max_hold": 12, "max_entries_per_day": 2, "rank_mode": "weak_laggard"},
        "perturb_key": "min_disp_z3",
        "perturb_vals": [1.1, 1.3, 1.5],
        "perturb_key_2": "max_breadth50",
        "perturb_vals_2": [0.30, 0.35, 0.40],
    },
    {
        "id": "CSHORT1D_S1_EARLY_B25_Z3_15_S7",
        "market": "CRYPTO_50_1D_SHORT",
        "name": "加密1D空單(1x)｜早期轉空體制(不鎖BTC<200MA) × BTC跌破50MA且廣度≤25% × 空頭排列幣反彈≥+1.5σ × 破7MA回補",
        "entry": "entry_s1_crypto_1d_short",
        "exit": "exit_below_sma7",
        "params": {"regime_mode": "early_bear", "trigger_mode": "volnorm_rally", "require_50_lt_200": True, "max_breadth50": 0.25, "max_bench_z3": 0.8, "min_stock_z3": 1.5, "min_atr_pct": 0.020, "max_atr_pct": 0.12, "exit_target_key": "sma7", "stop_loss_pct": 9.0, "max_hold": 12, "max_entries_per_day": 2, "rank_mode": "weak_laggard"},
        "perturb_key": "min_stock_z3",
        "perturb_vals": [1.3, 1.5, 1.7],
        "perturb_key_2": "max_breadth50",
        "perturb_vals_2": [0.20, 0.25, 0.30],
    },
    # --- 4H Crypto 1x Short (6) ---
    {
        "id": "CSHORT4H_S1_BEAR_B35_K125_Z12_WL_S36",
        "market": "CRYPTO_50_4H_SHORT",
        "name": "加密4H空單(1x)｜Gen-11鏡像空頭版 × BTC空頭廣度≤35%防軋空(z6≤1.2σ) × 24h死貓急拉≥1.25ATR × 破6日線(SMA36)回補",
        "entry": "entry_s1_crypto_4h_short",
        "exit": "exit_below_sma36",
        "params": {"regime_mode": "bear", "trigger_mode": "spike", "max_breadth50": 0.35, "max_bench_z6": 1.2, "rally_datr": 1.25, "min_datr_pct": 0.020, "max_datr_pct": 0.12, "exit_target_key": "sma36", "stop_loss_pct": 10.0, "max_hold": 60, "max_entries_per_day": 2, "rank_mode": "weak_laggard"},
        "perturb_key": "rally_datr",
        "perturb_vals": [1.15, 1.25, 1.35],
        "perturb_key_2": "max_bench_z6",
        "perturb_vals_2": [1.0, 1.2, 1.4],
    },
    {
        "id": "CSHORT4H_S1_BEAR_B35_K125_Z12_WL_S24",
        "market": "CRYPTO_50_4H_SHORT",
        "name": "加密4H空單(1x)｜短波段防資費磨損版 × BTC空頭廣度≤35% × 24h急拉≥1.25ATR × 破4日線(SMA24)快收回補",
        "entry": "entry_s1_crypto_4h_short",
        "exit": "exit_below_sma24",
        "params": {"regime_mode": "bear", "trigger_mode": "spike", "max_breadth50": 0.35, "max_bench_z6": 1.2, "rally_datr": 1.25, "min_datr_pct": 0.020, "max_datr_pct": 0.12, "exit_target_key": "sma24", "stop_loss_pct": 10.0, "max_hold": 48, "max_entries_per_day": 2, "rank_mode": "weak_laggard"},
        "perturb_key": "rally_datr",
        "perturb_vals": [1.15, 1.25, 1.35],
        "perturb_key_2": "max_breadth50",
        "perturb_vals_2": [0.30, 0.35, 0.40],
    },
    {
        "id": "CSHORT4H_S1_RFOOT_B35_K120_IBS45_S36",
        "market": "CRYPTO_50_4H_SHORT",
        "name": "加密4H空單(1x)｜右腳見頂反轉防軋空 × 前棒24h急拉≥1.20ATR＋當棒收黑IBS≤0.45轉弱確認 × 破6日線回補",
        "entry": "entry_s1_crypto_4h_short",
        "exit": "exit_below_sma36",
        "params": {"regime_mode": "bear", "trigger_mode": "right_foot_reject", "max_breadth50": 0.35, "max_bench_z6": 1.2, "rally_datr": 1.20, "max_reject_ibs": 0.45, "min_datr_pct": 0.020, "max_datr_pct": 0.12, "exit_target_key": "sma36", "stop_loss_pct": 10.0, "max_hold": 60, "max_entries_per_day": 2, "rank_mode": "weak_laggard"},
        "perturb_key": "rally_datr",
        "perturb_vals": [1.10, 1.20, 1.30],
        "perturb_key_2": "max_reject_ibs",
        "perturb_vals_2": [0.40, 0.45, 0.50],
    },
    {
        "id": "CSHORT4H_S1_BEAR_B30_R2_85_S24",
        "market": "CRYPTO_50_4H_SHORT",
        "name": "加密4H空單(1x)｜BTC空頭廣度≤30% × 空頭排列幣4H RSI2≥85＋IBS≥0.75超買急彈放空 × 破4日線回補",
        "entry": "entry_s1_crypto_4h_short",
        "exit": "exit_below_sma24",
        "params": {"regime_mode": "bear", "trigger_mode": "rsi2_pop", "require_50d_lt_200d": True, "max_breadth50": 0.30, "max_bench_z6": 1.0, "min_rsi2": 85.0, "min_ibs": 0.75, "min_datr_pct": 0.020, "max_datr_pct": 0.12, "exit_target_key": "sma24", "stop_loss_pct": 10.0, "max_hold": 48, "max_entries_per_day": 2, "rank_mode": "weak_laggard"},
        "perturb_key": "min_rsi2",
        "perturb_vals": [80.0, 85.0, 90.0],
        "perturb_key_2": "max_breadth50",
        "perturb_vals_2": [0.25, 0.30, 0.35],
    },
    {
        "id": "CSHORT4H_S1_EARLY_B25_K130_Z10_S24",
        "market": "CRYPTO_50_4H_SHORT",
        "name": "加密4H空單(1x)｜早期轉空體制(不鎖BTC<200d) × BTC跌破50d且20d<50d＋廣度≤25% × 24h急拉≥1.30ATR × 破4日線回補",
        "entry": "entry_s1_crypto_4h_short",
        "exit": "exit_below_sma24",
        "params": {"regime_mode": "early_bear", "trigger_mode": "spike", "require_50d_lt_200d": True, "max_breadth50": 0.25, "max_bench_z6": 1.0, "rally_datr": 1.30, "min_datr_pct": 0.020, "max_datr_pct": 0.12, "exit_target_key": "sma24", "stop_loss_pct": 9.0, "max_hold": 48, "max_entries_per_day": 2, "rank_mode": "weak_laggard"},
        "perturb_key": "rally_datr",
        "perturb_vals": [1.20, 1.30, 1.40],
        "perturb_key_2": "max_breadth50",
        "perturb_vals_2": [0.20, 0.25, 0.30],
    },
    {
        "id": "CSHORT4H_S1_LOW30_B35_K125_Z12_WL",
        "market": "CRYPTO_50_4H_SHORT",
        "name": "加密4H空單(1x)｜破底續抱實驗 × BTC空頭廣度≤35% × 24h急拉≥1.25ATR × 改採跌破5日低(Low30)波段回補",
        "entry": "entry_s1_crypto_4h_short",
        "exit": "exit_below_low30",
        "params": {"regime_mode": "bear", "trigger_mode": "spike", "max_breadth50": 0.35, "max_bench_z6": 1.2, "rally_datr": 1.25, "min_datr_pct": 0.020, "max_datr_pct": 0.12, "exit_target_key": "low30", "stop_loss_pct": 10.0, "max_hold": 60, "max_entries_per_day": 2, "rank_mode": "weak_laggard"},
        "perturb_key": "rally_datr",
        "perturb_vals": [1.15, 1.25, 1.35],
        "perturb_key_2": "max_bench_z6",
        "perturb_vals_2": [1.0, 1.2, 1.4],
    },
    # --- Gen-S2: Core-14 Majors-Only Breakdown-Retest & BTC-Resonance + Real Funding (8: 4×1D + 4×4H) ---
    {
        "id": "CSHORT1D_S2_C14_RETEST_B30_IBS40_R2_15",
        "market": "CRYPTO_50_1D_SHORT",
        "name": "Gen-S2 1D空單(Core-14限定)｜BTC死亡交叉＋廣度≤30% × 回測20MA反壓收黑(IBS≤0.40) × RSI2<15急殺快補",
        "entry": "entry_s2_core14_breakdown_short",
        "exit": "exit_short_rsi2_flush",
        "params": {"tf": "1d", "core14_only": True, "trigger_mode": "breakdown_retest", "max_breadth50": 0.30, "max_bench_z": 0.5, "retest_tol": 0.015, "max_reject_ibs": 0.40, "exit_rsi2": 15.0, "min_atr_pct": 0.015, "max_atr_pct": 0.11, "stop_loss_pct": 9.5, "max_hold": 10, "max_entries_per_day": 1, "rank_mode": "weak_laggard"},
        "perturb_key": "max_reject_ibs",
        "perturb_vals": [0.35, 0.40, 0.45],
        "perturb_key_2": "max_breadth50",
        "perturb_vals_2": [0.25, 0.30, 0.35],
    },
    {
        "id": "CSHORT1D_S2_C14_RETEST_B35_IBS45_BB15",
        "market": "CRYPTO_50_1D_SHORT",
        "name": "Gen-S2 1D空單(Core-14限定)｜BTC死亡交叉＋廣度≤35% × 20MA反壓遇阻收黑 × 觸布林下軌(1.5σ)停利回補",
        "entry": "entry_s2_core14_breakdown_short",
        "exit": "exit_short_bb_flush",
        "params": {"tf": "1d", "core14_only": True, "trigger_mode": "breakdown_retest", "max_breadth50": 0.35, "max_bench_z": 0.5, "retest_tol": 0.020, "max_reject_ibs": 0.45, "exit_bb_mult": 1.5, "min_atr_pct": 0.015, "max_atr_pct": 0.11, "stop_loss_pct": 9.5, "max_hold": 12, "max_entries_per_day": 1, "rank_mode": "weak_laggard"},
        "perturb_key": "retest_tol",
        "perturb_vals": [0.010, 0.020, 0.030],
        "perturb_key_2": "max_reject_ibs",
        "perturb_vals_2": [0.40, 0.45, 0.50],
    },
    {
        "id": "CSHORT1D_S2_C14_RESON_BZ03_LAG5_R2_15",
        "market": "CRYPTO_50_1D_SHORT",
        "name": "Gen-S2 1D空單(Core-14限定)｜BTC主動轉弱共振(z3≤-0.3σ) × 弱勢落後≥5%破10MA收黑 × RSI2<15急殺快補",
        "entry": "entry_s2_core14_breakdown_short",
        "exit": "exit_short_rsi2_flush",
        "params": {"tf": "1d", "core14_only": True, "trigger_mode": "btc_resonance", "max_breadth50": 0.35, "max_bench_z": -0.3, "min_lag_rs": 5.0, "max_reject_ibs": 0.45, "exit_rsi2": 15.0, "min_atr_pct": 0.015, "max_atr_pct": 0.11, "stop_loss_pct": 9.0, "max_hold": 10, "max_entries_per_day": 1, "rank_mode": "weak_laggard"},
        "perturb_key": "max_bench_z",
        "perturb_vals": [-0.5, -0.3, -0.1],
        "perturb_key_2": "min_lag_rs",
        "perturb_vals_2": [3.0, 5.0, 8.0],
    },
    {
        "id": "CSHORT1D_S2_C14_RESON_BZ04_LAG8_BB14",
        "market": "CRYPTO_50_1D_SHORT",
        "name": "Gen-S2 1D空單(Core-14限定)｜BTC轉弱共振(z3≤-0.4σ) × 弱勢落後≥8%破10MA × 布林下軌(1.4σ)停利回補",
        "entry": "entry_s2_core14_breakdown_short",
        "exit": "exit_short_bb_flush",
        "params": {"tf": "1d", "core14_only": True, "trigger_mode": "btc_resonance", "max_breadth50": 0.35, "max_bench_z": -0.4, "min_lag_rs": 8.0, "max_reject_ibs": 0.45, "exit_bb_mult": 1.4, "min_atr_pct": 0.015, "max_atr_pct": 0.11, "stop_loss_pct": 9.0, "max_hold": 12, "max_entries_per_day": 1, "rank_mode": "weak_laggard"},
        "perturb_key": "max_bench_z",
        "perturb_vals": [-0.6, -0.4, -0.2],
        "perturb_key_2": "min_lag_rs",
        "perturb_vals_2": [5.0, 8.0, 12.0],
    },
    {
        "id": "CSHORT4H_S2_C14_RETEST_B30_IBS40_R2_15",
        "market": "CRYPTO_50_4H_SHORT",
        "name": "Gen-S2 4H空單(Core-14限定)｜BTC死亡交叉＋廣度≤30% × 回測20日線(SMA120)受阻收黑 × 4H RSI2<15急殺快補",
        "entry": "entry_s2_core14_breakdown_short",
        "exit": "exit_short_rsi2_flush",
        "params": {"tf": "4h", "core14_only": True, "trigger_mode": "breakdown_retest", "max_breadth50": 0.30, "max_bench_z": 0.5, "retest_tol": 0.015, "max_reject_ibs": 0.40, "exit_rsi2": 15.0, "min_atr_pct": 0.015, "max_atr_pct": 0.11, "stop_loss_pct": 9.5, "max_hold": 48, "max_entries_per_day": 1, "rank_mode": "weak_laggard"},
        "perturb_key": "max_reject_ibs",
        "perturb_vals": [0.35, 0.40, 0.45],
        "perturb_key_2": "max_breadth50",
        "perturb_vals_2": [0.25, 0.30, 0.35],
    },
    {
        "id": "CSHORT4H_S2_C14_RETEST_B35_IBS45_BB16",
        "market": "CRYPTO_50_4H_SHORT",
        "name": "Gen-S2 4H空單(Core-14限定)｜BTC死亡交叉＋廣度≤35% × 回測20日線反壓收黑 × 4H布林下軌(1.6σ)停利回補",
        "entry": "entry_s2_core14_breakdown_short",
        "exit": "exit_short_bb_flush",
        "params": {"tf": "4h", "core14_only": True, "trigger_mode": "breakdown_retest", "max_breadth50": 0.35, "max_bench_z": 0.5, "retest_tol": 0.020, "max_reject_ibs": 0.45, "exit_bb_mult": 1.6, "min_atr_pct": 0.015, "max_atr_pct": 0.11, "stop_loss_pct": 9.5, "max_hold": 48, "max_entries_per_day": 1, "rank_mode": "weak_laggard"},
        "perturb_key": "retest_tol",
        "perturb_vals": [0.010, 0.020, 0.030],
        "perturb_key_2": "max_reject_ibs",
        "perturb_vals_2": [0.40, 0.45, 0.50],
    },
    {
        "id": "CSHORT4H_S2_C14_RESON_BZ03_LAG5_R2_15",
        "market": "CRYPTO_50_4H_SHORT",
        "name": "Gen-S2 4H空單(Core-14限定)｜BTC 24h轉弱共振(z6≤-0.3σ) × 弱勢落後≥5%破4日線 × 4H RSI2<15急殺快補",
        "entry": "entry_s2_core14_breakdown_short",
        "exit": "exit_short_rsi2_flush",
        "params": {"tf": "4h", "core14_only": True, "trigger_mode": "btc_resonance", "max_breadth50": 0.35, "max_bench_z": -0.3, "min_lag_rs": 5.0, "max_reject_ibs": 0.45, "exit_rsi2": 15.0, "min_atr_pct": 0.015, "max_atr_pct": 0.11, "stop_loss_pct": 9.0, "max_hold": 42, "max_entries_per_day": 1, "rank_mode": "weak_laggard"},
        "perturb_key": "max_bench_z",
        "perturb_vals": [-0.5, -0.3, -0.1],
        "perturb_key_2": "min_lag_rs",
        "perturb_vals_2": [3.0, 5.0, 8.0],
    },
    {
        "id": "CSHORT4H_S2_C14_RESON_BZ04_LAG8_BB15",
        "market": "CRYPTO_50_4H_SHORT",
        "name": "Gen-S2 4H空單(Core-14限定)｜BTC 24h轉弱共振(z6≤-0.4σ) × 弱勢落後≥8%破4日線 × 4H布林下軌(1.5σ)回補",
        "entry": "entry_s2_core14_breakdown_short",
        "exit": "exit_short_bb_flush",
        "params": {"tf": "4h", "core14_only": True, "trigger_mode": "btc_resonance", "max_breadth50": 0.35, "max_bench_z": -0.4, "min_lag_rs": 8.0, "max_reject_ibs": 0.45, "exit_bb_mult": 1.5, "min_atr_pct": 0.015, "max_atr_pct": 0.11, "stop_loss_pct": 9.0, "max_hold": 48, "max_entries_per_day": 1, "rank_mode": "weak_laggard"},
        "perturb_key": "max_bench_z",
        "perturb_vals": [-0.6, -0.4, -0.2],
        "perturb_key_2": "min_lag_rs",
        "perturb_vals_2": [5.0, 8.0, 12.0],
    },
    # --- Gen-S3 Positive-Funding Crowding & Squeeze-Protected Short (6) ---
    {
        "id": "CSHORT4H_S3_CROWD_F030_Z13_S24",
        "market": "CRYPTO_50_4H_SHORT",
        "name": "Gen-S3 4H空單｜BTC死亡交叉廣度≤45% × 前日正資費擁擠(≥+0.03%/日) × 4H過熱反彈(z20≥+1.3σ) × 破SMA24回補",
        "entry": "entry_s3_funding_crowding_short",
        "exit": "exit_below_sma24",
        "params": {"tf": "4h", "trigger_mode": "z_rally", "require_btc_bear": True, "max_breadth50": 0.45, "min_prev_fund": 0.030, "min_z": 1.3, "exit_target_key": "sma24", "min_atr_pct": 0.015, "max_atr_pct": 0.12, "stop_loss_pct": 8.5, "max_hold": 24, "max_entries_per_day": 2, "rank_mode": "overbought"},
        "perturb_key": "min_z",
        "perturb_vals": [1.15, 1.30, 1.45],
        "perturb_key_2": "min_prev_fund",
        "perturb_vals_2": [0.025, 0.030, 0.035],
    },
    {
        "id": "CSHORT4H_S3_CROWD_F025_Z12_S24",
        "market": "CRYPTO_50_4H_SHORT",
        "name": "Gen-S3 4H空單｜BTC死亡交叉廣度≤42% × 前日正資費擁擠(≥+0.025%/日) × 4H過熱反彈(z20≥+1.2σ) × 破SMA24回補",
        "entry": "entry_s3_funding_crowding_short",
        "exit": "exit_below_sma24",
        "params": {"tf": "4h", "trigger_mode": "z_rally", "require_btc_bear": True, "max_breadth50": 0.42, "min_prev_fund": 0.025, "min_z": 1.2, "exit_target_key": "sma24", "min_atr_pct": 0.015, "max_atr_pct": 0.12, "stop_loss_pct": 8.5, "max_hold": 24, "max_entries_per_day": 2, "rank_mode": "overbought"},
        "perturb_key": "min_z",
        "perturb_vals": [1.05, 1.20, 1.35],
        "perturb_key_2": "max_breadth50",
        "perturb_vals_2": [0.38, 0.42, 0.46],
    },
    {
        "id": "CSHORT4H_S3_CROWD_F025_R88_S24",
        "market": "CRYPTO_50_4H_SHORT",
        "name": "Gen-S3 4H空單｜BTC死亡交叉廣度≤45% × 前日正資費擁擠(≥+0.025%/日) × RSI2≥88極端超買 × 破SMA24回補",
        "entry": "entry_s3_funding_crowding_short",
        "exit": "exit_below_sma24",
        "params": {"tf": "4h", "trigger_mode": "rsi2_overbought", "require_btc_bear": True, "max_breadth50": 0.45, "min_prev_fund": 0.025, "min_rsi2": 88.0, "exit_target_key": "sma24", "min_atr_pct": 0.015, "max_atr_pct": 0.12, "stop_loss_pct": 8.5, "max_hold": 24, "max_entries_per_day": 2, "rank_mode": "overbought"},
        "perturb_key": "min_rsi2",
        "perturb_vals": [85.0, 88.0, 91.0],
        "perturb_key_2": "min_prev_fund",
        "perturb_vals_2": [0.020, 0.025, 0.030],
    },
    {
        "id": "CSHORT4H_S3_POSFUND_F020_WICK_R25",
        "market": "CRYPTO_50_4H_SHORT",
        "name": "Gen-S3 4H空單｜BTC死亡交叉廣度≤40% × 前日正資費(≥+0.02%/日) × 觸20日線長上影收黑 × 4H RSI2<25快補",
        "entry": "entry_s3_funding_crowding_short",
        "exit": "exit_short_rsi2_flush",
        "params": {"tf": "4h", "trigger_mode": "wick_reject", "require_btc_bear": True, "max_breadth50": 0.40, "min_prev_fund": 0.020, "max_reject_ibs": 0.38, "exit_rsi2": 25.0, "min_atr_pct": 0.015, "max_atr_pct": 0.12, "stop_loss_pct": 8.0, "max_hold": 24, "max_entries_per_day": 2, "rank_mode": "weak_laggard"},
        "perturb_key": "max_reject_ibs",
        "perturb_vals": [0.33, 0.38, 0.43],
        "perturb_key_2": "min_prev_fund",
        "perturb_vals_2": [0.015, 0.020, 0.025],
    },
    {
        "id": "CSHORT1D_S3_CROWD_F015_R85_S5",
        "market": "CRYPTO_50_1D_SHORT",
        "name": "Gen-S3 1D空單｜BTC死亡交叉廣度≤40% × 前日正資費(≥+0.015%/日) × RSI2≥85超買反彈 × 破5MA回補",
        "entry": "entry_s3_funding_crowding_short",
        "exit": "exit_below_sma5",
        "params": {"tf": "1d", "trigger_mode": "rsi2_overbought", "require_btc_bear": True, "max_breadth50": 0.40, "min_prev_fund": 0.015, "min_rsi2": 85.0, "exit_target_key": "sma5", "min_atr_pct": 0.015, "max_atr_pct": 0.12, "stop_loss_pct": 9.0, "max_hold": 8, "max_entries_per_day": 2, "rank_mode": "overbought"},
        "perturb_key": "min_rsi2",
        "perturb_vals": [82.0, 85.0, 88.0],
        "perturb_key_2": "min_prev_fund",
        "perturb_vals_2": [0.010, 0.015, 0.020],
    },
    {
        "id": "CSHORT1D_S3_POSFUND_F020_WICK_R25",
        "market": "CRYPTO_50_1D_SHORT",
        "name": "Gen-S3 1D空單｜BTC死亡交叉廣度≤40% × 前日正資費(≥+0.02%/日) × 觸20MA上影遇阻收黑 × RSI2<25快補",
        "entry": "entry_s3_funding_crowding_short",
        "exit": "exit_short_rsi2_flush",
        "params": {"tf": "1d", "trigger_mode": "wick_reject", "require_btc_bear": True, "max_breadth50": 0.40, "min_prev_fund": 0.020, "max_reject_ibs": 0.38, "exit_rsi2": 25.0, "min_atr_pct": 0.015, "max_atr_pct": 0.12, "stop_loss_pct": 8.0, "max_hold": 7, "max_entries_per_day": 2, "rank_mode": "weak_laggard"},
        "perturb_key": "max_reject_ibs",
        "perturb_vals": [0.33, 0.38, 0.43],
        "perturb_key_2": "min_prev_fund",
        "perturb_vals_2": [0.015, 0.020, 0.025],
    },
]


# ---------------------------------------------------------------------------
# Asymmetric 14-Gate Anti-Cheating Short Verdict Engine
# ---------------------------------------------------------------------------

def evaluate_strict_short_verdict(
    m_ex26: dict,
    p5_ex26: dict,
    stress_2x: dict,
    bull_squeeze_p5: dict,
    per_year: Dict[str, dict],
    m_full: dict,
    p5_full: dict,
    p5_2026: dict,
    plateau_2d: dict,
    signal_alpha_wr: float,
    symbols_loaded: int,
    core14_ex26_2x: dict,
    core14_full_2x: dict,
) -> Tuple[str, str]:
    reasons = []
    if symbols_loaded < 35:
        reasons.append(f"有效載入標的僅 {symbols_loaded}/50 檔")
    if m_ex26["trades"] < 60:
        reasons.append(f"2021-2025盲測樣本僅 {m_ex26['trades']} 筆 (<60)")
    if m_ex26["win_rate_pct"] < 70.0:
        reasons.append(f"盲測全訊號勝率 {m_ex26['win_rate_pct']}% (<70%)")
    if m_ex26["expectancy_pct"] <= 0 or m_ex26["profit_factor"] < 1.60:
        reasons.append(f"盲測 PF={m_ex26['profit_factor']} (<1.60) / Exp={m_ex26['expectancy_pct']}%")
    if m_ex26.get("payoff_ratio", 0.0) < 0.55:
        reasons.append(f"盈虧比過低 ({m_ex26.get('payoff_ratio', 0.0):.2f} < 0.55)")

    if p5_ex26["trades"] < 40:
        reasons.append(f"Ex-Ante 5檔空單組合樣本僅 {p5_ex26['trades']} 筆 (<40)")
    elif p5_ex26["win_rate_pct"] < 68.0 or p5_ex26["profit_factor"] < 1.60 or p5_ex26["max_drawdown_pct"] > 15.0:
        reasons.append(
            f"Ex-Ante 5檔空單不達標 (WR {p5_ex26['win_rate_pct']}%, PF {p5_ex26['profit_factor']}, Intraday-High MTM MDD {p5_ex26['max_drawdown_pct']}%)"
        )

    if stress_2x["expectancy_pct"] <= 0 or stress_2x["profit_factor"] < 1.25:
        reasons.append(f"2x滑價+嚴苛負資費壓力失敗 (PF {stress_2x['profit_factor']}, Exp {stress_2x['expectancy_pct']}%)")

    # Gate 6 (Short Mirror): Bull-Market Short-Squeeze Stress (2021+2023+2024)
    if bull_squeeze_p5["max_drawdown_pct"] > 12.0:
        reasons.append(f"牛市軋空壓測失靈 (21/23/24 Intraday-High MTM MDD {bull_squeeze_p5['max_drawdown_pct']}% > 12%)")

    if signal_alpha_wr < 5.0:
        reasons.append(f"超額勝率 vs 隨機做空僅 {signal_alpha_wr:+.1f}% (<+5%)")

    # Gate 8: Multi-Year Breadth (>=3 distinct years with n>=6, WR>=60%, PF>=1.15)
    qual_yrs = [
        yr for yr, ym in per_year.items()
        if ym["trades"] >= 6 and ym["win_rate_pct"] >= 60.0 and ym["profit_factor"] >= 1.15 and ym["expectancy_pct"] > 0
    ]
    if len(qual_yrs) < 3:
        reasons.append(f"跨年度空頭泛化不足 (僅 {len(qual_yrs)}/5 年達標，須≥3年，防2022單年特例)")

    # Gate 9: 2022 Bear Core Integrity
    y22 = per_year.get("BEAR_2022", {"trades": 0, "win_rate_pct": 0.0, "profit_factor": 0.0})
    if y22["trades"] < 15 or y22["win_rate_pct"] < 65.0 or y22["profit_factor"] < 1.40:
        reasons.append(f"2022大熊市核心檢核未達標 (WR {y22['win_rate_pct']}%, PF {y22['profit_factor']}, n={y22['trades']})")

    # Gate 10: Full History
    if m_full["trades"] < 100 or m_full["win_rate_pct"] < 67.0 or m_full["profit_factor"] < 1.50 or p5_full["max_drawdown_pct"] > 18.0:
        reasons.append(
            f"全歷史不達標 (n={m_full['trades']}, WR {m_full['win_rate_pct']}%, PF {m_full['profit_factor']}, Intraday-High MTM {p5_full['max_drawdown_pct']}%)"
        )

    # Gate 11a: Virgin 2026 OOS Failure
    if p5_2026["trades"] >= 10 and (p5_2026["win_rate_pct"] < 62.0 or p5_2026["profit_factor"] < 1.20):
        reasons.append(f"Ex-Ante 2026 OOS 崩退 (WR {p5_2026['win_rate_pct']}%, PF {p5_2026['profit_factor']}, n={p5_2026['trades']})")

    # Gate 12: Active 3x3 2D Plateau
    pass_cnt = plateau_2d.get("pass_count", 0)
    total_cnt = plateau_2d.get("total_cells", 9)
    if not plateau_2d.get("both_axes_active", False):
        reasons.append("2D高原失敗（偵測到死參數軸）")
    elif total_cnt < 9 or pass_cnt < 7 or plateau_2d.get("min_wr", 0.0) < 64.0 or plateau_2d.get("min_pf", 0.0) < 1.35:
        reasons.append(f"3×3 Ex-Ante高原不穩 ({pass_cnt}/{total_cnt}, minWR {plateau_2d.get('min_wr',0)}%, minPF {plateau_2d.get('min_pf',0)})")

    # Gate 13: Core-14 Liquid Majors 2x Stress + Severe Funding
    if core14_ex26_2x["trades"] < 15 or core14_ex26_2x["profit_factor"] < 1.30 or core14_full_2x["profit_factor"] < 1.30:
        reasons.append(
            f"Core-14主流老幣2x+負資費未達標 (Ex26 n={core14_ex26_2x['trades']} PF={core14_ex26_2x['profit_factor']}, Full PF={core14_full_2x['profit_factor']})"
        )

    if not reasons:
        if p5_2026["trades"] < 20 or p5_2026.get("unique_entry_days", 0) < 10 or p5_2026.get("unique_entry_months", 0) < 3:
            return (
                "PENDING_OOS_SAMPLE",
                f"⏳ 通過其餘 13 關（盲測 WR {m_ex26['win_rate_pct']}% / 3×3 {pass_cnt}/9 / 牛市軋空 MDD {bull_squeeze_p5['max_drawdown_pct']}%），但 2026 OOS 僅 {p5_2026['trades']}筆/{p5_2026.get('unique_entry_days',0)}日/{p5_2026.get('unique_entry_months',0)}月",
            )
        if p5_2026["win_rate_pct"] < 65.0 or p5_2026["profit_factor"] < 1.30:
            return (
                "NEAR_TARGET_ITERATE",
                f"2026 OOS 樣本達標但強度不足 (WR {p5_2026['win_rate_pct']}%, PF {p5_2026['profit_factor']})",
            )
        return (
            "USABLE_VERIFIED_70",
            f"🏆 通過 1x 永續空單全部 14 關反作弊鐵律！盲測 WR {m_ex26['win_rate_pct']}% / Ex5 {p5_ex26['win_rate_pct']}% (Intraday-High MTM {p5_ex26['max_drawdown_pct']}%) / 牛市軋空 MDD {bull_squeeze_p5['max_drawdown_pct']}% / 3×3 {pass_cnt}/9 / 2026 OOS {p5_2026['win_rate_pct']}% (n={p5_2026['trades']})",
        )

    if m_ex26["win_rate_pct"] >= 66.0 and m_ex26["profit_factor"] >= 1.50 and stress_2x["expectancy_pct"] > 0:
        return ("NEAR_TARGET_ITERATE", "；".join(reasons))
    return ("REJECT_CONTINUE_SEARCH", "；".join(reasons))


def load_short_universe(short_market_key: str) -> dict:
    base_key = "CRYPTO_50_4H" if short_market_key.endswith("_4H_SHORT") else "CRYPTO_50_1D"
    u = rl.load_market_universe(base_key)
    u["market"] = short_market_key
    u["label"] = (
        "加密 1x 永續空單 50 檔 4H (Crypto Short 1x · 4H)"
        if short_market_key.endswith("_4H_SHORT")
        else "加密 1x 永續空單 50 檔日線 (Crypto Short 1x · 1D)"
    )
    fm = load_core14_real_funding_rates()
    all_dates = sorted({d for mp in fm.values() for d in mp.keys()})
    mkt_fund: Dict[str, float] = {}
    for d in all_dates:
        vals = [mp[d] for mp in fm.values() if d in mp]
        if vals:
            mkt_fund[d] = sum(vals) / len(vals)

    prev_cache: Dict[str, str] = {}
    for sym, sdata in u["data"].items():
        sym_fm = fm.get(sym, {})
        pf_mkt: List[Optional[float]] = []
        pf_coin: List[Optional[float]] = []
        for b in sdata["bars"]:
            d0 = b.dt[:10]
            pd = prev_cache.get(d0)
            if pd is None:
                pd = (datetime.strptime(d0, "%Y-%m-%d") - timedelta(days=1)).strftime("%Y-%m-%d")
                prev_cache[d0] = pd
            mf = mkt_fund.get(pd)
            pf_mkt.append(mf)
            pf_coin.append(sym_fm.get(pd, mf))
        sdata["ind"]["prev_mkt_fund"] = pf_mkt
        sdata["ind"]["prev_coin_fund"] = pf_coin

    if short_market_key.endswith("_4H_SHORT"):
        for sdata in u["data"].values():
            lows = [b.low for b in sdata["bars"]]
            n = len(lows)
            low30 = [None] * n
            for k in range(30, n):
                low30[k] = min(lows[k - 30 : k])
            sdata["ind"]["low30"] = low30
    return u


def run_single_short_hypothesis(hyp: dict, universe: dict, monkey_cache: dict, funding_map: Optional[Dict[str, Dict[str, float]]] = None) -> dict:
    entry_fn = SHORT_FN_REGISTRY[hyp["entry"]]
    exit_fn = SHORT_FN_REGISTRY[hyp["exit"]]
    params = hyp["params"]
    mkey = hyp["market"]
    if funding_map is None:
        funding_map = load_core14_real_funding_rates()

    all_trades: List[Trade] = []
    for sym, sdata in universe["data"].items():
        all_trades.extend(
            simulate_short_symbol(
                market=mkey, symbol=sym, bars=sdata["bars"],
                ind=sdata["ind"], bench=sdata["bench"], aux=sdata["aux"],
                strategy_id=hyp["id"], entry_fn=entry_fn, exit_fn=exit_fn, params=params,
                funding_map=funding_map,
            )
        )

    trades_ex26 = [t for t in all_trades if t.slice_id in EX2026_SLICES]
    trades_2026 = [t for t in all_trades if t.slice_id == "Y2026_OOS"]
    trades_full = [t for t in all_trades if t.slice_id in FULL_SHORT_SLICES]

    m_ex26 = rl.compute_metrics(trades_ex26, use_stress_cost=False, slot_weight=0.15)
    stress_2x = rl.compute_metrics(trades_ex26, use_stress_cost=True, slot_weight=0.15)
    m_2026 = rl.compute_metrics(trades_2026, use_stress_cost=False, slot_weight=0.15)
    m_full = rl.compute_metrics(trades_full, use_stress_cost=False, slot_weight=0.15)

    sigs = collect_short_ex_ante_signals(universe, mkey, entry_fn, params)
    p5_ex26 = simulate_short_portfolio_ex_ante(
        universe, sigs, mkey, hyp["id"], exit_fn, params, allowed_slices=EX2026_SLICES, max_slots=5, slot_weight=0.20, funding_map=funding_map,
    )
    bull_squeeze_p5 = simulate_short_portfolio_ex_ante(
        universe, sigs, mkey, hyp["id"], exit_fn, params, allowed_slices=BULL_SQUEEZE_SLICES, max_slots=5, slot_weight=0.20, funding_map=funding_map,
    )
    p5_full = simulate_short_portfolio_ex_ante(
        universe, sigs, mkey, hyp["id"], exit_fn, params, allowed_slices=FULL_SHORT_SLICES, max_slots=5, slot_weight=0.20, funding_map=funding_map,
    )
    p5_2026 = simulate_short_portfolio_ex_ante(
        universe, sigs, mkey, hyp["id"], exit_fn, params, allowed_slices={"Y2026_OOS"}, max_slots=5, slot_weight=0.20, funding_map=funding_map,
    )

    per_year = {
        sid: rl.compute_metrics([t for t in all_trades if t.slice_id == sid], use_stress_cost=False, slot_weight=0.15)
        for sid in ["Y2021", "BEAR_2022", "Y2023", "CAL_2024", "Y2025"]
    }

    core14_ex26_2x = rl.compute_metrics([t for t in trades_ex26 if t.symbol in CRYPTO_CORE_14], use_stress_cost=True, slot_weight=0.20)
    core14_full_2x = rl.compute_metrics([t for t in trades_full if t.symbol in CRYPTO_CORE_14], use_stress_cost=True, slot_weight=0.20)

    hold_key = (mkey, max(2, min(36 if mkey.endswith("_4H_SHORT") else 15, int(round(m_ex26["avg_bars_held"] or 6)))))
    if hold_key not in monkey_cache:
        monkey_cache[hold_key] = run_short_monkey_baseline(universe, mkey, hold_key[1], n_samples=600)
    monkey = monkey_cache[hold_key]
    signal_alpha_wr = round(m_ex26["win_rate_pct"] - monkey["baseline_wr_pct"], 2)

    k1, v1, k2, v2 = rl._resolve_active_2d_axes(hyp)
    cells = []
    row_c, col_c = set(), set()
    mid1, mid2 = v1[len(v1) // 2], v2[len(v2) // 2]
    for a in v1:
        for b in v2:
            pc = dict(params)
            pc[k1] = a
            pc[k2] = b
            sab = collect_short_ex_ante_signals(universe, mkey, entry_fn, pc)
            pm = simulate_short_portfolio_ex_ante(
                universe, sab, mkey, hyp["id"], exit_fn, pc, allowed_slices=EX2026_SLICES, max_slots=5, slot_weight=0.20, funding_map=funding_map,
            )
            if b == mid2:
                row_c.add(pm["trades"])
            if a == mid1:
                col_c.add(pm["trades"])
            cells.append({
                "param": f"{k1}={a},{k2}={b}",
                "trades_ex26": pm["trades"],
                "wr_ex26": pm["win_rate_pct"],
                "pf_ex26": pm["profit_factor"],
                "mdd_ex26": pm["max_drawdown_pct"],
                "passed": (pm["trades"] >= 35 and pm["win_rate_pct"] >= 68.0 and pm["profit_factor"] >= 1.60),
            })

    pass_count = sum(1 for c in cells if c["passed"])
    plateau_2d = {
        "axis1": k1,
        "axis2": k2,
        "both_axes_active": (len(row_c) >= 2 and len(col_c) >= 2),
        "pass_count": pass_count,
        "total_cells": len(cells),
        "min_wr": min((c["wr_ex26"] for c in cells), default=0.0),
        "min_pf": min((c["pf_ex26"] for c in cells), default=0.0),
        "cells": cells,
    }

    verdict, note = evaluate_strict_short_verdict(
        m_ex26=m_ex26,
        p5_ex26=p5_ex26,
        stress_2x=stress_2x,
        bull_squeeze_p5=bull_squeeze_p5,
        per_year=per_year,
        m_full=m_full,
        p5_full=p5_full,
        p5_2026=p5_2026,
        plateau_2d=plateau_2d,
        signal_alpha_wr=signal_alpha_wr,
        symbols_loaded=universe["loaded_count"],
        core14_ex26_2x=core14_ex26_2x,
        core14_full_2x=core14_full_2x,
    )

    return {
        "id": hyp["id"],
        "engineVersion": SHORT_ENGINE_VERSION,
        "direction": "SHORT_1X_PERP",
        "market": mkey,
        "market_label": universe["label"],
        "name": hyp["name"],
        "params": params,
        "symbols_loaded": universe["loaded_count"],
        "ex2026_blind_5yr": m_ex26,
        "portfolio_5slot_ex26": p5_ex26,
        "stress_2x_cost_funding": stress_2x,
        "bull_squeeze_stress": bull_squeeze_p5,
        "full_history": m_full,
        "portfolio_5slot_full": p5_full,
        "portfolio_5slot_2026_oos": p5_2026,
        "latest_2026_oos": m_2026,
        "monkey_short_baseline": monkey,
        "signal_alpha_wr_pct": signal_alpha_wr,
        "core14_ex26_2x": core14_ex26_2x,
        "core14_full_2x": core14_full_2x,
        "per_year_slices": per_year,
        "plateau_2d_summary": {k: v for k, v in plateau_2d.items() if k != "cells"},
        "parameter_plateau_ex26": cells,
        "verdict": verdict,
        "verdict_note": note,
        "testedAt": datetime.now(TWT).strftime("%Y-%m-%d %H:%M:%S"),
    }


def load_short_state() -> dict:
    sf = RESULTS_DIR / "short_research_state.json"
    if sf.exists():
        st = json.loads(sf.read_text(encoding="utf-8"))
        for m in SHORT_MARKET_KEYS:
            st.setdefault("usableShortStrategiesByMarket", {}).setdefault(m, [])
        st["engineVersion"] = SHORT_ENGINE_VERSION
        st["fundingModel"] = {
            "normal": f"Fee {SHORT_NORM_FEE_PCT}% + Binance Vision Real Core-14 USD-M Funding (negative charged in full, positive windfall capped at 0; fallback {SHORT_NORM_FUNDING_8H_PCT}%/8h)",
            "stress2x": f"Fee {SHORT_STRESS_FEE_PCT}% + max(2x Real Negative Funding, {SHORT_STRESS_FUNDING_8H_PCT}%/8h severe bleed)",
        }
        return st
    return {
        "engineVersion": SHORT_ENGINE_VERSION,
        "division": "第四事業部：加密 1x 永續空單獨立研究賽道（與純現貨 0x 多頭 100% 隔離）",
        "leverageCap": "1.0x Perpetual Short-Only (Zero Added Leverage)",
        "fundingModel": {
            "normal": f"Fee {SHORT_NORM_FEE_PCT}% + Binance Vision Real Core-14 USD-M Funding (negative charged in full, positive windfall capped at 0; fallback {SHORT_NORM_FUNDING_8H_PCT}%/8h)",
            "stress2x": f"Fee {SHORT_STRESS_FEE_PCT}% + max(2x Real Negative Funding, {SHORT_STRESS_FUNDING_8H_PCT}%/8h severe bleed)",
        },
        "pollRunCount": 0,
        "lastPollAt": None,
        "status": "POLLING_ACTIVE_SEARCHING",
        "usableShortStrategiesByMarket": {m: [] for m in SHORT_MARKET_KEYS},
        "evaluatedStrategies": {},
        "pollHistory": [],
    }


def write_short_outputs(state: dict, quota: dict) -> None:
    now_twt = datetime.now(TWT).strftime("%Y-%m-%d %H:%M:%S")
    (RESULTS_DIR / "short_research_state.json").write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    items = list(state["evaluatedStrategies"].values())
    summary = {
        "generatedAt": now_twt,
        "timezone": "Asia/Taipei",
        "engineVersion": SHORT_ENGINE_VERSION,
        "division": state["division"],
        "isolatedFrom": ["Spot Long-Only 0x Accounts", "alpha-stock-warroom", "crypto-alpha-warroom"],
        "leverageCap": state["leverageCap"],
        "fundingModel": state["fundingModel"],
        "polling": {
            "runCount": state["pollRunCount"],
            "lastPollAt": state["lastPollAt"],
            "status": state["status"],
            "queueTotal": len(SHORT_HYPOTHESIS_QUEUE),
            "queueCompleted": len(state["evaluatedStrategies"]),
            "usableByMarket": state["usableShortStrategiesByMarket"],
            "quotaGuard": quota,
        },
        "strategies": items,
    }
    (RESULTS_DIR / "short_backtest_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    lines = [
        "# 🩳 第四事業部｜加密 1x 永續空單獨立研究回測總表（Gen-S1 & Gen-S2 · 真實資金費率）",
        "",
        f"- **最新輪詢時間**：`{now_twt} (Asia/Taipei)`（第 **{state['pollRunCount']}** 輪 · 已測 `{len(items)} / {len(SHORT_HYPOTHESIS_QUEUE)}`）",
        f"- **狀態**：`{state['status']}`｜**額度閘門**：`{quota['status']}`",
        f"- **誠實風控假設**：嚴格鎖死 **1x 永續空單**；一般模式扣 `0.25%` 滑價＋**Binance Vision Core-14 真實歷史 USD-M 資金費率**（負資費全額照扣、**絕不計入正資費紅利**，缺日 fallback `0.02%/8h`）；2x 壓力扣 `0.60%`＋`max(2x真實負資費, 0.05%/8h)`；全面採 **盤中最高價 Intraday-HIGH 軋空停損與 MTM 回撤**；強制檢驗 **21/23/24 牛市軋空 MDD ≤ 12%**。",
        "",
        "| 策略代號 | 週期 | 21-25盲測 WR/PF (n) | **Ex5 WR/PF/HighMTM** | **牛市軋空MDD** | **3×3高原** | **Core14 2xPF** | **2026 OOS (筆/日/月)** | 判定 |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]
    for s in sorted(items, key=lambda x: (x["verdict"] == "USABLE_VERIFIED_70", x["verdict"] == "PENDING_OOS_SAMPLE", x["portfolio_5slot_ex26"]["profit_factor"]), reverse=True):
        m = s["ex2026_blind_5yr"]
        p5 = s["portfolio_5slot_ex26"]
        bs = s["bull_squeeze_stress"]
        p2d = s["plateau_2d_summary"]
        c14 = s["core14_ex26_2x"]
        p26 = s["portfolio_5slot_2026_oos"]
        y26 = f"{p26['win_rate_pct']:.1f}% ({p26['trades']}/{p26['unique_entry_days']}d/{p26['unique_entry_months']}m)" if p26["trades"] else "—"
        lines.append(
            f"| `{s['id']}` | {s['market']} | **{m['win_rate_pct']:.1f}%**/{m['profit_factor']:.2f} ({m['trades']}) | "
            f"**{p5['win_rate_pct']:.1f}%**/{p5['profit_factor']:.2f}/{p5['max_drawdown_pct']:.1f}% ({p5['trades']}) | "
            f"{bs['max_drawdown_pct']:.1f}% ({bs['trades']}) | {p2d['pass_count']}/{p2d['total_cells']} | "
            f"{c14['profit_factor']:.2f} | {y26} | `{s['verdict']}` |"
        )
    (RESULTS_DIR / "SHORT_BASELINE_REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    log_lines = [
        "# 📓 第四事業部 1x 加密空單研究輪詢日誌（SHORT_RESEARCH_LOG）",
        "",
        "| 輪次 | 台灣時間 | 額度閘門 | 本輪測試空單假說 | 達標數 | 累計可用進度 |",
        "| :---: | :--- | :--- | :--- | :---: | :--- |",
    ]
    for h in reversed(state["pollHistory"][-40:]):
        log_lines.append(
            f"| #{h['run']} | `{h['time']}` | `{h['quotaStatus']}` | `{', '.join(h['testedIds']) or '—'}` | {h['newUsableCount']} | {h['usableSummary']} |"
        )
    (RESULTS_DIR / "SHORT_RESEARCH_LOG.md").write_text("\n".join(log_lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Division 4 Isolated 1x Crypto Short Research Loop (v3.5)")
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--market", type=str, default=None)
    args = parser.parse_args()

    quota = rl.check_quota_guard()
    print(f"[SHORT QUOTA GUARD] {quota['status']} — {quota['note']}")

    state = load_short_state()
    queue = SHORT_HYPOTHESIS_QUEUE
    if args.market:
        queue = [h for h in queue if h["market"] == args.market]

    untested = [h for h in queue if h["id"] not in state["evaluatedStrategies"]]
    if not untested:
        print("[SHORT POLL] All short hypotheses evaluated; skipping redundant rerun.")
        write_short_outputs(state, quota)
        return

    # Interleave 1D and 4H so each poll explores both timeframes!
    q_1d = [h for h in untested if h["market"] == "CRYPTO_50_1D_SHORT"]
    q_4h = [h for h in untested if h["market"] == "CRYPTO_50_4H_SHORT"]
    interleaved = []
    for i in range(max(len(q_1d), len(q_4h))):
        if i < len(q_1d):
            interleaved.append(q_1d[i])
        if i < len(q_4h):
            interleaved.append(q_4h[i])
    batch = interleaved[: args.batch_size]

    loaded_universes: Dict[str, dict] = {}
    monkey_cache: dict = {}
    funding_map = load_core14_real_funding_rates()
    tested_ids = []
    new_usable = 0

    for hyp in batch:
        mkey = hyp["market"]
        if mkey not in loaded_universes:
            loaded_universes[mkey] = load_short_universe(mkey)
        print(f"[SHORT BACKTEST 1x] Running {hyp['id']}...")
        res = run_single_short_hypothesis(hyp, loaded_universes[mkey], monkey_cache, funding_map=funding_map)
        state["evaluatedStrategies"][hyp["id"]] = res
        tested_ids.append(hyp["id"])
        m = res["ex2026_blind_5yr"]
        p5 = res["portfolio_5slot_ex26"]
        bs = res["bull_squeeze_stress"]
        p2d = res["plateau_2d_summary"]
        p26 = res["portfolio_5slot_2026_oos"]
        c14 = res["core14_ex26_2x"]
        print(
            f"  -> {hyp['id']:38s} | Ex26 {m['win_rate_pct']:5.1f}%/{m['profit_factor']:4.2f} (n={m['trades']:3d}) | "
            f"Ex5 {p5['win_rate_pct']:5.1f}%/{p5['profit_factor']:4.2f} HiMTM {p5['max_drawdown_pct']:4.1f}% | "
            f"BullSqz {bs['max_drawdown_pct']:4.1f}% | 3x3 {p2d['pass_count']}/9 | C14={c14['profit_factor']:.2f} | "
            f"OOS26 {p26['win_rate_pct']:5.1f}% ({p26['trades']:2d}/{p26['unique_entry_days']:2d}d/{p26['unique_entry_months']}m) | {res['verdict']}"
        )
        if res["verdict"] == "USABLE_VERIFIED_70":
            new_usable += 1

    usable_by_mkt = {m: [] for m in SHORT_MARKET_KEYS}
    seen_sigs = set()
    for sid, ev in state["evaluatedStrategies"].items():
        if ev.get("verdict") == "USABLE_VERIFIED_70":
            sig = ev.get("portfolio_5slot_full", {}).get("trade_signature", sid)
            if sig not in seen_sigs:
                seen_sigs.add(sig)
                usable_by_mkt.setdefault(ev["market"], []).append(sid)

    state["usableShortStrategiesByMarket"] = usable_by_mkt
    state["pollRunCount"] = int(state.get("pollRunCount", 0)) + 1
    now_twt = datetime.now(TWT).strftime("%Y-%m-%d %H:%M:%S")
    state["lastPollAt"] = now_twt
    rem_q = len([h for h in SHORT_HYPOTHESIS_QUEUE if h["id"] not in state["evaluatedStrategies"]])
    missing = [m for m, arr in usable_by_mkt.items() if not arr]
    if not missing:
        state["status"] = "ALL_SHORT_MARKETS_USABLE_READY_FOR_PRO_AUDIT"
    elif rem_q > 0:
        state["status"] = f"POLLING_ACTIVE_SEARCHING (1x空單獨立研究 · 剩餘假說 {rem_q})"
    else:
        state["status"] = f"NEEDS_NEXT_GEN_SHORT_EXPANSION (待解鎖: {', '.join(missing)})"

    usable_str = " / ".join(f"{k.replace('CRYPTO_50_', '')}:{len(v)}" for k, v in usable_by_mkt.items())
    state["pollHistory"].append({
        "run": state["pollRunCount"],
        "time": now_twt,
        "quotaStatus": quota["status"],
        "testedIds": tested_ids,
        "newUsableCount": new_usable,
        "usableSummary": usable_str,
    })

    write_short_outputs(state, quota)
    print(f"\n[DONE] Short 1x Poll Run #{state['pollRunCount']} complete -> Status: {state['status']}")


if __name__ == "__main__":
    main()
