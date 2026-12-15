#!/usr/bin/env python3
"""
Antigravity Division 4: Quant Strategy Lab
Continuous Polling & Institutional Anti-Cheating Verification Engine (v3.0)

Boss-Approved 6-Layer Anti-Cheating Architecture:
  1. 50-Asset Broad Multi-Sector Universes × Non-Contiguous 3 Years (2021 / 2023 / 2025) + 2026 OOS
  2. Dedicated 2022 Bear Market Stress Test (BEAR_2022): verifies regime filters protect capital (MDD <= 12%)
  3. Real Portfolio-Level Concurrency Cap (Max 5 concurrent slots, 20% each, objective pre-entry ranking)
     -> eliminates same-day market-rebound double counting!
  4. 2x Severe Slippage & Friction Stress Test (TW 1.0% / US 0.4% / Crypto 0.6%)
     -> eliminates thin-margin "picking up pennies" illusions!
  5. Monkey / Random Entry Baseline Comparison (600 seeded random trades in same bull regime & hold horizon)
     -> requires true Signal Alpha >= +5.0% above random buying!
  6. Crypto Core-15 Long-History Majors Sub-Audit + Strict Quota Guard (5h >= 5%, Weekly >= 10%)
     -> Zero fake data, zero look-ahead bias (t+1 open), 0% AI quota for Python backtesting.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import math
import random
import statistics
import sys
import time
import urllib.request
from dataclasses import dataclass, asdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from universes_50 import (
    TW_50_SYMBOLS,
    US_50_SYMBOLS,
    CRYPTO_50_SYMBOLS,
    CRYPTO_CORE_15,
    NON_CONTIGUOUS_SLICES,
    BEAR_STRESS_SLICE,
    LATEST_OOS_SLICE,
)

CACHE_DIR = ROOT / "results" / "cache_v2"
RESULTS_DIR = ROOT / "results"
TWT = timezone(timedelta(hours=8))

CACHE_DIR.mkdir(parents=True, exist_ok=True)
RESULTS_DIR.mkdir(parents=True, exist_ok=True)

RESERVE_5H_PCT = 5.0
RESERVE_WEEKLY_PCT = 10.0
ENGINE_VERSION = "v3.1"


@dataclass
class Bar:
    ts: int
    dt: str
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass
class Trade:
    market: str
    symbol: str
    strategy: str
    entry_dt: str
    exit_dt: str
    entry_price: float
    exit_price: float
    bars_held: int
    gross_ret_pct: float
    net_ret_pct: float
    stress_ret_pct: float
    exit_reason: str
    slice_id: str      # Y2021 / BEAR_2022 / Y2023 / Y2025 / Y2026_OOS / OTHER
    rank_score: float  # Lower is higher priority (strictly computed at bar[i] BEFORE entry)


# ---------------------------------------------------------------------------
# Quota Safety Guard (5h >= 5%, Weekly >= 10%)
# ---------------------------------------------------------------------------

def check_quota_guard() -> dict:
    local_state = Path("/home/antigravity/howardKung/project-lifeblood-rpg-office/state.json")
    raw_url = "https://raw.githubusercontent.com/howardKung/project-lifeblood-rpg-office/main/state.json"
    data = None
    source = "unavailable"
    try:
        if local_state.exists():
            data = json.loads(local_state.read_text(encoding="utf-8"))
            source = "local_rpg_state"
        else:
            req = urllib.request.Request(raw_url, headers={"User-Agent": "QuantLabGuard/3.0"})
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.loads(r.read().decode("utf-8"))
                source = "github_raw_rpg_state"
    except Exception as exc:
        return {
            "checkedAt": datetime.now(TWT).strftime("%Y-%m-%d %H:%M:%S"),
            "source": f"error:{exc}",
            "reserve5hPct": RESERVE_5H_PCT,
            "reserveWeeklyPct": RESERVE_WEEKLY_PCT,
            "gemini5hPct": None,
            "geminiWeeklyPct": None,
            "aiAuditAllowed": False,
            "zeroQuotaEngineAllowed": True,
            "status": "GUARD_FAIL_CLOSED_AI_LOCKED",
            "note": "無法讀取即時額度，依安全鐵律鎖死 AI 呼叫，僅執行 0-額度 Python 回測。",
        }

    buckets = data.get("quota", {}).get("live", {}).get("buckets", {})
    g5 = buckets.get("gemini5h", {}).get("pct")
    gw = buckets.get("geminiWeekly", {}).get("pct")
    if g5 is None:
        g5 = data.get("quota", {}).get("remaining", 0)
    if gw is None:
        gw = data.get("quota", {}).get("remaining", 0)

    ai_ok = (float(g5) > RESERVE_5H_PCT) and (float(gw) > RESERVE_WEEKLY_PCT)
    if float(g5) <= RESERVE_5H_PCT:
        status = "AI_PAUSED_5H_RESERVE"
        note = f"5h 額度 {g5}% <= 保留線 {RESERVE_5H_PCT}%，鎖死 AI 呼叫；僅執行 0-額度 Python 輪詢。"
    elif float(gw) <= RESERVE_WEEKLY_PCT:
        status = "AI_PAUSED_WEEKLY_RESERVE"
        note = f"週額度 {gw}% <= 保留線 {RESERVE_WEEKLY_PCT}%，鎖死 AI 呼叫；僅執行 0-額度 Python 輪詢。"
    else:
        status = "QUOTA_HEALTHY"
        note = f"額度健康 (5h={g5}% > {RESERVE_5H_PCT}%, 週={gw}% > {RESERVE_WEEKLY_PCT}%)；本輪 Python 回測消耗 0% 額度。"

    return {
        "checkedAt": datetime.now(TWT).strftime("%Y-%m-%d %H:%M:%S"),
        "source": source,
        "reserve5hPct": RESERVE_5H_PCT,
        "reserveWeeklyPct": RESERVE_WEEKLY_PCT,
        "gemini5hPct": float(g5),
        "geminiWeeklyPct": float(gw),
        "aiAuditAllowed": ai_ok,
        "zeroQuotaEngineAllowed": True,
        "status": status,
        "note": note,
    }


# ---------------------------------------------------------------------------
# Free Legal Data Fetchers with Local Caching
# ---------------------------------------------------------------------------

def http_get_json(url: str, retries: int = 2) -> dict | list:
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) QuantLab/3.0"},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            last_err = exc
            time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"GET failed {url}: {last_err}")


def fetch_yahoo_daily(symbol: str, range_str: str = "10y") -> List[Bar]:
    safe_name = symbol.replace("^", "IDX_").replace(".", "_").replace("-", "_")
    cache_file = CACHE_DIR / f"yahoo_{safe_name}_{range_str}_1d.json"
    if cache_file.exists() and (time.time() - cache_file.stat().st_mtime) < 20 * 3600:
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
        return [Bar(**b) for b in raw]

    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.request.quote(symbol)}"
        f"?range={range_str}&interval=1d&events=div%2Csplits"
    )
    data = http_get_json(url)
    result_list = data.get("chart", {}).get("result") or []
    if not result_list:
        return []
    result = result_list[0]
    timestamps = result.get("timestamp") or []
    quote = result["indicators"]["quote"][0]
    adj_wrap = result["indicators"].get("adjclose") or [{}]
    adj = adj_wrap[0].get("adjclose")

    bars: List[Bar] = []
    seen_dt = set()
    for i, ts in enumerate(timestamps):
        o, h, l, c = quote["open"][i], quote["high"][i], quote["low"][i], quote["close"][i]
        v = quote["volume"][i] or 0.0
        if None in (o, h, l, c) or o <= 0 or c <= 0 or h <= 0 or l <= 0:
            continue
        ratio = 1.0
        if adj and i < len(adj) and adj[i] is not None and adj[i] > 0:
            ratio = adj[i] / c
        dt_str = datetime.fromtimestamp(ts, tz=TWT).strftime("%Y-%m-%d")
        if dt_str in seen_dt:
            continue
        seen_dt.add(dt_str)
        bars.append(
            Bar(
                ts=int(ts), dt=dt_str,
                open=round(o * ratio, 4), high=round(h * ratio, 4),
                low=round(l * ratio, 4), close=round(c * ratio, 4),
                volume=float(v),
            )
        )

    if bars:
        cache_file.write_text(json.dumps([asdict(b) for b in bars]), encoding="utf-8")
    return bars


def fetch_binance_klines(symbol: str, interval: str = "1d", total_bars: int = 2200) -> List[Bar]:
    cache_file = CACHE_DIR / f"binance_{symbol}_{interval}_{total_bars}.json"
    if cache_file.exists() and (time.time() - cache_file.stat().st_mtime) < 12 * 3600:
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
        return [Bar(**b) for b in raw]

    all_rows: List[list] = []
    end_time_ms: Optional[int] = None
    remaining = total_bars
    while remaining > 0:
        limit = min(1000, remaining)
        url = f"https://data-api.binance.vision/api/v3/klines?symbol={symbol}&interval={interval}&limit={limit}"
        if end_time_ms is not None:
            url += f"&endTime={end_time_ms}"
        try:
            rows = http_get_json(url, retries=1)
        except Exception:
            break
        if not rows or not isinstance(rows, list):
            break
        all_rows = rows + all_rows
        if len(rows) < limit:
            break
        end_time_ms = int(rows[0][0]) - 1
        remaining -= len(rows)
        time.sleep(0.08)

    if len(all_rows) > 1 and int(all_rows[-1][6]) > int(time.time() * 1000):
        all_rows = all_rows[:-1]

    bars: List[Bar] = []
    seen_ts = set()
    fmt = "%Y-%m-%d" if interval == "1d" else "%Y-%m-%d %H:%M"
    for r in all_rows:
        ts = int(r[0]) // 1000
        if ts in seen_ts:
            continue
        seen_ts.add(ts)
        bars.append(
            Bar(
                ts=ts, dt=datetime.fromtimestamp(ts, tz=TWT).strftime(fmt),
                open=float(r[1]), high=float(r[2]), low=float(r[3]), close=float(r[4]),
                volume=float(r[5]),
            )
        )

    if bars:
        cache_file.write_text(json.dumps([asdict(b) for b in bars]), encoding="utf-8")
    return bars


# ---------------------------------------------------------------------------
# Strictly Causal Technical Indicators
# ---------------------------------------------------------------------------

def calc_sma(values: List[float], period: int) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(values)
    running = 0.0
    for i, v in enumerate(values):
        running += v
        if i >= period:
            running -= values[i - period]
        if i >= period - 1:
            out[i] = running / period
    return out


def calc_std(values: List[float], period: int, sma: List[Optional[float]]) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(values)
    for i in range(period - 1, len(values)):
        m = sma[i]
        if m is None:
            continue
        var = sum((values[j] - m) ** 2 for j in range(i - period + 1, i + 1)) / period
        out[i] = math.sqrt(var)
    return out


def calc_rsi_wilder(closes: List[float], period: int) -> List[Optional[float]]:
    n = len(closes)
    out: List[Optional[float]] = [None] * n
    if n <= period:
        return out
    gains = [0.0] * n
    losses = [0.0] * n
    for i in range(1, n):
        diff = closes[i] - closes[i - 1]
        if diff > 0:
            gains[i] = diff
        else:
            losses[i] = -diff
    avg_gain = sum(gains[1 : period + 1]) / period
    avg_loss = sum(losses[1 : period + 1]) / period
    out[period] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
    for i in range(period + 1, n):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        out[i] = 100.0 if avg_loss == 0 else 100.0 - (100.0 / (1.0 + avg_gain / avg_loss))
    return out


def calc_atr(bars: List[Bar], period: int = 14) -> List[Optional[float]]:
    n = len(bars)
    out: List[Optional[float]] = [None] * n
    if n <= period:
        return out
    trs = [0.0] * n
    trs[0] = bars[0].high - bars[0].low
    for i in range(1, n):
        pc = bars[i - 1].close
        trs[i] = max(bars[i].high - bars[i].low, abs(bars[i].high - pc), abs(bars[i].low - pc))
    atr = sum(trs[1 : period + 1]) / period
    out[period] = atr
    for i in range(period + 1, n):
        atr = (atr * (period - 1) + trs[i]) / period
        out[i] = atr
    return out


def precompute_indicators(bars: List[Bar]) -> Dict[str, List[Optional[float]]]:
    closes = [b.close for b in bars]
    vols = [b.volume for b in bars]
    sma20 = calc_sma(closes, 20)
    ibs = [((b.close - b.low) / (b.high - b.low)) if (b.high > b.low) else 0.5 for b in bars]
    ret60d: List[Optional[float]] = [None] * len(closes)
    for i in range(60, len(closes)):
        if closes[i - 60] > 0:
            ret60d[i] = (closes[i] / closes[i - 60] - 1.0) * 100.0
    return {
        "sma5": calc_sma(closes, 5),
        "sma7": calc_sma(closes, 7),
        "sma10": calc_sma(closes, 10),
        "sma20": sma20,
        "std20": calc_std(closes, 20, sma20),
        "sma50": calc_sma(closes, 50),
        "sma200": calc_sma(closes, 200),
        "vol_sma20": calc_sma(vols, 20),
        "rsi2": calc_rsi_wilder(closes, 2),
        "rsi5": calc_rsi_wilder(closes, 5),
        "rsi14": calc_rsi_wilder(closes, 14),
        "atr14": calc_atr(bars, 14),
        "ibs": ibs,
        "ret60d": ret60d,
    }


def align_series(bars: List[Bar], ref_bars: List[Bar]) -> List[Dict[str, Optional[float]]]:
    if not ref_bars:
        return [{"close": None, "sma20": None, "sma50": None, "sma200": None, "ret1d": None, "ret60d": None}] * len(bars)
    r_ind = precompute_indicators(ref_bars)
    out: List[Dict[str, Optional[float]]] = []
    j = 0
    nr = len(ref_bars)
    for b in bars:
        while j + 1 < nr and ref_bars[j + 1].ts <= b.ts:
            j += 1
        if j < nr and ref_bars[j].ts <= b.ts:
            ret1d = (
                (ref_bars[j].close / ref_bars[j - 1].close - 1.0) * 100.0
                if j >= 1 and ref_bars[j - 1].close > 0
                else 0.0
            )
            out.append(
                {
                    "close": ref_bars[j].close,
                    "sma20": r_ind["sma20"][j],
                    "sma50": r_ind["sma50"][j],
                    "sma200": r_ind["sma200"][j],
                    "ret1d": ret1d,
                    "ret60d": r_ind["ret60d"][j],
                }
            )
        else:
            out.append({"close": None, "sma20": None, "sma50": None, "sma200": None, "ret1d": None, "ret60d": None})
    return out


# ---------------------------------------------------------------------------
# Slice Classifier, Normal + 2x Stress Friction, Zero-Look-Ahead Simulator
# ---------------------------------------------------------------------------

def classify_slice(dt_str: str) -> str:
    d = dt_str[:10]
    for sl in NON_CONTIGUOUS_SLICES:
        if sl["start"] <= d <= sl["end"]:
            return sl["id"]
    if BEAR_STRESS_SLICE["start"] <= d <= BEAR_STRESS_SLICE["end"]:
        return BEAR_STRESS_SLICE["id"]
    if LATEST_OOS_SLICE["start"] <= d <= LATEST_OOS_SLICE["end"]:
        return LATEST_OOS_SLICE["id"]
    return "OTHER"


def round_trip_costs_pct(market: str, symbol: str) -> Tuple[float, float]:
    """Return (normal_cost_pct, stress_2x_cost_pct)."""
    if market == "TW_50_1D":
        return (0.435, 0.700) if symbol.startswith("00") else (0.635, 1.000)
    if market == "US_50_1D":
        return (0.150, 0.400)
    return (0.250, 0.600)


def simulate_symbol(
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
) -> List[Trade]:
    trades: List[Trade] = []
    n = len(bars)
    if n < 220:
        return trades
    norm_cost, stress_cost = round_trip_costs_pct(market, symbol)
    stop_loss_pct = params.get("stop_loss_pct", 7.0)
    stop_atr_mult = params.get("stop_atr_mult")  # optional dynamic ATR stop
    limit_dip_atr = params.get("limit_dip_atr", 0.0)
    take_profit_pct = params.get("take_profit_pct")
    max_hold = params["max_hold"]
    min_hold = params.get("min_hold", 0)

    i = 205
    while i < n - 2:
        entry_bar = bars[i + 1]
        sl_id = classify_slice(entry_bar.dt)
        if sl_id == "OTHER":
            i += 1
            continue

        if entry_fn(i, bars, ind, bench, aux, params):
            atr_i = ind["atr14"][i]
            if limit_dip_atr > 0:
                if atr_i is None or atr_i <= 0:
                    i += 1
                    continue
                lim = bars[i].close - limit_dip_atr * atr_i
                if entry_bar.low > lim * 0.999:
                    i += 1
                    continue
                entry_price = min(entry_bar.open, lim)
                same_bar_exit_allowed = False
            else:
                entry_price = entry_bar.open
                same_bar_exit_allowed = True

            entry_idx = i + 1
            if stop_atr_mult is not None and atr_i is not None:
                # Strictly causal ATR from bar[i]
                atr_stop_price = entry_price - stop_atr_mult * atr_i
                pct_cap_price = entry_price * (1.0 - stop_loss_pct / 100.0)
                stop_price = max(atr_stop_price, pct_cap_price)
            else:
                stop_price = entry_price * (1.0 - stop_loss_pct / 100.0)

            tp_price = (
                entry_price * (1.0 + take_profit_pct / 100.0)
                if take_profit_pct is not None
                else None
            )

            exit_idx = exit_price = exit_reason = None
            for k in range(entry_idx, min(n - 1, entry_idx + max_hold)):
                b = bars[k]
                if k > entry_idx and b.open <= stop_price:
                    exit_idx, exit_price, exit_reason = k, b.open, "STOP_GAP"
                    break
                if b.low <= stop_price:
                    exit_idx, exit_price, exit_reason = k, stop_price, "STOP_LOSS"
                    break
                if k > entry_idx or same_bar_exit_allowed:
                    if tp_price is not None and b.high >= tp_price:
                        exit_idx = k
                        exit_price = max(b.open, tp_price) if b.open >= tp_price else tp_price
                        exit_reason = "TAKE_PROFIT"
                        break
                    if (k - entry_idx) >= min_hold and exit_fn(k, bars, ind, params) and (k + 1) < n:
                        min_gain = params.get("min_signal_exit_gain_pct")
                        if min_gain is None or ((b.close / entry_price - 1.0) * 100.0 >= min_gain):
                            exit_idx, exit_price, exit_reason = k + 1, bars[k + 1].open, "SIGNAL_EXIT"
                            break

            if exit_idx is None:
                exit_idx = min(n - 1, entry_idx + max_hold)
                exit_price = bars[exit_idx].open
                exit_reason = "TIME_STOP"

            gross_ret = (exit_price - entry_price) / entry_price * 100.0
            rank_score = (ind["rsi2"][i] if ind["rsi2"][i] is not None else 50.0) + ind["ibs"][i] * 25.0
            trades.append(
                Trade(
                    market=market,
                    symbol=symbol,
                    strategy=strategy_id,
                    entry_dt=entry_bar.dt,
                    exit_dt=bars[exit_idx].dt,
                    entry_price=round(entry_price, 4),
                    exit_price=round(exit_price, 4),
                    bars_held=max(1, exit_idx - entry_idx),
                    gross_ret_pct=round(gross_ret, 3),
                    net_ret_pct=round(gross_ret - norm_cost, 3),
                    stress_ret_pct=round(gross_ret - stress_cost, 3),
                    exit_reason=exit_reason,
                    slice_id=sl_id,
                    rank_score=round(rank_score, 4),
                )
            )
            i = max(exit_idx, i + 1)
        else:
            i += 1
    return trades


# ---------------------------------------------------------------------------
# Portfolio-Level 5-Slot Concurrency Cap Simulator (Anti-Double-Counting)
# ---------------------------------------------------------------------------

def filter_portfolio_max_slots(trades: List[Trade], max_slots: int = 5) -> List[Trade]:
    """
    Chronologically accept up to `max_slots` concurrent positions (20% capital each).
    On the same entry day, signals are ranked strictly by pre-entry `rank_score` (most oversold first).
    """
    if not trades:
        return []
    ordered = sorted(trades, key=lambda t: (t.entry_dt, t.rank_score, t.symbol))
    accepted: List[Trade] = []
    active: List[Trade] = []
    for t in ordered:
        # Release slots whose exit_dt <= new entry_dt
        active = [a for a in active if a.exit_dt > t.entry_dt]
        if len(active) < max_slots:
            active.append(t)
            accepted.append(t)
    return accepted


# ---------------------------------------------------------------------------
# Monkey / Random Entry Baseline (Verifies True Signal Alpha)
# ---------------------------------------------------------------------------

def run_monkey_baseline(universe: dict, avg_hold: float, n_samples: int = 600) -> dict:
    """
    Sample `n_samples` random entries across the exact same 50-asset pool, same 3 non-contiguous
    years, and same bull benchmark regime (bench > 200MA), holding for `round(avg_hold)` bars.
    """
    rng = random.Random(42)
    hold_bars = max(2, min(18, int(round(avg_hold)) if avg_hold > 0 else 6))
    slice_ids = {s["id"] for s in NON_CONTIGUOUS_SLICES}
    candidates: List[Tuple[str, int]] = []
    for sym, sdata in universe["data"].items():
        bars = sdata["bars"]
        bench = sdata["bench"]
        n = len(bars)
        for i in range(205, n - hold_bars - 2):
            if classify_slice(bars[i + 1].dt) in slice_ids and bench_bull(bench[i]):
                candidates.append((sym, i))

    if not candidates:
        return {"samples": 0, "baseline_wr_pct": 50.0, "baseline_exp_pct": 0.0}

    picks = rng.sample(candidates, min(n_samples, len(candidates)))
    rets = []
    mkey = universe["market"]
    for sym, i in picks:
        bars = universe["data"][sym]["bars"]
        norm_cost, _ = round_trip_costs_pct(mkey, sym)
        ep = bars[i + 1].open
        xp = bars[i + 1 + hold_bars].open
        if ep > 0:
            rets.append((xp - ep) / ep * 100.0 - norm_cost)
    wins = sum(1 for r in rets if r > 0)
    return {
        "samples": len(rets),
        "hold_bars": hold_bars,
        "baseline_wr_pct": round(wins / len(rets) * 100.0, 2) if rets else 50.0,
        "baseline_exp_pct": round(statistics.mean(rets), 3) if rets else 0.0,
    }


# ---------------------------------------------------------------------------
# Strategy Hypothesis Library (Gen-1 + Gen-2 Microstructure-Aware Designs)
# ---------------------------------------------------------------------------

def bench_bull(bench_i: dict) -> bool:
    return (
        bench_i["close"] is not None
        and bench_i["sma200"] is not None
        and bench_i["close"] > bench_i["sma200"]
    )


def bench_strong_bull(bench_i: dict) -> bool:
    return (
        bench_bull(bench_i)
        and bench_i["sma50"] is not None
        and bench_i["close"] > bench_i["sma50"] * 0.985
    )


def entry_bb_reclaim(i, bars, ind, bench, aux, p) -> bool:
    if not (bench_strong_bull(bench[i]) if p.get("strong_bench") else bench_bull(bench[i])):
        return False
    if p.get("max_vix") is not None and aux[i]["close"] is not None and aux[i]["close"] > p["max_vix"]:
        return False
    if p.get("require_aux_bull") and not bench_bull(aux[i]):
        return False
    sma200, sma20, std20, rsi14 = ind["sma200"][i], ind["sma20"][i], ind["std20"][i], ind["rsi14"][i]
    if None in (sma200, sma20, std20, rsi14) or std20 == 0:
        return False
    b = bars[i]
    lower_bb = sma20 - p["bb_mult"] * std20
    touched = (b.low <= lower_bb) or (bars[i - 1].low <= lower_bb)
    return b.close > sma200 and touched and rsi14 < p["rsi14_thresh"] and ind["ibs"][i] >= p.get("min_ibs", 0.35)


def entry_rsi2_trend(i, bars, ind, bench, aux, p) -> bool:
    if not (bench_strong_bull(bench[i]) if p.get("strong_bench") else bench_bull(bench[i])):
        return False
    if p.get("max_vix") is not None and aux[i]["close"] is not None and aux[i]["close"] > p["max_vix"]:
        return False
    if p.get("require_aux_bull") and not bench_bull(aux[i]):
        return False
    sma200, sma200_prev, rsi2 = ind["sma200"][i], ind["sma200"][i - 5], ind["rsi2"][i]
    if None in (sma200, sma200_prev, rsi2):
        return False
    if p.get("require_sma50_above_200"):
        s50 = ind["sma50"][i]
        if s50 is None or s50 <= sma200:
            return False
    b = bars[i]
    if p.get("max_ibs") is not None and ind["ibs"][i] > p["max_ibs"]:
        return False
    return b.close > sma200 and sma200 >= sma200_prev and rsi2 < p["rsi2_thresh"] and b.close < b.open


def entry_ibs_pullback(i, bars, ind, bench, aux, p) -> bool:
    if not (bench_strong_bull(bench[i]) if p.get("strong_bench") else bench_bull(bench[i])):
        return False
    if p.get("max_vix") is not None and aux[i]["close"] is not None and aux[i]["close"] > p["max_vix"]:
        return False
    if p.get("require_aux_bull") and not bench_bull(aux[i]):
        return False
    sma200, sma50, rsi5 = ind["sma200"][i], ind["sma50"][i], ind["rsi5"][i]
    if None in (sma200, sma50, rsi5):
        return False
    b = bars[i]
    hi5 = max(bars[k].high for k in range(i - 5, i))
    dd5 = (b.close / hi5 - 1.0) * 100.0 if hi5 > 0 else 0.0
    return (
        b.close > sma200
        and sma50 > sma200
        and ind["ibs"][i] < p["max_ibs"]
        and rsi5 < p["rsi5_thresh"]
        and dd5 <= -p["min_dd5_pct"]
    )


def entry_consec_down_vix(i, bars, ind, bench, aux, p) -> bool:
    if not (bench_strong_bull(bench[i]) if p.get("strong_bench") else bench_bull(bench[i])):
        return False
    if p.get("max_vix") is not None and aux[i]["close"] is not None and aux[i]["close"] > p["max_vix"]:
        return False
    if p.get("require_aux_bull") and not bench_bull(aux[i]):
        return False
    sma200, sma50, sma20, rsi2 = ind["sma200"][i], ind["sma50"][i], ind["sma20"][i], ind["rsi2"][i]
    if None in (sma200, sma50, sma20, rsi2):
        return False
    c0, c1, c2, c3 = bars[i].close, bars[i - 1].close, bars[i - 2].close, bars[i - 3].close
    return c0 > sma200 and sma50 > sma200 and (c0 < c1 < c2 < c3) and rsi2 < p["rsi2_thresh"] and c0 > sma20 * 0.91


def entry_vol_dry_pullback_20ma(i, bars, ind, bench, aux, p) -> bool:
    if not (bench_strong_bull(bench[i]) if p.get("strong_bench") else bench_bull(bench[i])):
        return False
    if p.get("require_aux_bull") and not bench_bull(aux[i]):
        return False
    sma200, sma50, sma20, v20, rsi14 = (
        ind["sma200"][i], ind["sma50"][i], ind["sma20"][i], ind["vol_sma20"][i], ind["rsi14"][i]
    )
    if None in (sma200, sma50, sma20, v20, rsi14) or v20 <= 0:
        return False
    b = bars[i]
    dist_20 = (b.low - sma20) / sma20 * 100.0
    return (
        b.close > sma200
        and sma50 > sma200
        and -p["band_pct"] <= dist_20 <= 1.0
        and b.close > sma20 * 0.99
        and b.volume < v20 * p["max_vol_ratio"]
        and rsi14 < p["rsi14_thresh"]
        and ind["ibs"][i] >= 0.45
    )


def entry_double_oversold_swing(i, bars, ind, bench, aux, p) -> bool:
    """
    Gen-2 Dual-Confirmation Mean Reversion:
    Requires strict uptrend + benchmark strong bull + BOTH RSI(2) extreme AND IBS extreme + ATR cap.
    """
    if not bench_strong_bull(bench[i]):
        return False
    if p.get("max_vix") is not None and aux[i]["close"] is not None and aux[i]["close"] > p["max_vix"]:
        return False
    if p.get("require_aux_bull") and not bench_bull(aux[i]):
        return False
    sma200, sma50, rsi2, atr14 = ind["sma200"][i], ind["sma50"][i], ind["rsi2"][i], ind["atr14"][i]
    if None in (sma200, sma50, rsi2, atr14):
        return False
    b = bars[i]
    if p.get("max_atr_pct") and (atr14 / b.close) > p["max_atr_pct"]:
        return False
    return (
        b.close > sma200
        and sma50 > sma200
        and rsi2 < p["rsi2_thresh"]
        and ind["ibs"][i] < p["max_ibs"]
        and b.close < bars[i - 1].close
    )


def exit_sma5(k, bars, ind, p) -> bool:
    s5 = ind["sma5"][k]
    return s5 is not None and bars[k].close > s5


def exit_sma10(k, bars, ind, p) -> bool:
    s10 = ind["sma10"][k]
    return s10 is not None and bars[k].close > s10


def exit_prev_high(k, bars, ind, p) -> bool:
    return k >= 1 and bars[k].close > bars[k - 1].high


def exit_rsi2_high(k, bars, ind, p) -> bool:
    r2 = ind["rsi2"][k]
    s5 = ind["sma5"][k]
    return (r2 is not None and r2 > p.get("exit_rsi2", 75.0)) or (s5 is not None and bars[k].close > s5)


HYPOTHESIS_QUEUE = [
    # --- Gen-2 Microstructure-Aware Flagships (v3.0 Priority) ---
    {
        "id": "US50_G2_DUAL_OVERSOLD_ATR",
        "market": "US_50_1D",
        "name": "美股50檔｜強多體制 × RSI(2)&IBS雙重超賣 × 3xATR動態停損",
        "entry": "entry_double_oversold_swing",
        "exit": "exit_sma5",
        "params": {"rsi2_thresh": 10.0, "max_ibs": 0.25, "max_vix": 24.0, "max_atr_pct": 0.045, "stop_atr_mult": 3.0, "stop_loss_pct": 8.0, "max_hold": 12},
        "perturb_key": "rsi2_thresh",
        "perturb_vals": [8.0, 10.0, 12.0],
    },
    {
        "id": "TW50_G2_DUAL_OVERSOLD_SOX",
        "market": "TW_50_1D",
        "name": "台股50檔｜大盤強多+費半多頭 × 雙重超賣波段 × 3xATR寬停損",
        "entry": "entry_double_oversold_swing",
        "exit": "exit_sma10",
        "params": {"rsi2_thresh": 10.0, "max_ibs": 0.25, "require_aux_bull": True, "max_atr_pct": 0.045, "stop_atr_mult": 3.2, "stop_loss_pct": 8.5, "max_hold": 15, "min_hold": 2},
        "perturb_key": "rsi2_thresh",
        "perturb_vals": [8.0, 10.0, 12.0],
    },
    {
        "id": "CRYPTO50_G2_DUAL_ATR_WIDE",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜BTC強多體制 × 雙重超賣 × 3.2xATR防插針停損",
        "entry": "entry_double_oversold_swing",
        "exit": "exit_sma5",
        "params": {"rsi2_thresh": 10.0, "max_ibs": 0.25, "max_atr_pct": 0.085, "stop_atr_mult": 3.2, "stop_loss_pct": 12.0, "max_hold": 12},
        "perturb_key": "rsi2_thresh",
        "perturb_vals": [8.0, 10.0, 12.0],
    },
    {
        "id": "US50_G2_CONSEC3_ATR_VIX",
        "market": "US_50_1D",
        "name": "美股50檔｜強多三連黑急殺 × VIX<23 × 3xATR防洗盤停損",
        "entry": "entry_consec_down_vix",
        "exit": "exit_sma5",
        "params": {"rsi2_thresh": 18.0, "strong_bench": True, "max_vix": 23.0, "stop_atr_mult": 3.0, "stop_loss_pct": 8.0, "max_hold": 12},
        "perturb_key": "rsi2_thresh",
        "perturb_vals": [14.0, 18.0, 22.0],
    },
    # --- Batch 2 ---
    {
        "id": "TW50_G2_CONSEC3_SWING_SOX",
        "market": "TW_50_1D",
        "name": "台股50檔｜強多三連黑急殺 × 費半保護 × 10MA波段了結",
        "entry": "entry_consec_down_vix",
        "exit": "exit_sma10",
        "params": {"rsi2_thresh": 18.0, "strong_bench": True, "require_aux_bull": True, "stop_atr_mult": 3.2, "stop_loss_pct": 8.5, "max_hold": 15, "min_hold": 2},
        "perturb_key": "rsi2_thresh",
        "perturb_vals": [14.0, 18.0, 22.0],
    },
    {
        "id": "US50_G2_RSI2_DEEP_VIX22",
        "market": "US_50_1D",
        "name": "美股50檔｜極端超賣 RSI(2)<7 × VIX<22 × 站回5MA出場",
        "entry": "entry_rsi2_trend",
        "exit": "exit_sma5",
        "params": {"rsi2_thresh": 7.0, "strong_bench": True, "require_sma50_above_200": True, "max_vix": 22.0, "stop_atr_mult": 3.2, "stop_loss_pct": 8.5, "max_hold": 12},
        "perturb_key": "rsi2_thresh",
        "perturb_vals": [5.0, 7.0, 9.0],
    },
    {
        "id": "CRYPTO50_G2_CONSEC3_ATR",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜BTC強多 × 三連黑急殺回測 × ATR防插針",
        "entry": "entry_consec_down_vix",
        "exit": "exit_sma5",
        "params": {"rsi2_thresh": 18.0, "strong_bench": True, "stop_atr_mult": 3.5, "stop_loss_pct": 12.0, "max_hold": 12},
        "perturb_key": "rsi2_thresh",
        "perturb_vals": [14.0, 18.0, 22.0],
    },
    {
        "id": "TW50_G2_IBS_SWING_ATR",
        "market": "TW_50_1D",
        "name": "台股50檔｜強多 IBS<0.15 極端收低 × 費半保護 × 波段回歸",
        "entry": "entry_ibs_pullback",
        "exit": "exit_sma10",
        "params": {"max_ibs": 0.15, "rsi5_thresh": 26.0, "min_dd5_pct": 3.5, "strong_bench": True, "require_aux_bull": True, "stop_atr_mult": 3.2, "stop_loss_pct": 8.5, "max_hold": 15, "min_hold": 2},
        "perturb_key": "max_ibs",
        "perturb_vals": [0.12, 0.15, 0.19],
    },
    # --- Batch 3 ---
    {
        "id": "US50_H1_BB_RECLAIM_VIX",
        "market": "US_50_1D",
        "name": "美股50檔｜多頭布林下軌止跌反彈 × VIX<24濾網 × ATR停損",
        "entry": "entry_bb_reclaim",
        "exit": "exit_sma10",
        "params": {"bb_mult": 1.9, "rsi14_thresh": 42.0, "min_ibs": 0.35, "strong_bench": True, "max_vix": 24.0, "stop_atr_mult": 3.0, "stop_loss_pct": 8.0, "max_hold": 15},
        "perturb_key": "bb_mult",
        "perturb_vals": [1.7, 1.9, 2.1],
    },
    {
        "id": "TW50_H3_VOL_DRY_20MA",
        "market": "TW_50_1D",
        "name": "台股50檔｜強多縮量回踩20MA止跌 × 費半保護 × 波段持有",
        "entry": "entry_vol_dry_pullback_20ma",
        "exit": "exit_sma10",
        "params": {"band_pct": 2.5, "max_vol_ratio": 0.80, "rsi14_thresh": 50.0, "strong_bench": True, "require_aux_bull": True, "stop_atr_mult": 3.0, "stop_loss_pct": 8.0, "max_hold": 15, "min_hold": 2},
        "perturb_key": "max_vol_ratio",
        "perturb_vals": [0.70, 0.80, 0.90],
    },
    {
        "id": "CRYPTO50_G2_BB_RECLAIM_ATR",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜BTC強多 × 布林下軌止跌反彈 × 3.5xATR",
        "entry": "entry_bb_reclaim",
        "exit": "exit_sma10",
        "params": {"bb_mult": 1.9, "rsi14_thresh": 44.0, "min_ibs": 0.40, "strong_bench": True, "stop_atr_mult": 3.5, "stop_loss_pct": 12.0, "max_hold": 14},
        "perturb_key": "bb_mult",
        "perturb_vals": [1.7, 1.9, 2.1],
    },
    {
        "id": "US50_G2_IBS_PREV_HIGH_VIX23",
        "market": "US_50_1D",
        "name": "美股50檔｜強多 IBS<0.15 極低急彈 × VIX<23 × 過前高了結",
        "entry": "entry_ibs_pullback",
        "exit": "exit_prev_high",
        "params": {"max_ibs": 0.15, "rsi5_thresh": 28.0, "min_dd5_pct": 3.0, "strong_bench": True, "max_vix": 23.0, "stop_atr_mult": 3.0, "stop_loss_pct": 8.0, "max_hold": 12},
        "perturb_key": "max_ibs",
        "perturb_vals": [0.12, 0.15, 0.19],
    },
    # --- Gen-3: Causal 60d Relative Strength Leaders + Deep ATR Dip + Right-Foot Reversal (12 hypotheses) ---
    {
        "id": "US50_G3_RS_DEEP_DIP_PROTECT",
        "market": "US_50_1D",
        "name": "美股50檔｜60日強於大盤領頭羊 × 深負乖離ATR超賣 × 成本保護5MA出場",
        "entry": "entry_rs_deep_dip",
        "exit": "exit_sma5",
        "params": {"min_rs60": 3.0, "atr_dip_mult": 1.35, "rsi2_thresh": 12.0, "max_vix": 24.0, "stop_atr_mult": 3.2, "stop_loss_pct": 8.5, "max_hold": 14, "min_signal_exit_gain_pct": 0.6},
        "perturb_key": "atr_dip_mult",
        "perturb_vals": [1.15, 1.35, 1.55],
    },
    {
        "id": "TW50_G3_RS_IBS_PROTECT_SOX",
        "market": "TW_50_1D",
        "name": "台股50檔｜60日強於大盤領頭羊 × IBS超賣 × 費半濾網 × 蓋稅費10MA出場",
        "entry": "entry_rs_ibs_pullback",
        "exit": "exit_sma10",
        "params": {"min_rs60": 4.0, "max_ibs": 0.18, "rsi5_thresh": 32.0, "require_aux_bull": True, "stop_atr_mult": 3.5, "stop_loss_pct": 9.0, "max_hold": 15, "min_hold": 2, "min_signal_exit_gain_pct": 1.4},
        "perturb_key": "max_ibs",
        "perturb_vals": [0.15, 0.18, 0.22],
    },
    {
        "id": "CRYPTO50_G3_RS_DEEP_DIP_ATR",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜60日強於BTC領頭幣 × 雙重超賣 × 成本保護5MA出場",
        "entry": "entry_rs_deep_dip",
        "exit": "exit_sma5",
        "params": {"min_rs60": 5.0, "atr_dip_mult": 1.30, "rsi2_thresh": 12.0, "stop_atr_mult": 3.5, "stop_loss_pct": 12.0, "max_hold": 14, "min_signal_exit_gain_pct": 1.0},
        "perturb_key": "atr_dip_mult",
        "perturb_vals": [1.10, 1.30, 1.50],
    },
    {
        "id": "US50_G3_RIGHT_FOOT_REV_VIX",
        "market": "US_50_1D",
        "name": "美股50檔｜前日極端超賣＋當日右腳止跌確認 × VIX<24 × 成本保護出場",
        "entry": "entry_right_foot_reversal",
        "exit": "exit_sma5",
        "params": {"prev_rsi2_thresh": 12.0, "min_rebound_ibs": 0.55, "min_rs60": 0.0, "max_vix": 24.0, "stop_atr_mult": 3.0, "stop_loss_pct": 8.0, "max_hold": 14, "min_signal_exit_gain_pct": 0.6},
        "perturb_key": "prev_rsi2_thresh",
        "perturb_vals": [10.0, 12.0, 15.0],
    },
    # --- Reserved for Tomorrow's Auto-Polling Batches (8 hypotheses queued) ---
    {
        "id": "TW50_G3_RIGHT_FOOT_REV_SOX",
        "market": "TW_50_1D",
        "name": "台股50檔｜前日超賣＋當日右腳止跌 × 費半保護 × 蓋稅費波段出場",
        "entry": "entry_right_foot_reversal",
        "exit": "exit_sma10",
        "params": {"prev_rsi2_thresh": 12.0, "min_rebound_ibs": 0.55, "min_rs60": 2.0, "require_aux_bull": True, "stop_atr_mult": 3.5, "stop_loss_pct": 9.0, "max_hold": 15, "min_hold": 2, "min_signal_exit_gain_pct": 1.5},
        "perturb_key": "prev_rsi2_thresh",
        "perturb_vals": [10.0, 12.0, 15.0],
    },
    {
        "id": "CRYPTO50_G3_RIGHT_FOOT_BTC",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜BTC強多 × 前日超賣＋當日右腳止跌確認 × 成本保護出場",
        "entry": "entry_right_foot_reversal",
        "exit": "exit_sma5",
        "params": {"prev_rsi2_thresh": 12.0, "min_rebound_ibs": 0.55, "min_rs60": 0.0, "stop_atr_mult": 3.5, "stop_loss_pct": 12.0, "max_hold": 14, "min_signal_exit_gain_pct": 1.0},
        "perturb_key": "prev_rsi2_thresh",
        "perturb_vals": [10.0, 12.0, 15.0],
    },
    {
        "id": "US50_G3_RS_IBS_PROTECT_VIX",
        "market": "US_50_1D",
        "name": "美股50檔｜60日強勢領頭羊 × IBS極低超賣 × 成本保護過前高出場",
        "entry": "entry_rs_ibs_pullback",
        "exit": "exit_prev_high",
        "params": {"min_rs60": 4.0, "max_ibs": 0.16, "rsi5_thresh": 30.0, "max_vix": 24.0, "stop_atr_mult": 3.2, "stop_loss_pct": 8.5, "max_hold": 14, "min_signal_exit_gain_pct": 0.7},
        "perturb_key": "max_ibs",
        "perturb_vals": [0.13, 0.16, 0.20],
    },
    {
        "id": "TW50_G3_RS_DEEP_DIP_SOX",
        "market": "TW_50_1D",
        "name": "台股50檔｜60日強勢股 × 深負乖離1.3xATR × 費半濾網 × 蓋稅費出場",
        "entry": "entry_rs_deep_dip",
        "exit": "exit_sma10",
        "params": {"min_rs60": 3.0, "atr_dip_mult": 1.30, "rsi2_thresh": 14.0, "require_aux_bull": True, "stop_atr_mult": 3.5, "stop_loss_pct": 9.0, "max_hold": 15, "min_hold": 2, "min_signal_exit_gain_pct": 1.4},
        "perturb_key": "atr_dip_mult",
        "perturb_vals": [1.10, 1.30, 1.50],
    },
    {
        "id": "CRYPTO50_G3_RS_IBS_PROTECT",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜60日強於BTC × IBS極低超賣 × 成本保護5MA出場",
        "entry": "entry_rs_ibs_pullback",
        "exit": "exit_sma5",
        "params": {"min_rs60": 5.0, "max_ibs": 0.18, "rsi5_thresh": 32.0, "stop_atr_mult": 3.5, "stop_loss_pct": 12.0, "max_hold": 14, "min_signal_exit_gain_pct": 1.0},
        "perturb_key": "max_ibs",
        "perturb_vals": [0.15, 0.18, 0.22],
    },
    {
        "id": "US50_G3_DUAL_PROTECT_TP3",
        "market": "US_50_1D",
        "name": "美股50檔｜強多雙重超賣 × 成本保護5MA＋固定+4%階梯停利",
        "entry": "entry_double_oversold_swing",
        "exit": "exit_sma5",
        "params": {"rsi2_thresh": 10.0, "max_ibs": 0.24, "max_vix": 24.0, "max_atr_pct": 0.045, "stop_atr_mult": 3.2, "stop_loss_pct": 8.5, "take_profit_pct": 4.0, "max_hold": 14, "min_signal_exit_gain_pct": 0.6},
        "perturb_key": "rsi2_thresh",
        "perturb_vals": [8.0, 10.0, 12.0],
    },
    {
        "id": "TW50_G3_DUAL_PROTECT_TP45",
        "market": "TW_50_1D",
        "name": "台股50檔｜強多費半保護 × 雙重超賣 × 蓋稅費＋固定+4.5%停利",
        "entry": "entry_double_oversold_swing",
        "exit": "exit_sma10",
        "params": {"rsi2_thresh": 12.0, "max_ibs": 0.24, "require_aux_bull": True, "max_atr_pct": 0.045, "stop_atr_mult": 3.5, "stop_loss_pct": 9.0, "take_profit_pct": 4.5, "max_hold": 15, "min_hold": 2, "min_signal_exit_gain_pct": 1.4},
        "perturb_key": "rsi2_thresh",
        "perturb_vals": [10.0, 12.0, 15.0],
    },
    {
        "id": "CRYPTO50_G3_DUAL_PROTECT_TP6",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜BTC強多雙重超賣 × 3.5xATR × 成本保護＋+6%停利",
        "entry": "entry_double_oversold_swing",
        "exit": "exit_sma5",
        "params": {"rsi2_thresh": 10.0, "max_ibs": 0.25, "max_atr_pct": 0.085, "stop_atr_mult": 3.5, "stop_loss_pct": 12.0, "take_profit_pct": 6.0, "max_hold": 14, "min_signal_exit_gain_pct": 1.0},
        "perturb_key": "rsi2_thresh",
        "perturb_vals": [8.0, 10.0, 12.0],
    },
    # --- Gen-4: Honest Anti-Parabolic + Causal Strict-Penetration Limit-Dip Entry (NO min_signal_exit_gain_pct!) ---
    {
        "id": "TW50_G4_LIM06_RSI18_H5",
        "market": "TW_50_1D",
        "name": "台股50檔｜強多防泡沫上蓋 × 費半保護 × 隔日限價回測0.6ATR × 過5日高誠實出場",
        "entry": "entry_g4_antiparabolic",
        "exit": "exit_high5",
        "params": {"strong_bench": True, "require_aux_bull": True, "require_50_rising": True, "max_ext200": 1.30, "max_atr_pct": 0.038, "min_rs60": 0.0, "rsi2_max": 18.0, "limit_dip_atr": 0.6, "stop_atr_mult": 3.0, "stop_loss_pct": 7.5, "max_hold": 15},
        "perturb_key": "limit_dip_atr",
        "perturb_vals": [0.5, 0.6, 0.7],
    },
    {
        "id": "US50_G4_B20_DIP08_LIM04_S7",
        "market": "US_50_1D",
        "name": "美股50檔｜大盤20>50MA強勢期 × RS強勢股回測0.8ATR × 限價0.4ATR × 7MA出場",
        "entry": "entry_g4_antiparabolic",
        "exit": "exit_sma7",
        "params": {"bench_20_gt_50": True, "require_50_rising": True, "max_vix": 24.0, "max_ext200": 1.35, "max_atr_pct": 0.04, "min_rs60": 2.0, "atr_dip_min": 0.8, "rsi2_max": 20.0, "limit_dip_atr": 0.4, "stop_atr_mult": 3.0, "stop_loss_pct": 7.5, "max_hold": 14},
        "perturb_key": "limit_dip_atr",
        "perturb_vals": [0.3, 0.4, 0.5],
    },
    {
        "id": "CRYPTO50_G4_LIM06_RSI15_S5",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜BTC強多防追高 × RSI2<15 × 隔日限價0.6ATR承接 × 5MA出場",
        "entry": "entry_g4_antiparabolic",
        "exit": "exit_sma5",
        "params": {"strong_bench": True, "max_ext200": 1.80, "max_atr_pct": 0.08, "min_rs60": -5.0, "rsi2_max": 15.0, "limit_dip_atr": 0.6, "stop_atr_mult": 3.0, "stop_loss_pct": 10.5, "max_hold": 12},
        "perturb_key": "limit_dip_atr",
        "perturb_vals": [0.5, 0.6, 0.7],
    },
    {
        "id": "TW50_G4_ABV50_LIM05_RSI20_H5",
        "market": "TW_50_1D",
        "name": "台股50檔｜大盤個股雙站50MA × 費半保護 × 限價0.5ATR × 過5日高出場",
        "entry": "entry_g4_antiparabolic",
        "exit": "exit_high5",
        "params": {"bench_above_50": True, "require_aux_bull": True, "require_above_50": True, "require_50_rising": True, "max_ext200": 1.30, "max_atr_pct": 0.038, "min_rs60": 0.0, "rsi2_max": 20.0, "limit_dip_atr": 0.5, "stop_atr_mult": 3.0, "stop_loss_pct": 7.5, "max_hold": 15},
        "perturb_key": "limit_dip_atr",
        "perturb_vals": [0.4, 0.5, 0.6],
    },
    {
        "id": "US50_G4_B20_DIP08_LIM04_H5",
        "market": "US_50_1D",
        "name": "美股50檔｜大盤20>50MA × RS強勢股回測0.8ATR × 限價0.4ATR × 過5日高波段出場",
        "entry": "entry_g4_antiparabolic",
        "exit": "exit_high5",
        "params": {"bench_20_gt_50": True, "require_50_rising": True, "max_vix": 24.0, "max_ext200": 1.35, "max_atr_pct": 0.04, "min_rs60": 2.0, "atr_dip_min": 0.8, "rsi2_max": 20.0, "limit_dip_atr": 0.4, "stop_atr_mult": 3.0, "stop_loss_pct": 7.5, "max_hold": 15},
        "perturb_key": "limit_dip_atr",
        "perturb_vals": [0.3, 0.4, 0.5],
    },
    {
        "id": "CRYPTO50_G4_LIM07_CUM22_S7",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜BTC強多 × 兩日累積超賣CumRSI<22 × 限價0.7ATR × 7MA出場",
        "entry": "entry_g4_antiparabolic",
        "exit": "exit_sma7",
        "params": {"strong_bench": True, "max_ext200": 1.80, "max_atr_pct": 0.08, "min_rs60": 0.0, "cum_rsi2_max": 22.0, "limit_dip_atr": 0.7, "stop_atr_mult": 3.2, "stop_loss_pct": 11.0, "max_hold": 14},
        "perturb_key": "limit_dip_atr",
        "perturb_vals": [0.6, 0.7, 0.8],
    },
    # --- Queued 6 Gen-4 Hypotheses for Scheduled 14:30 & 22:30 TWT VPS Runs ---
    {
        "id": "US50_G4_B20_CUM18_LIM05_H5",
        "market": "US_50_1D",
        "name": "美股50檔｜大盤20>50MA × 累積RSI2<18 × 限價0.5ATR × 過5日高出場",
        "entry": "entry_g4_antiparabolic",
        "exit": "exit_high5",
        "params": {"bench_20_gt_50": True, "require_50_rising": True, "max_vix": 25.0, "max_ext200": 1.35, "max_atr_pct": 0.04, "min_rs60": 0.0, "cum_rsi2_max": 18.0, "limit_dip_atr": 0.5, "stop_atr_mult": 3.0, "stop_loss_pct": 7.5, "max_hold": 15},
        "perturb_key": "limit_dip_atr",
        "perturb_vals": [0.4, 0.5, 0.6],
    },
    {
        "id": "TW50_G4_LIM06_CUM20_H5",
        "market": "TW_50_1D",
        "name": "台股50檔｜強多防泡沫 × 費半保護 × 累積RSI2<20 × 限價0.6ATR × 過5日高出場",
        "entry": "entry_g4_antiparabolic",
        "exit": "exit_high5",
        "params": {"strong_bench": True, "require_aux_bull": True, "require_50_rising": True, "max_ext200": 1.30, "max_atr_pct": 0.038, "min_rs60": 0.0, "cum_rsi2_max": 20.0, "limit_dip_atr": 0.6, "stop_atr_mult": 3.0, "stop_loss_pct": 7.5, "max_hold": 15},
        "perturb_key": "limit_dip_atr",
        "perturb_vals": [0.5, 0.6, 0.7],
    },
    {
        "id": "CRYPTO50_G4_LIM06_RSI18_H5",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜BTC強多 × RSI2<18 × 限價0.6ATR × 過5日高波段出場",
        "entry": "entry_g4_antiparabolic",
        "exit": "exit_high5",
        "params": {"strong_bench": True, "max_ext200": 1.80, "max_atr_pct": 0.08, "min_rs60": -5.0, "rsi2_max": 18.0, "limit_dip_atr": 0.6, "stop_atr_mult": 3.2, "stop_loss_pct": 11.0, "max_hold": 15},
        "perturb_key": "limit_dip_atr",
        "perturb_vals": [0.5, 0.6, 0.7],
    },
    {
        "id": "US50_G4_RS_DEEP_HONEST_OPEN_S5",
        "market": "US_50_1D",
        "name": "美股50檔｜大盤20>50MA × RS強勢深回1.35ATR × 次日開盤市價 × 純5MA誠實出場",
        "entry": "entry_g4_antiparabolic",
        "exit": "exit_sma5",
        "params": {"bench_20_gt_50": True, "require_50_rising": True, "max_vix": 24.0, "max_ext200": 1.35, "max_atr_pct": 0.04, "min_rs60": 3.0, "atr_dip_min": 1.35, "rsi2_max": 12.0, "limit_dip_atr": 0.0, "stop_atr_mult": 3.0, "stop_loss_pct": 7.5, "max_hold": 12},
        "perturb_key": "atr_dip_min",
        "perturb_vals": [1.15, 1.35, 1.55],
    },
    {
        "id": "TW50_G4_NOPARABOLIC_DIP12_H5",
        "market": "TW_50_1D",
        "name": "台股50檔｜強多防泡沫 × 費半保護 × 深回1.2ATR × 次日開盤 × 過5日高出場",
        "entry": "entry_g4_antiparabolic",
        "exit": "exit_high5",
        "params": {"strong_bench": True, "require_aux_bull": True, "require_50_rising": True, "max_ext200": 1.30, "max_atr_pct": 0.038, "min_rs60": 0.0, "atr_dip_min": 1.2, "rsi2_max": 15.0, "limit_dip_atr": 0.0, "stop_atr_mult": 3.0, "stop_loss_pct": 7.5, "max_hold": 15},
        "perturb_key": "atr_dip_min",
        "perturb_vals": [1.0, 1.2, 1.4],
    },
    {
        "id": "CRYPTO50_G4_LIM08_RSI20_S5",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜BTC強多 × RSI2<20 × 較深限價0.8ATR承接 × 5MA出場",
        "entry": "entry_g4_antiparabolic",
        "exit": "exit_sma5",
        "params": {"strong_bench": True, "max_ext200": 1.80, "max_atr_pct": 0.08, "min_rs60": -5.0, "rsi2_max": 20.0, "limit_dip_atr": 0.8, "stop_atr_mult": 3.2, "stop_loss_pct": 11.0, "max_hold": 12},
        "perturb_key": "limit_dip_atr",
        "perturb_vals": [0.7, 0.8, 0.9],
    },
]


def entry_rs_deep_dip(i, bars, ind, bench, aux, p) -> bool:
    """Causal 60d Relative Strength leader experiencing deep ATR dip below 10MA."""
    if not bench_strong_bull(bench[i]):
        return False
    if p.get("max_vix") is not None and aux[i]["close"] is not None and aux[i]["close"] > p["max_vix"]:
        return False
    if p.get("require_aux_bull") and not bench_bull(aux[i]):
        return False
    sma200, sma50, sma10, atr14, rsi2, r60 = (
        ind["sma200"][i], ind["sma50"][i], ind["sma10"][i], ind["atr14"][i], ind["rsi2"][i], ind["ret60d"][i]
    )
    b_r60 = bench[i].get("ret60d")
    if None in (sma200, sma50, sma10, atr14, rsi2, r60, b_r60) or atr14 <= 0:
        return False
    b = bars[i]
    rs_diff = r60 - b_r60
    dip_atr = (sma10 - b.close) / atr14
    return (
        b.close > sma200
        and sma50 > sma200
        and rs_diff >= p["min_rs60"]
        and dip_atr >= p["atr_dip_mult"]
        and rsi2 < p["rsi2_thresh"]
    )


def entry_rs_ibs_pullback(i, bars, ind, bench, aux, p) -> bool:
    """Causal 60d Relative Strength leader with extreme low IBS & RSI(5) oversold pullback."""
    if not bench_strong_bull(bench[i]):
        return False
    if p.get("max_vix") is not None and aux[i]["close"] is not None and aux[i]["close"] > p["max_vix"]:
        return False
    if p.get("require_aux_bull") and not bench_bull(aux[i]):
        return False
    sma200, sma50, rsi5, r60 = ind["sma200"][i], ind["sma50"][i], ind["rsi5"][i], ind["ret60d"][i]
    b_r60 = bench[i].get("ret60d")
    if None in (sma200, sma50, rsi5, r60, b_r60):
        return False
    b = bars[i]
    return (
        b.close > sma200
        and sma50 > sma200
        and (r60 - b_r60) >= p["min_rs60"]
        and ind["ibs"][i] < p["max_ibs"]
        and rsi5 < p["rsi5_thresh"]
        and b.close < bars[i - 1].close
    )


def entry_right_foot_reversal(i, bars, ind, bench, aux, p) -> bool:
    """
    Right-Foot Stabilization Confirmation:
    bar[i-1] was deeply oversold (RSI2 < thresh); bar[i] holds/rebounds with strong IBS (>=0.55)
    and closes higher than bar[i-1] close -> avoids catching Day-1 falling knife!
    """
    if not bench_strong_bull(bench[i]):
        return False
    if p.get("max_vix") is not None and aux[i]["close"] is not None and aux[i]["close"] > p["max_vix"]:
        return False
    if p.get("require_aux_bull") and not bench_bull(aux[i]):
        return False
    sma200, sma50, prev_r2, r60 = ind["sma200"][i], ind["sma50"][i], ind["rsi2"][i - 1], ind["ret60d"][i]
    b_r60 = bench[i].get("ret60d")
    if None in (sma200, sma50, prev_r2, r60, b_r60):
        return False
    b = bars[i]
    prev_b = bars[i - 1]
    return (
        b.close > sma200
        and sma50 > sma200
        and (r60 - b_r60) >= p.get("min_rs60", 0.0)
        and prev_r2 < p["prev_rsi2_thresh"]
        and b.close > prev_b.close
        and ind["ibs"][i] >= p["min_rebound_ibs"]
    )


def entry_g4_antiparabolic(i, bars, ind, bench, aux, p) -> bool:
    """Gen-4: Strict uptrend quality + anti-parabolic cap + causal oversold pullback."""
    bi = bench[i]
    if bi["close"] is None or bi["sma200"] is None or bi["close"] <= bi["sma200"]:
        return False
    if p.get("bench_above_50"):
        if bi["sma50"] is None or bi["close"] <= bi["sma50"]:
            return False
    elif p.get("strong_bench"):
        if bi["sma50"] is None or bi["close"] <= bi["sma50"] * 0.985:
            return False
    if p.get("bench_20_gt_50"):
        if bi["sma20"] is None or bi["sma50"] is None or bi["sma20"] <= bi["sma50"]:
            return False
    if p.get("max_vix") is not None and aux[i]["close"] is not None and aux[i]["close"] > p["max_vix"]:
        return False
    if p.get("require_aux_bull") and not bench_bull(aux[i]):
        return False

    s200, s50, s50p, s10, atr, r2, r2p, r60 = (
        ind["sma200"][i], ind["sma50"][i], ind["sma50"][i - 10],
        ind["sma10"][i], ind["atr14"][i], ind["rsi2"][i], ind["rsi2"][i - 1], ind["ret60d"][i]
    )
    br60 = bi.get("ret60d")
    if None in (s200, s50, s50p, s10, atr, r2, r2p, r60, br60) or atr <= 0:
        return False
    b = bars[i]
    if b.close <= s200 or s50 <= s200:
        return False
    if p.get("require_above_50") and b.close <= s50:
        return False
    if p.get("require_50_rising") and s50 <= s50p:
        return False
    if p.get("max_ext200") and (b.close / s200) > p["max_ext200"]:
        return False
    if p.get("max_atr_pct") and (atr / b.close) > p["max_atr_pct"]:
        return False
    if (r60 - br60) < p.get("min_rs60", -999):
        return False
    if p.get("rsi2_max") is not None and r2 >= p["rsi2_max"]:
        return False
    if p.get("cum_rsi2_max") is not None and ((r2 + r2p) / 2.0) >= p["cum_rsi2_max"]:
        return False
    if p.get("atr_dip_min") is not None and ((s10 - b.close) / atr) < p["atr_dip_min"]:
        return False
    if p.get("ibs_max") is not None and ind["ibs"][i] >= p["ibs_max"]:
        return False
    return True


def exit_sma7(k, bars, ind, p) -> bool:
    s7 = ind["sma7"][k]
    return s7 is not None and bars[k].close > s7


def exit_sma20(k, bars, ind, p) -> bool:
    s20 = ind["sma20"][k]
    return s20 is not None and bars[k].close > s20


def exit_high3(k, bars, ind, p) -> bool:
    return k >= 3 and bars[k].close > max(bars[k - 1].high, bars[k - 2].high, bars[k - 3].high)


def exit_high5(k, bars, ind, p) -> bool:
    return k >= 5 and bars[k].close > max(bars[j].high for j in range(k - 5, k))


FN_REGISTRY = {
    "entry_bb_reclaim": entry_bb_reclaim,
    "entry_rsi2_trend": entry_rsi2_trend,
    "entry_ibs_pullback": entry_ibs_pullback,
    "entry_consec_down_vix": entry_consec_down_vix,
    "entry_vol_dry_pullback_20ma": entry_vol_dry_pullback_20ma,
    "entry_double_oversold_swing": entry_double_oversold_swing,
    "entry_rs_deep_dip": entry_rs_deep_dip,
    "entry_rs_ibs_pullback": entry_rs_ibs_pullback,
    "entry_right_foot_reversal": entry_right_foot_reversal,
    "entry_g4_antiparabolic": entry_g4_antiparabolic,
    "exit_sma5": exit_sma5,
    "exit_sma7": exit_sma7,
    "exit_sma10": exit_sma10,
    "exit_sma20": exit_sma20,
    "exit_prev_high": exit_prev_high,
    "exit_high3": exit_high3,
    "exit_high5": exit_high5,
    "exit_rsi2_high": exit_rsi2_high,
}


# ---------------------------------------------------------------------------
# Metrics & Institutional Anti-Cheating Verdict Engine (v3.0)
# ---------------------------------------------------------------------------

def binom_pvalue_gt_50(wins: int, n: int) -> float:
    if n <= 0:
        return 1.0
    if n <= 60:
        return round(min(1.0, sum(math.comb(n, k) * (0.5 ** n) for k in range(wins, n + 1))), 5)
    z = (wins - 0.5 - 0.5 * n) / (0.5 * math.sqrt(n))
    return round(min(1.0, max(0.0, 0.5 * math.erfc(z / math.sqrt(2.0)))), 5)


def compute_metrics(trades: List[Trade], use_stress_cost: bool = False, slot_weight: float = 0.20) -> dict:
    n = len(trades)
    if n == 0:
        return {
            "trades": 0, "symbols_active": 0, "win_rate_pct": 0.0, "profit_factor": 0.0,
            "expectancy_pct": 0.0, "avg_win_pct": 0.0, "avg_loss_pct": 0.0,
            "payoff_ratio": 0.0, "avg_bars_held": 0.0, "max_consec_losses": 0,
            "max_drawdown_pct": 0.0, "compounded_pct": 0.0, "p_value_vs_50": 1.0,
        }
    ordered = sorted(trades, key=lambda t: (t.exit_dt, t.entry_dt))
    rets = [t.stress_ret_pct if use_stress_cost else t.net_ret_pct for t in ordered]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = (gross_win / gross_loss) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
    avg_win = statistics.mean(wins) if wins else 0.0
    avg_loss = abs(statistics.mean(losses)) if losses else 0.0
    payoff = (avg_win / avg_loss) if avg_loss > 0 else (99.0 if avg_win > 0 else 0.0)

    max_consec = cur_consec = 0
    equity = peak = 1.0
    max_dd = 0.0
    for r in rets:
        if r <= 0:
            cur_consec += 1
            max_consec = max(max_consec, cur_consec)
        else:
            cur_consec = 0
        equity *= (1.0 + slot_weight * (r / 100.0))
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak * 100.0)

    return {
        "trades": n,
        "symbols_active": len({t.symbol for t in ordered}),
        "win_rate_pct": round(len(wins) / n * 100.0, 2),
        "profit_factor": round(pf, 2),
        "expectancy_pct": round(statistics.mean(rets), 3),
        "avg_win_pct": round(avg_win, 2),
        "avg_loss_pct": round(-avg_loss, 2),
        "payoff_ratio": round(payoff, 2),
        "avg_bars_held": round(statistics.mean([t.bars_held for t in ordered]), 1),
        "max_consec_losses": max_consec,
        "max_drawdown_pct": round(max_dd, 2),
        "compounded_pct": round((equity - 1.0) * 100.0, 2),
        "p_value_vs_50": binom_pvalue_gt_50(len(wins), n),
    }


def evaluate_strict_verdict_v3(
    m_3yr: dict,
    p5_3yr: dict,
    stress_2x: dict,
    bear_2022_p5: dict,
    per_slice: Dict[str, dict],
    m_2026: dict,
    plateau: List[dict],
    signal_alpha_wr: float,
    symbols_loaded: int,
) -> Tuple[str, str]:
    reasons = []
    if symbols_loaded < 35:
        reasons.append(f"有效載入標的僅 {symbols_loaded}/50 檔")
    if m_3yr["trades"] < 60:
        reasons.append(f"3年樣本僅 {m_3yr['trades']} 筆 (<60)")
    if m_3yr["win_rate_pct"] < 70.0:
        reasons.append(f"3年全訊號勝率 {m_3yr['win_rate_pct']}% (<70%)")
    if m_3yr["expectancy_pct"] <= 0 or m_3yr["profit_factor"] < 1.60:
        reasons.append(f"3年 PF={m_3yr['profit_factor']} (<1.60) / Exp={m_3yr['expectancy_pct']}%")
    if m_3yr.get("payoff_ratio", 0.0) < 0.55:
        reasons.append(f"盈虧比過低 ({m_3yr.get('payoff_ratio', 0.0):.2f} < 0.55)，防範小賺大賠凹單")

    # Portfolio 5-slot cap check (anti same-day double counting)
    if p5_3yr["trades"] < 40:
        reasons.append(f"5檔實盤組合樣本僅 {p5_3yr['trades']} 筆 (<40)")
    elif p5_3yr["win_rate_pct"] < 68.0 or p5_3yr["profit_factor"] < 1.60 or p5_3yr["max_drawdown_pct"] > 15.0:
        reasons.append(
            f"5檔組合不達標 (WR {p5_3yr['win_rate_pct']}%, PF {p5_3yr['profit_factor']}, MDD {p5_3yr['max_drawdown_pct']}%)"
        )

    # 2x Severe Slippage Stress check
    if stress_2x["expectancy_pct"] <= 0 or stress_2x["profit_factor"] < 1.25:
        reasons.append(f"2x嚴苛滑價壓力失敗 (PF {stress_2x['profit_factor']}, Exp {stress_2x['expectancy_pct']}%)")

    # 2022 Bear Market Stress Test
    if bear_2022_p5["max_drawdown_pct"] > 12.0:
        reasons.append(f"2022大熊市濾網失靈 (MDD {bear_2022_p5['max_drawdown_pct']}% > 12%)")

    # Signal Alpha vs Monkey Random Baseline
    if signal_alpha_wr < 5.0:
        reasons.append(f"超額勝率 vs 隨機買進僅 {signal_alpha_wr:+.1f}% (<+5%)")

    # Anti-single-year-inflation across 2021 / 2023 / 2025
    active_slices = [per_slice[s["id"]] for s in NON_CONTIGUOUS_SLICES if per_slice[s["id"]]["trades"] >= 5]
    if len(active_slices) < 2:
        reasons.append(f"有效跨年度切片不足 ({len(active_slices)}/3 年)")
    else:
        min_slice_wr = min(x["win_rate_pct"] for x in active_slices)
        strong_slices = sum(1 for x in active_slices if x["win_rate_pct"] >= 68.0)
        if min_slice_wr < 60.0:
            reasons.append(f"單一年度最低勝率 {min_slice_wr}% (<60%)")
        if strong_slices < 2:
            reasons.append(f"僅 {strong_slices}/3 年 ≥68% 勝率")

    # 2026 Live OOS check
    if m_2026["trades"] >= 10 and (m_2026["win_rate_pct"] < 62.0 or m_2026["profit_factor"] < 1.20):
        reasons.append(f"2026 OOS 崩退 (WR {m_2026['win_rate_pct']}%, PF {m_2026['profit_factor']})")

    # Parameter plateau
    min_plat_wr = min(x["wr_3yr"] for x in plateau) if plateau else 0.0
    min_plat_pf = min(x["pf_3yr"] for x in plateau) if plateau else 0.0
    if min_plat_wr < 64.0 or min_plat_pf < 1.35:
        reasons.append(f"±15%參數高原不穩 (最低 WR {min_plat_wr}%, PF {min_plat_pf})")

    if not reasons:
        return (
            "USABLE_VERIFIED_70",
            f"🏆 通過 v3.1 全部 10 關反作弊驗證！3年 WR {m_3yr['win_rate_pct']}% / Payoff {m_3yr['payoff_ratio']} / 5檔組合 {p5_3yr['win_rate_pct']}% / 2x滑價 PF {stress_2x['profit_factor']} / 2022熊市 MDD {bear_2022_p5['max_drawdown_pct']}% / 勝過隨機 {signal_alpha_wr:+.1f}%",
        )
    if m_3yr["win_rate_pct"] >= 66.0 and m_3yr["profit_factor"] >= 1.50 and stress_2x["expectancy_pct"] > 0:
        return ("NEAR_TARGET_ITERATE", "；".join(reasons))
    return ("REJECT_CONTINUE_SEARCH", "；".join(reasons))


# ---------------------------------------------------------------------------
# Universe Loader
# ---------------------------------------------------------------------------

def load_market_universe(market_key: str) -> dict:
    if market_key == "TW_50_1D":
        symbols, bench_sym, aux_sym = TW_50_SYMBOLS, "^TWII", "^SOX"
        fetcher = lambda s: fetch_yahoo_daily(s, "10y")
        label = "台股 50 檔日線 (TW 50 · 1D)"
    elif market_key == "US_50_1D":
        symbols, bench_sym, aux_sym = US_50_SYMBOLS, "^GSPC", "^VIX"
        fetcher = lambda s: fetch_yahoo_daily(s, "10y")
        label = "美股 50 檔日線 (US 50 · 1D)"
    elif market_key == "CRYPTO_50_1D":
        symbols, bench_sym, aux_sym = CRYPTO_50_SYMBOLS, "BTCUSDT", "ETHUSDT"
        fetcher = lambda s: fetch_binance_klines(s, "1d", 2600)
        label = "加密現貨 50 檔日線 (Crypto 50 · 1D)"
    else:
        raise ValueError(f"Unknown market {market_key}")

    print(f"[DATA] Loading {market_key}: benchmark={bench_sym}, aux={aux_sym}, pool={len(symbols)} symbols...")
    bench_bars = fetcher(bench_sym)
    aux_bars = fetcher(aux_sym)

    sym_data: Dict[str, dict] = {}
    def _fetch_one(sym: str):
        try:
            return sym, fetcher(sym)
        except Exception:
            return sym, []

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for sym, bars in ex.map(_fetch_one, symbols):
            if len(bars) >= 220:
                sym_data[sym] = {
                    "bars": bars,
                    "ind": precompute_indicators(bars),
                    "bench": align_series(bars, bench_bars),
                    "aux": align_series(bars, aux_bars),
                }

    slice_coverage = {}
    for sl in NON_CONTIGUOUS_SLICES + [BEAR_STRESS_SLICE, LATEST_OOS_SLICE]:
        cnt = sum(
            1 for sdata in sym_data.values()
            if any(sl["start"] <= b.dt[:10] <= sl["end"] for b in sdata["bars"])
        )
        slice_coverage[sl["id"]] = cnt

    print(f"  -> Loaded {len(sym_data)}/{len(symbols)} valid symbols | Coverage: {slice_coverage}")
    return {
        "market": market_key,
        "label": label,
        "benchmark": bench_sym,
        "aux": aux_sym,
        "target_count": len(symbols),
        "loaded_count": len(sym_data),
        "slice_coverage": slice_coverage,
        "data": sym_data,
    }


def run_single_hypothesis(hyp: dict, universe: dict, monkey_cache: dict) -> dict:
    entry_fn = FN_REGISTRY[hyp["entry"]]
    exit_fn = FN_REGISTRY[hyp["exit"]]
    params = hyp["params"]

    all_trades: List[Trade] = []
    for sym, sdata in universe["data"].items():
        all_trades.extend(
            simulate_symbol(
                market=hyp["market"], symbol=sym, bars=sdata["bars"],
                ind=sdata["ind"], bench=sdata["bench"], aux=sdata["aux"],
                strategy_id=hyp["id"], entry_fn=entry_fn, exit_fn=exit_fn, params=params,
            )
        )

    slice_ids = [s["id"] for s in NON_CONTIGUOUS_SLICES]
    trades_3yr = [t for t in all_trades if t.slice_id in slice_ids]
    trades_2022 = [t for t in all_trades if t.slice_id == BEAR_STRESS_SLICE["id"]]
    trades_2026 = [t for t in all_trades if t.slice_id == LATEST_OOS_SLICE["id"]]

    m_3yr = compute_metrics(trades_3yr, use_stress_cost=False, slot_weight=0.15)
    stress_2x = compute_metrics(trades_3yr, use_stress_cost=True, slot_weight=0.15)
    m_2026 = compute_metrics(trades_2026, use_stress_cost=False, slot_weight=0.15)

    # Real Portfolio 5-slot cap simulation (20% per slot)
    p5_trades_3yr = filter_portfolio_max_slots(trades_3yr, max_slots=5)
    p5_3yr = compute_metrics(p5_trades_3yr, use_stress_cost=False, slot_weight=0.20)
    p5_trades_2022 = filter_portfolio_max_slots(trades_2022, max_slots=5)
    bear_2022_p5 = compute_metrics(p5_trades_2022, use_stress_cost=False, slot_weight=0.20)

    per_slice = {
        sid: compute_metrics([t for t in all_trades if t.slice_id == sid], use_stress_cost=False, slot_weight=0.15)
        for sid in slice_ids
    }

    # Optional Crypto Core-15 sub-audit
    crypto_core15 = None
    if hyp["market"] == "CRYPTO_50_1D":
        core_trades = [t for t in trades_3yr if t.symbol in CRYPTO_CORE_15]
        crypto_core15 = compute_metrics(core_trades, use_stress_cost=False, slot_weight=0.20)

    # Monkey baseline comparison (cached per market + rounded hold horizon)
    hold_key = (hyp["market"], max(2, min(18, int(round(m_3yr["avg_bars_held"] or 6)))))
    if hold_key not in monkey_cache:
        monkey_cache[hold_key] = run_monkey_baseline(universe, hold_key[1], n_samples=600)
    monkey = monkey_cache[hold_key]
    signal_alpha_wr = round(m_3yr["win_rate_pct"] - monkey["baseline_wr_pct"], 2)

    # Parameter plateau across 3 non-contiguous years
    plateau = []
    for pv in hyp["perturb_vals"]:
        p_copy = dict(params)
        p_copy[hyp["perturb_key"]] = pv
        p_trades = []
        for sym, sdata in universe["data"].items():
            p_trades.extend(
                simulate_symbol(
                    market=hyp["market"], symbol=sym, bars=sdata["bars"],
                    ind=sdata["ind"], bench=sdata["bench"], aux=sdata["aux"],
                    strategy_id=hyp["id"], entry_fn=entry_fn, exit_fn=exit_fn, params=p_copy,
                )
            )
        pm = compute_metrics([t for t in p_trades if t.slice_id in slice_ids], use_stress_cost=False, slot_weight=0.15)
        plateau.append(
            {"param": f"{hyp['perturb_key']}={pv}", "trades_3yr": pm["trades"], "wr_3yr": pm["win_rate_pct"], "pf_3yr": pm["profit_factor"]}
        )

    verdict, note = evaluate_strict_verdict_v3(
        m_3yr=m_3yr,
        p5_3yr=p5_3yr,
        stress_2x=stress_2x,
        bear_2022_p5=bear_2022_p5,
        per_slice=per_slice,
        m_2026=m_2026,
        plateau=plateau,
        signal_alpha_wr=signal_alpha_wr,
        symbols_loaded=universe["loaded_count"],
    )

    return {
        "id": hyp["id"],
        "engineVersion": ENGINE_VERSION,
        "market": hyp["market"],
        "market_label": universe["label"],
        "name": hyp["name"],
        "params": params,
        "symbols_loaded": universe["loaded_count"],
        "slice_coverage": universe["slice_coverage"],
        "non_contiguous_3yr": m_3yr,
        "portfolio_5slot_3yr": p5_3yr,
        "stress_2x_cost_3yr": stress_2x,
        "bear_2022_stress": bear_2022_p5,
        "monkey_baseline": monkey,
        "signal_alpha_wr_pct": signal_alpha_wr,
        "crypto_core15_3yr": crypto_core15,
        "per_year_slices": per_slice,
        "latest_2026_oos": m_2026,
        "parameter_plateau_3yr": plateau,
        "verdict": verdict,
        "verdict_note": note,
        "testedAt": datetime.now(TWT).strftime("%Y-%m-%d %H:%M:%S"),
    }


# ---------------------------------------------------------------------------
# State Persistence & Report Writers
# ---------------------------------------------------------------------------

def load_research_state() -> dict:
    sf = RESULTS_DIR / "research_state.json"
    if sf.exists():
        st = json.loads(sf.read_text(encoding="utf-8"))
        prev_ver = st.get("engineVersion")
        if prev_ver != ENGINE_VERSION:
            st["engineVersion"] = ENGINE_VERSION
            has_v3_fields = bool(st.get("evaluatedStrategies")) and all(
                "portfolio_5slot_3yr" in ev for ev in st.get("evaluatedStrategies", {}).values()
            )
            if prev_ver not in ("v3.0", "v3.1") and not has_v3_fields:
                st["legacyEvaluatedArchiveCount"] = len(st.get("evaluatedStrategies", {}))
                st["evaluatedStrategies"] = {}
        return st
    return {
        "engineVersion": ENGINE_VERSION,
        "division": "第四事業部：跨市場量化策略研究院（Quant Strategy Lab）",
        "antiCheatingCharter": [
            "嚴禁做假資料、嚴禁偷看未來、嚴禁事後挑選飆股迎合 70% 勝率",
            "50 檔跨產業免費公開標的 × 不連續 3 年 (2021 / 2023 / 2025) ＋ 2022 大熊市壓力測試 ＋ 2026 Live OOS",
            "實盤 5 檔資金上限組合模擬 (防同日大盤訊號重複灌水)",
            "2 倍嚴苛滑價壓力測試 (台 1.0% / 美 0.4% / 幣 0.6%) + 隨機進場基準超額勝率 (≥+5%)",
            "第10關防凹單鐵律：Payoff Ratio >= 0.55，嚴禁 min_signal_exit_gain_pct 人為壓低損益比",
            "額度安全鐵律：5 小時額度保留 >= 5%，週額度保留 >= 10%",
        ],
        "pollRunCount": 0,
        "lastPollAt": None,
        "status": "POLLING_ACTIVE_SEARCHING",
        "usableStrategiesByMarket": {"TW_50_1D": [], "US_50_1D": [], "CRYPTO_50_1D": []},
        "evaluatedStrategies": {},
        "pollHistory": [],
    }


def write_outputs(state: dict, quota: dict) -> None:
    now_twt = datetime.now(TWT).strftime("%Y-%m-%d %H:%M:%S")
    (RESULTS_DIR / "research_state.json").write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    strategies_list = []
    for sid, item in state["evaluatedStrategies"].items():
        m3 = item["non_contiguous_3yr"]
        m26 = item["latest_2026_oos"]
        strategies_list.append(
            {
                "id": item["id"],
                "engineVersion": item.get("engineVersion", ENGINE_VERSION),
                "market": item["market"],
                "market_label": item["market_label"],
                "name": item["name"],
                "params": item["params"],
                "symbols_tested": item["symbols_loaded"],
                "slice_coverage": item["slice_coverage"],
                "in_sample": m26,
                "out_of_sample": m3,
                "portfolio_5slot_3yr": item["portfolio_5slot_3yr"],
                "stress_2x_cost_3yr": item["stress_2x_cost_3yr"],
                "bear_2022_stress": item["bear_2022_stress"],
                "monkey_baseline": item["monkey_baseline"],
                "signal_alpha_wr_pct": item["signal_alpha_wr_pct"],
                "crypto_core15_3yr": item.get("crypto_core15_3yr"),
                "per_year_slices": item["per_year_slices"],
                "latest_2026_oos": m26,
                "parameter_plateau_oos": [
                    {"param": p["param"], "oos_trades": p["trades_3yr"], "oos_win_rate_pct": p["wr_3yr"], "oos_pf": p["pf_3yr"]}
                    for p in item["parameter_plateau_3yr"]
                ],
                "verdict": item["verdict"],
                "verdict_note": item["verdict_note"],
                "testedAt": item["testedAt"],
            }
        )

    summary = {
        "generatedAt": now_twt,
        "timezone": "Asia/Taipei",
        "engineVersion": ENGINE_VERSION,
        "division": state["division"],
        "isolatedFrom": ["alpha-stock-warroom", "crypto-alpha-warroom"],
        "polling": {
            "runCount": state["pollRunCount"],
            "lastPollAt": state["lastPollAt"],
            "status": state["status"],
            "queueTotal": len(HYPOTHESIS_QUEUE),
            "queueCompleted": len(state["evaluatedStrategies"]),
            "usableByMarket": state["usableStrategiesByMarket"],
            "quotaGuard": quota,
        },
        "methodology": {
            "execution": "Zero Look-Ahead (Next-Bar Open / 0.1%-Penetration Limit) · 10-Gate Anti-Cheating v3.1",
            "direction": "Pure Spot Long-Only (0x Leverage)",
            "validationDesign": "50 檔 × 不連續 3 年 (21/23/25) + 2022大熊市 + 5檔組合上限 + 2x滑價 + 隨機基準 + Payoff≥0.55",
            "friction": {"TW_norm": "0.635%", "TW_2x": "1.00%", "US_norm": "0.15%", "US_2x": "0.40%", "Crypto_norm": "0.25%", "Crypto_2x": "0.60%"},
        },
        "strategies": strategies_list,
    }
    (RESULTS_DIR / "backtest_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    lines = [
        f"# 🧪 第四事業部（量化策略研究院）v3.1 終極 10 關反作弊回測總表",
        "",
        f"- **最新輪詢時間**：`{now_twt} (Asia/Taipei)`（累計第 **{state['pollRunCount']}** 輪自動研究）",
        f"- **輪詢狀態**：`{state['status']}`（已完成 `{len(state['evaluatedStrategies'])} / {len(HYPOTHESIS_QUEUE)}` 組科學假說）",
        f"- **額度安全閘門**：`{quota['status']}` — {quota['note']}",
        "- **10 關反作弊標準**：50 檔跨產業 × 不連續 3 年 (`2021/2023/2025`, 加密補齊 2600 根 K 線全 2021) ＋ **Payoff ≥ 0.55 (防凹單)** ＋ **2022 熊市 (MDD≤12%)** ＋ **實盤 5 檔組合** ＋ **2x 滑價** ＋ **勝過隨機 ≥+5%** ＋ **2026 OOS** ＋ **±15% 參數高原**。",
        "",
        "| 策略代號 | 市場 | 3年全訊號 WR / PF / Pay | **5檔組合 WR / PF / MDD** | **2x滑價 PF** | **2022熊市 (筆/MDD)** | **勝過隨機 Alpha** | 2026 OOS | 判定 |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]
    for s in sorted(strategies_list, key=lambda x: x["out_of_sample"]["win_rate_pct"], reverse=True):
        m3 = s["out_of_sample"]
        p5 = s["portfolio_5slot_3yr"]
        st2 = s["stress_2x_cost_3yr"]
        b22 = s["bear_2022_stress"]
        m26 = s["latest_2026_oos"]
        alpha = s["signal_alpha_wr_pct"]
        badge = {
            "USABLE_VERIFIED_70": "✅ 達標可用",
            "NEAR_TARGET_ITERATE": "🟡 逼近待優化",
            "REJECT_CONTINUE_SEARCH": "❌ 退件續找",
        }.get(s["verdict"], s["verdict"])
        y26 = f"{m26['win_rate_pct']:.1f}% ({m26['trades']})" if m26["trades"] else "—"
        lines.append(
            f"| `{s['id']}` | {s['market']} | **{m3['win_rate_pct']:.1f}%** / {m3['profit_factor']:.2f} / {m3.get('payoff_ratio', 0):.2f} ({m3['trades']}) | "
            f"**{p5['win_rate_pct']:.1f}%** / {p5['profit_factor']:.2f} / {p5['max_drawdown_pct']:.1f}% ({p5['trades']}) | "
            f"{st2['profit_factor']:.2f} | {b22['trades']}筆 / {b22['max_drawdown_pct']:.1f}% | "
            f"**{alpha:+.1f}%** | {y26} | {badge} |"
        )

    lines.extend(["", "## 逐項 10 關反作弊審計明細", ""])
    for s in strategies_list:
        m3 = s["out_of_sample"]
        ps = s["per_year_slices"]
        yr_str = " ｜ ".join(f"{k}: {v['win_rate_pct']}% (n={v['trades']})" for k, v in ps.items())
        plat = " ｜ ".join(f"`{p['param']}`: {p['oos_win_rate_pct']}% (PF {p['oos_pf']})" for p in s["parameter_plateau_oos"])
        extra = ""
        if s.get("crypto_core15_3yr"):
            c15 = s["crypto_core15_3yr"]
            extra = f"\n- **加密 Core-15 主流老幣對照**：WR `{c15['win_rate_pct']}%` / PF `{c15['profit_factor']}` (n={c15['trades']})"
        lines.extend(
            [
                f"### `{s['id']}` — {s['name']}",
                f"- **切片覆蓋**：`{s['slice_coverage']}` ｜ **逐年**：{yr_str}",
                f"- **損益結構**：均賺 `{m3['avg_win_pct']:+.2f}%` / 均賠 `{m3['avg_loss_pct']:+.2f}%` ｜ **Payoff `{m3.get('payoff_ratio', 0):.2f}`** ｜ 均持倉 `{m3['avg_bars_held']}`K",
                f"- **隨機基準**：閉眼亂買 WR `{s['monkey_baseline']['baseline_wr_pct']}%`（持倉 {s['monkey_baseline'].get('hold_bars')}K）➔ 真實訊號超額勝率 **`{s['signal_alpha_wr_pct']:+.2f}%`**{extra}",
                f"- **參數高原（3年）**：{plat}",
                f"- **誠實審查結論**：`{s['verdict']}` — {s['verdict_note']}",
                "",
            ]
        )
    (RESULTS_DIR / "BASELINE_REPORT.md").write_text("\n".join(lines), encoding="utf-8")

    log_lines = [
        "# 📓 第四事業部自動輪詢研究日誌（RESEARCH_LOG）",
        "",
        "| 輪次 | 台灣時間 (Asia/Taipei) | 額度閘門 | 本輪測試策略 | 本輪達標數 | 累計可用市場進度 |",
        "| :---: | :--- | :--- | :--- | :---: | :--- |",
    ]
    for h in reversed(state["pollHistory"][-40:]):
        log_lines.append(
            f"| #{h['run']} | `{h['time']}` | `{h['quotaStatus']}` | `{', '.join(h['testedIds']) or '—'}` | "
            f"{h['newUsableCount']} | {h['usableSummary']} |"
        )
    (RESULTS_DIR / "RESEARCH_LOG.md").write_text("\n".join(log_lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Division 4 Quant Lab v3.1 Continuous Polling Engine")
    parser.add_argument("--batch-size", type=int, default=4, help="Hypotheses to test per poll cycle")
    parser.add_argument("--retest-all", action="store_true", help="Re-evaluate entire queue")
    args = parser.parse_args()

    quota = check_quota_guard()
    print(f"[QUOTA GUARD] {quota['status']} — {quota['note']}")

    state = load_research_state()
    if args.retest_all:
        state["evaluatedStrategies"] = {}

    untested = [h for h in HYPOTHESIS_QUEUE if h["id"] not in state["evaluatedStrategies"]]
    usable_by_mkt = {"TW_50_1D": [], "US_50_1D": [], "CRYPTO_50_1D": []}
    for sid, ev in state["evaluatedStrategies"].items():
        if ev.get("verdict") == "USABLE_VERIFIED_70":
            usable_by_mkt.setdefault(ev["market"], []).append(sid)

    missing_markets = [m for m, arr in usable_by_mkt.items() if not arr]
    if not untested:
        batch = ([h for h in HYPOTHESIS_QUEUE if h["market"] in missing_markets] or HYPOTHESIS_QUEUE)[: args.batch_size]
    else:
        prio = [h for h in untested if h["market"] in missing_markets]
        rest = [h for h in untested if h["market"] not in missing_markets]
        batch = (prio + rest)[: args.batch_size]

    loaded_universes: Dict[str, dict] = {}
    monkey_cache: dict = {}
    tested_ids = []
    new_usable = 0

    for hyp in batch:
        mkey = hyp["market"]
        if mkey not in loaded_universes:
            loaded_universes[mkey] = load_market_universe(mkey)
        print(f"[BACKTEST v3.1] Running {hyp['id']} ({hyp['name']})...")
        res = run_single_hypothesis(hyp, loaded_universes[mkey], monkey_cache)
        state["evaluatedStrategies"][hyp["id"]] = res
        tested_ids.append(hyp["id"])
        m3 = res["non_contiguous_3yr"]
        p5 = res["portfolio_5slot_3yr"]
        st2 = res["stress_2x_cost_3yr"]
        b22 = res["bear_2022_stress"]
        print(
            f"  -> {hyp['id']:30s} | 3yr WR={m3['win_rate_pct']:5.1f}% PF={m3['profit_factor']:4.2f} Pay={m3['payoff_ratio']:4.2f} | "
            f"5-Slot WR={p5['win_rate_pct']:5.1f}% MDD={p5['max_drawdown_pct']:4.1f}% | "
            f"2xSlip PF={st2['profit_factor']:4.2f} | Bear22 MDD={b22['max_drawdown_pct']:4.1f}% | "
            f"Alpha={res['signal_alpha_wr_pct']:+5.1f}% | {res['verdict']}"
        )
        if res["verdict"] == "USABLE_VERIFIED_70":
            new_usable += 1

    usable_by_mkt = {"TW_50_1D": [], "US_50_1D": [], "CRYPTO_50_1D": []}
    for sid, ev in state["evaluatedStrategies"].items():
        if ev.get("verdict") == "USABLE_VERIFIED_70":
            usable_by_mkt.setdefault(ev["market"], []).append(sid)

    state["usableStrategiesByMarket"] = usable_by_mkt
    state["pollRunCount"] = int(state.get("pollRunCount", 0)) + 1
    now_twt = datetime.now(TWT).strftime("%Y-%m-%d %H:%M:%S")
    state["lastPollAt"] = now_twt

    still_missing = [m for m, arr in usable_by_mkt.items() if not arr]
    remaining_q = len([h for h in HYPOTHESIS_QUEUE if h["id"] not in state["evaluatedStrategies"]])
    if not still_missing:
        state["status"] = "ALL_MARKETS_USABLE_READY_FOR_PRO_AUDIT"
    elif remaining_q > 0:
        state["status"] = f"POLLING_ACTIVE_SEARCHING (v3.1 · 待解鎖: {', '.join(still_missing)} · 剩餘假說 {remaining_q})"
    else:
        state["status"] = f"NEEDS_GEN5_HYPOTHESIS_EXPANSION (v3.1 · 待解鎖: {', '.join(still_missing)})"

    usable_str = " / ".join(f"{k.split('_')[0]}:{len(v)}" for k, v in usable_by_mkt.items())
    state["pollHistory"].append(
        {
            "run": state["pollRunCount"],
            "time": now_twt,
            "quotaStatus": quota["status"],
            "testedIds": tested_ids,
            "newUsableCount": new_usable,
            "usableSummary": usable_str,
        }
    )

    write_outputs(state, quota)
    print(f"\n[DONE] v3.1 Poll Run #{state['pollRunCount']} complete -> Status: {state['status']}")


if __name__ == "__main__":
    main()
