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
import hashlib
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
    UNIVERSE_TIER_CONFIG,
    NON_CONTIGUOUS_SLICES,
    BEAR_STRESS_SLICE,
    LATEST_OOS_SLICE,
    BRIDGE_2024_SLICE,
    HIST_PRE2021_SLICE,
)

CACHE_DIR = ROOT / "results" / "cache_v2"
RESULTS_DIR = ROOT / "results"
TWT = timezone(timedelta(hours=8))

CACHE_DIR.mkdir(parents=True, exist_ok=True)
RESULTS_DIR.mkdir(parents=True, exist_ok=True)

RESERVE_5H_PCT = 5.0
RESERVE_WEEKLY_PCT = 10.0
ENGINE_VERSION = "v3.3"
LIMIT_PENETRATION_MULT = 0.997  # Strict 0.3% penetration below resting limit price
CRYPTO_CORE_14 = CRYPTO_CORE_15 - {"PAXGUSDT"}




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
        "sma120": calc_sma(closes, 120),
        "sma200": calc_sma(closes, 200),
        "sma300": calc_sma(closes, 300),
        "sma1200": calc_sma(closes, 1200),
        "vol_sma20": calc_sma(vols, 20),
        "rsi2": calc_rsi_wilder(closes, 2),
        "rsi5": calc_rsi_wilder(closes, 5),
        "rsi14": calc_rsi_wilder(closes, 14),
        "atr14": calc_atr(bars, 14),
        "ibs": ibs,
        "ret60d": ret60d,
    }


def align_series(
    bars: List[Bar],
    ref_bars: List[Bar],
    vol_floor: float = 0.3,
) -> List[Dict[str, Optional[float]]]:
    empty_row = {
        "close": None, "sma20": None, "sma50": None, "sma120": None, "sma200": None,
        "sma300": None, "sma1200": None, "ret1d": None, "ret3": None,
        "z3": None, "ret6": None, "z6": None, "ret60d": None,
    }
    if not ref_bars:
        return [dict(empty_row) for _ in bars]
    r_ind = precompute_indicators(ref_bars)
    nr = len(ref_bars)
    # PRO Audit #5 Gate 0: compute 3-bar/6-bar return & RMS vol-normalized z3/z6 strictly on
    # ref_bars' NATIVE bars BEFORE cross-market timestamp alignment (eliminates
    # holiday/gap span distortion, zero-return dilution, and cross-symbol inconsistencies).
    r_dret = [
        ((ref_bars[k].close / ref_bars[k - 1].close - 1.0) * 100.0)
        if k >= 1 and ref_bars[k - 1].close > 0
        else None
        for k in range(nr)
    ]
    r_ret3: List[Optional[float]] = [None] * nr
    r_z3: List[Optional[float]] = [None] * nr
    r_ret6: List[Optional[float]] = [None] * nr
    r_z6: List[Optional[float]] = [None] * nr
    sq3 = math.sqrt(3.0)
    sq6 = math.sqrt(6.0)
    for k in range(3, nr):
        if ref_bars[k - 3].close > 0:
            r_ret3[k] = (ref_bars[k].close / ref_bars[k - 3].close - 1.0) * 100.0
        if k >= 25 and r_ret3[k] is not None:
            w = [x for x in r_dret[k - 19 : k + 1] if x is not None]
            if len(w) >= 15:
                vol = max(vol_floor, (sum(x * x for x in w) / len(w)) ** 0.5)
                r_z3[k] = r_ret3[k] / (vol * sq3)
        if k >= 6 and ref_bars[k - 6].close > 0:
            r_ret6[k] = (ref_bars[k].close / ref_bars[k - 6].close - 1.0) * 100.0
            if k >= 120:
                w6 = [x for x in r_dret[k - 119 : k + 1] if x is not None]
                if len(w6) >= 90:
                    vol6 = max(vol_floor, (sum(x * x for x in w6) / len(w6)) ** 0.5)
                    r_z6[k] = r_ret6[k] / (vol6 * sq6)

    out: List[Dict[str, Optional[float]]] = []
    j = 0
    for b in bars:
        while j + 1 < nr and ref_bars[j + 1].ts <= b.ts:
            j += 1
        if j < nr and ref_bars[j].ts <= b.ts:
            ret1d = r_dret[j] if r_dret[j] is not None else 0.0
            out.append(
                {
                    "close": ref_bars[j].close,
                    "sma20": r_ind["sma20"][j],
                    "sma50": r_ind["sma50"][j],
                    "sma120": r_ind["sma120"][j],
                    "sma200": r_ind["sma200"][j],
                    "sma300": r_ind["sma300"][j],
                    "sma1200": r_ind["sma1200"][j],
                    "ret1d": ret1d,
                    "ret3": r_ret3[j],
                    "z3": r_z3[j],
                    "ret6": r_ret6[j],
                    "z6": r_z6[j],
                    "ret60d": r_ind["ret60d"][j],
                }
            )
        else:
            out.append(dict(empty_row))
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
    if BRIDGE_2024_SLICE["start"] <= d <= BRIDGE_2024_SLICE["end"]:
        return BRIDGE_2024_SLICE["id"]
    if HIST_PRE2021_SLICE["start"] <= d <= HIST_PRE2021_SLICE["end"]:
        return HIST_PRE2021_SLICE["id"]
    return "OTHER"


def round_tw_tick_down(price: float) -> float:
    """Floor resting limit bid to valid Taiwan Stock Exchange (TWSE) price tick."""
    if price <= 0:
        return price
    if price < 10.0:
        tick = 0.01
    elif price < 50.0:
        tick = 0.05
    elif price < 100.0:
        tick = 0.10
    elif price < 500.0:
        tick = 0.50
    elif price < 1000.0:
        tick = 1.00
    else:
        tick = 5.00
    return round(math.floor(price / tick) * tick, 4)


def round_trip_costs_pct(market: str, symbol: str) -> Tuple[float, float]:
    """Return (normal_cost_pct, stress_2x_cost_pct)."""
    if market == "TW_50_1D":
        return (0.435, 0.700) if symbol.startswith("00") else (0.635, 1.000)
    if market == "US_50_1D":
        return (0.150, 0.400)
    return (0.250, 0.600)


def _execute_causal_trade(
    market: str,
    symbol: str,
    bars: List[Bar],
    ind: Dict[str, List[Optional[float]]],
    strategy_id: str,
    exit_fn: Callable,
    params: dict,
    i: int,
    sl_id: str,
) -> Optional[Tuple[Trade, int]]:
    """
    Strictly causal single-trade execution triggered at bar[i] close for bar[i+1].
    - Limit orders require strict 0.3% penetration below resting limit (LIMIT_PENETRATION_MULT),
      TWSE tick rounding on TW_50_1D, and same_bar_exit_allowed = False.
    - min_signal_exit_gain_pct is permanently banned in v3.2 (never hold losers on signal exit).
    """
    n = len(bars)
    entry_idx = i + 1
    if entry_idx >= n - 1:
        return None
    entry_bar = bars[entry_idx]
    norm_cost, stress_cost = round_trip_costs_pct(market, symbol)
    stop_loss_pct = params.get("stop_loss_pct", 7.0)
    stop_atr_mult = params.get("stop_atr_mult")
    limit_dip_atr = params.get("limit_dip_atr", 0.0)
    take_profit_pct = params.get("take_profit_pct")
    max_hold = params["max_hold"]
    min_hold = params.get("min_hold", 0)

    def _tw_locked_down_open(idx: int) -> bool:
        if market != "TW_50_1D" or idx < 1:
            return False
        pc = bars[idx - 1].close
        bk = bars[idx]
        return pc > 0 and bk.open <= pc * 0.905 and bk.high <= pc * 0.910

    def _tw_locked_down_close(idx: int) -> bool:
        if market != "TW_50_1D" or idx < 1:
            return False
        pc = bars[idx - 1].close
        bk = bars[idx]
        return pc > 0 and bk.close <= pc * 0.905 and bk.close <= bk.low * 1.005

    def _tw_defer_exit(start_idx_defer: int) -> int:
        m = min(n - 1, start_idx_defer)
        while m < n - 1 and _tw_locked_down_open(m):
            m += 1
        return m

    # TWSE +10% limit-up lockup: cannot buy at open if locked limit-up all day
    if market == "TW_50_1D" and bars[i].close > 0:
        if entry_bar.open >= bars[i].close * 1.095 and entry_bar.low >= bars[i].close * 1.090:
            return None

    atr_i = ind["atr14"][i]
    if limit_dip_atr > 0:
        if atr_i is None or atr_i <= 0:
            return None
        lim = bars[i].close - limit_dip_atr * atr_i
        if market == "TW_50_1D":
            lim = round_tw_tick_down(lim)
        if lim <= 0 or entry_bar.low > lim * LIMIT_PENETRATION_MULT:
            return None
        entry_price = min(entry_bar.open, lim)
        same_bar_exit_allowed = False
    else:
        entry_price = entry_bar.open
        same_bar_exit_allowed = True

    if entry_price <= 0:
        return None

    if stop_atr_mult is not None and atr_i is not None:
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
            if _tw_locked_down_open(k):
                m = _tw_defer_exit(k + 1)
                exit_idx, exit_price, exit_reason = m, bars[m].open, "STOP_LIMIT_LOCKED"
            else:
                exit_idx, exit_price, exit_reason = k, b.open, "STOP_GAP"
            break
        if b.low <= stop_price:
            if _tw_locked_down_close(k):
                m = _tw_defer_exit(k + 1)
                exit_idx, exit_price, exit_reason = m, bars[m].open, "STOP_LIMIT_LOCKED"
            else:
                exit_idx, exit_price, exit_reason = k, stop_price, "STOP_LOSS"
            break
        if k > entry_idx or same_bar_exit_allowed:
            if tp_price is not None and b.high >= tp_price:
                exit_idx = k
                exit_price = max(b.open, tp_price) if b.open >= tp_price else tp_price
                exit_reason = "TAKE_PROFIT"
                break
            if (k - entry_idx) >= min_hold and exit_fn(k, bars, ind, params) and (k + 1) < n:
                m = _tw_defer_exit(k + 1)
                exit_idx, exit_price = m, bars[m].open
                exit_reason = "SIGNAL_LIMIT_LOCKED" if m != (k + 1) else "SIGNAL_EXIT"
                break

    if exit_idx is None:
        m = _tw_defer_exit(min(n - 1, entry_idx + max_hold))
        exit_idx = m
        exit_price = bars[m].open
        exit_reason = "TIME_LIMIT_LOCKED" if m != min(n - 1, entry_idx + max_hold) else "TIME_STOP"

    gross_ret = (exit_price - entry_price) / entry_price * 100.0
    rank_score = compute_causal_rank_score(i, bars, ind, params)
    trade = Trade(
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
    return trade, exit_idx


def compute_causal_rank_score(
    i: int,
    bars: List[Bar],
    ind: Dict[str, List[Optional[float]]],
    params: dict,
) -> float:
    """
    Strictly causal bar[i]-close ranking score (lower score = higher slot priority):
    - 'oversold' (default): RSI2 + 25*IBS (prioritizes deepest dip)
    - 'rs_leader': -ret60d (60-bar trailing return: 60 trading days on 1D, 60 bars = 10 days on 4H; PRO Audit #7 Gate 0 note)
    - 'low_vol': atr14/close (prioritizes calmest low-volatility institutional leaders)
    """
    mode = params.get("rank_mode", "oversold")
    if mode == "rs_leader":
        r60 = ind["ret60d"][i]
        return -(r60 if r60 is not None else 0.0)
    if mode == "low_vol":
        atr = ind["atr14"][i]
        close = bars[i].close
        return (atr / close) if (atr is not None and close > 0) else 1.0
    return (ind["rsi2"][i] if ind["rsi2"][i] is not None else 50.0) + ind["ibs"][i] * 25.0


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
    start_idx = 1205 if market == "CRYPTO_50_4H" else 205
    if n < start_idx + 15:
        return trades
    i = start_idx
    while i < n - 2:
        sl_id = classify_slice(bars[i + 1].dt)
        if sl_id == "OTHER":
            i += 1
            continue
        if entry_fn(i, bars, ind, bench, aux, params):
            res = _execute_causal_trade(market, symbol, bars, ind, strategy_id, exit_fn, params, i, sl_id)
            if res is not None:
                trade, exit_idx = res
                trades.append(trade)
                i = max(exit_idx, i + 1)
                continue
        i += 1
    return trades


# ---------------------------------------------------------------------------
# True Ex-Ante 5-Slot Resting-Order Portfolio + Daily/Intraday-Low MTM MDD
# ---------------------------------------------------------------------------

def collect_ex_ante_signals(
    universe: dict,
    entry_fn: Callable,
    params: dict,
) -> Dict[str, List[Tuple[float, str, int, str]]]:
    """
    Collect all pre-entry resting order signals strictly from bar[i] close for bar[i+1].
    Keyed by full bar timestamp `bars[i+1].dt` (YYYY-MM-DD for 1D, YYYY-MM-DD HH:MM for 4H).
    """
    by_dt: Dict[str, List[Tuple[float, str, int, str]]] = {}
    start_idx = 1205 if universe["market"] == "CRYPTO_50_4H" else 205
    for sym, sdata in universe["data"].items():
        bars = sdata["bars"]
        ind = sdata["ind"]
        bench = sdata["bench"]
        aux = sdata["aux"]
        n = len(bars)
        if n < start_idx + 15:
            continue
        for i in range(start_idx, n - 2):
            sl_id = classify_slice(bars[i + 1].dt)
            if sl_id == "OTHER":
                continue
            if entry_fn(i, bars, ind, bench, aux, params):
                rank_score = compute_causal_rank_score(i, bars, ind, params)
                dkey = bars[i + 1].dt
                by_dt.setdefault(dkey, []).append((round(rank_score, 4), sym, i, sl_id))
    for dkey in by_dt:
        by_dt[dkey].sort(key=lambda x: (x[0], x[1]))
    return by_dt


def simulate_portfolio_ex_ante(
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
) -> dict:
    """
    True Ex-Ante resting-order 5-slot portfolio simulator (v3.3) with:
    - Single-day entry concentration cap (`max_entries_per_day`, default 2)
    - Unfilled limit orders expire at bar close (zero ex-post substitution)
    - Closed trades realize at bar close (zero same-bar cash reuse)
    - Both Close MTM MDD and worst-case Intraday-Low MTM MDD
    - Unique entry days/months & trade_signature for anti-clustering and twin deduplication
    """
    all_dates = [d for d in universe["all_dates"] if classify_slice(d) in allowed_slices]
    if not all_dates:
        m = compute_metrics([], use_stress_cost=use_stress_cost, slot_weight=slot_weight)
        m.update({
            "mtm_mdd_pct": 0.0, "intraday_mdd_pct": 0.0, "closed_mdd_pct": 0.0,
            "orders_placed": 0, "fill_rate_pct": 0.0,
            "unique_entry_days": 0, "unique_entry_months": 0, "trade_signature": "",
        })
        return m

    max_per_day = int(params.get("max_entries_per_day", 2))
    accepted: List[Trade] = []
    active: List[dict] = []  # {sym, trade, cost_pct}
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
        # 1. Pre-open resting order allocation (strictly Ex-Ante + daily concentration cap)
        if d <= end_d and classify_slice(d) in allowed_slices:
            free_slots = max_slots - len(active)
            day_rem = max(0, max_per_day - entries_today.get(day_key, 0))
            order_cap = min(free_slots, day_rem)
            if order_cap > 0 and d in signals_by_date:
                active_syms = {p["sym"] for p in active}
                day_cands = [c for c in signals_by_date[d] if c[1] not in active_syms and c[3] in allowed_slices]
                for rank_score, sym, sig_i, sl_id in day_cands[:order_cap]:
                    orders_placed += 1
                    sdata = universe["data"][sym]
                    res = _execute_causal_trade(
                        market, sym, sdata["bars"], sdata["ind"],
                        strategy_id, exit_fn, params, sig_i, sl_id,
                    )
                    if res is not None:
                        trade, _ = res
                        orders_filled += 1
                        entries_today[day_key] = entries_today.get(day_key, 0) + 1
                        norm_c, stress_c = round_trip_costs_pct(market, sym)
                        active.append({
                            "sym": sym,
                            "trade": trade,
                            "cost_pct": stress_c if use_stress_cost else norm_c,
                        })
                        last_close[sym] = trade.entry_price

        # 2. Bar close realizations + Close MTM & Intraday-Low MTM valuation
        if active:
            # Worst-case intraday low valuation BEFORE bar-end closes
            unr_low_frac = 0.0
            for p in active:
                sym = p["sym"]
                sdata = universe["data"][sym]
                idx = sdata["date_to_idx"].get(d)
                if idx is not None:
                    b_cur = sdata["bars"][idx]
                    l_val = b_cur.low
                else:
                    l_val = last_close.get(sym, p["trade"].entry_price)
                unr_low_pct = (l_val - p["trade"].entry_price) / p["trade"].entry_price * 100.0 - p["cost_pct"]
                unr_low_frac += slot_weight * (unr_low_pct / 100.0)
            intra_eq = realized_eq * max(0.05, 1.0 + unr_low_frac)
            if realized_eq > peak_intra:
                peak_intra = realized_eq
            if intra_eq > peak_intra:
                peak_intra = intra_eq
            idd = (peak_intra - intra_eq) / peak_intra * 100.0
            if idd > intra_mdd:
                intra_mdd = idd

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
                unr_pct = (c_val - p["trade"].entry_price) / p["trade"].entry_price * 100.0 - p["cost_pct"]
                unr_frac += slot_weight * (unr_pct / 100.0)

            mtm_eq = realized_eq * max(0.05, 1.0 + unr_frac)
            if mtm_eq > peak_mtm:
                peak_mtm = mtm_eq
            dd_pct = (peak_mtm - mtm_eq) / peak_mtm * 100.0
            if dd_pct > mtm_mdd:
                mtm_mdd = dd_pct
            if mtm_eq > peak_intra:
                peak_intra = mtm_eq
        else:
            if realized_eq > peak_mtm:
                peak_mtm = realized_eq
            if realized_eq > peak_intra:
                peak_intra = realized_eq
            dd_pct = (peak_mtm - realized_eq) / peak_mtm * 100.0
            if dd_pct > mtm_mdd:
                mtm_mdd = dd_pct

    metrics = compute_metrics(accepted, use_stress_cost=use_stress_cost, slot_weight=slot_weight)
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



# ---------------------------------------------------------------------------
# Monkey / Random Entry Baseline (Verifies True Signal Alpha)
# ---------------------------------------------------------------------------

def run_monkey_baseline(universe: dict, avg_hold: float, n_samples: int = 600) -> dict:
    """
    Sample `n_samples` random entries across the exact same 50-asset pool, same 3 non-contiguous
    years, and same bull benchmark regime (bench > 200MA), holding for `round(avg_hold)` bars.
    """
    rng = random.Random(42)
    hold_bars = max(2, min(24, int(round(avg_hold)) if avg_hold > 0 else 6))
    slice_ids = {s["id"] for s in NON_CONTIGUOUS_SLICES}
    is_4h = universe["market"] == "CRYPTO_50_4H"
    start_idx = 1205 if is_4h else 205
    candidates: List[Tuple[str, int]] = []
    for sym, sdata in universe["data"].items():
        bars = sdata["bars"]
        bench = sdata["bench"]
        n = len(bars)
        for i in range(start_idx, n - hold_bars - 2):
            bi = bench[i]
            is_bull = (
                (bi["close"] is not None and bi["sma1200"] is not None and bi["close"] > bi["sma1200"])
                if is_4h
                else bench_bull(bi)
            )
            if classify_slice(bars[i + 1].dt) in slice_ids and is_bull:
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
    # --- Gen-5: Pre-2026 Blind-Designed Institutional Regimes (Causal Breadth / VIX-Spike Guard / 3-Day Flush) ---
    {
        "id": "CRYPTO50_G5_B40_R20_LIM06_S5",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜BTC強多 × 50幣因果廣度≥40% × 波動上限8% × RSI2<20 × 0.6ATR限價(0.3%貫穿) × 5MA出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_sma5",
        "params": {"strong_bench": True, "min_breadth50": 0.40, "max_ext200": 1.80, "max_atr_pct": 0.08, "min_rs60": -5.0, "rsi2_max": 20.0, "limit_dip_atr": 0.6, "stop_atr_mult": 3.0, "stop_loss_pct": 10.5, "max_hold": 12},
        "perturb_key": "limit_dip_atr",
        "perturb_vals": [0.5, 0.6, 0.7],
    },
    {
        "id": "CRYPTO50_G5_B35_R20_LIM06_S5",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜BTC強多 × 50幣因果廣度≥35% × 波動上限8% × RSI2<20 × 0.6ATR限價 × 5MA出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_sma5",
        "params": {"strong_bench": True, "min_breadth50": 0.35, "max_ext200": 1.80, "max_atr_pct": 0.08, "min_rs60": -5.0, "rsi2_max": 20.0, "limit_dip_atr": 0.6, "stop_atr_mult": 3.0, "stop_loss_pct": 10.5, "max_hold": 12},
        "perturb_key": "rsi2_max",
        "perturb_vals": [17.0, 20.0, 23.0],
    },
    {
        "id": "CRYPTO50_G5_B40_R20_LIM06_PH",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜BTC強多 × 50幣因果廣度≥40% × 波動上限8% × RSI2<20 × 0.6ATR限價 × 過前高出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_prev_high",
        "params": {"strong_bench": True, "min_breadth50": 0.40, "max_ext200": 1.80, "max_atr_pct": 0.08, "min_rs60": -5.0, "rsi2_max": 20.0, "limit_dip_atr": 0.6, "stop_atr_mult": 3.0, "stop_loss_pct": 10.5, "max_hold": 12},
        "perturb_key": "limit_dip_atr",
        "perturb_vals": [0.5, 0.6, 0.7],
    },
    {
        "id": "CRYPTO50_G5_B40_R22_LIM06_S5",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜BTC強多 × 50幣因果廣度≥40% × 波動上限8% × RSI2<22 × 0.6ATR限價 × 5MA出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_sma5",
        "params": {"strong_bench": True, "min_breadth50": 0.40, "max_ext200": 1.80, "max_atr_pct": 0.08, "min_rs60": -5.0, "rsi2_max": 22.0, "limit_dip_atr": 0.6, "stop_atr_mult": 3.0, "stop_loss_pct": 10.5, "max_hold": 12},
        "perturb_key": "rsi2_max",
        "perturb_vals": [19.0, 22.0, 25.0],
    },
    {
        "id": "US50_G5_FLUSH3D_IBS25_B2050_LIM03_S5",
        "market": "US_50_1D",
        "name": "美股50檔｜大盤多頭20>50>200MA × VIX≤24防突波 × 3日急殺≤-4%且IBS<0.25 × 0.3ATR限價 × 5MA出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_sma5",
        "params": {"bench_20_gt_50": True, "bench_50_gt_200": True, "max_vix": 24.0, "max_vix_spike": 1.15, "ret3d_max": -4.0, "ibs_max": 0.25, "limit_dip_atr": 0.3, "stop_loss_pct": 10.0, "max_hold": 14},
        "perturb_key": "ret3d_max",
        "perturb_vals": [-3.5, -4.0, -4.5],
    },
    {
        "id": "US50_G5_FLUSH3D_IBS25_BA50_LIM04_S5",
        "market": "US_50_1D",
        "name": "美股50檔｜大盤站上50/200MA × VIX≤24防突波 × 3日急殺≤-4%且IBS<0.25 × 0.4ATR限價 × 5MA出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_sma5",
        "params": {"bench_above_50": True, "bench_50_gt_200": True, "max_vix": 24.0, "max_vix_spike": 1.15, "ret3d_max": -4.0, "ibs_max": 0.25, "limit_dip_atr": 0.4, "stop_loss_pct": 10.0, "max_hold": 14},
        "perturb_key": "limit_dip_atr",
        "perturb_vals": [0.3, 0.4, 0.5],
    },
    {
        "id": "US50_G5_FLUSH3D_IBS20_BA50_LIM03_S5",
        "market": "US_50_1D",
        "name": "美股50檔｜大盤站上50/200MA × VIX≤24防突波 × 3日急殺≤-4%且IBS<0.20 × 0.3ATR限價 × 5MA出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_sma5",
        "params": {"bench_above_50": True, "bench_50_gt_200": True, "max_vix": 24.0, "max_vix_spike": 1.15, "ret3d_max": -4.0, "ibs_max": 0.20, "limit_dip_atr": 0.3, "stop_loss_pct": 10.0, "max_hold": 14},
        "perturb_key": "ibs_max",
        "perturb_vals": [0.17, 0.20, 0.23],
    },
    {
        "id": "US50_G5_FLUSH3D_IBS20_B2050_OPEN_S5",
        "market": "US_50_1D",
        "name": "美股50檔｜純次日開盤零限價 × 大盤20>50>200MA × VIX≤22防突波 × 3日急殺≤-4%且IBS<0.20 × 5MA出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_sma5",
        "params": {"bench_20_gt_50": True, "bench_50_gt_200": True, "max_vix": 22.0, "max_vix_spike": 1.15, "ret3d_max": -4.0, "ibs_max": 0.20, "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 14},
        "perturb_key": "ret3d_max",
        "perturb_vals": [-3.5, -4.0, -4.5],
    },
    {
        "id": "TW50_G5_Z20_16_LIM05_H7C_SOX",
        "market": "TW_50_1D",
        "name": "台股50檔｜費半多頭 × 稅費補償波動帶(1.5%~5%) × Z20≤-1.6 × 0.5ATR台股Tick限價 × 過7日收高出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_high7c",
        "params": {"require_aux_bull": True, "min_atr_pct": 0.015, "max_atr_pct": 0.050, "max_ext200": 1.35, "z20_max": -1.6, "limit_dip_atr": 0.5, "stop_loss_pct": 10.0, "max_hold": 15},
        "perturb_key": "z20_max",
        "perturb_vals": [-1.4, -1.6, -1.8],
    },
    {
        "id": "TW50_G5_Z20_18_OPEN_H7C_SOX",
        "market": "TW_50_1D",
        "name": "台股50檔｜純次日開盤 × 費半多頭 × 稅費補償波動帶(1.5%~5%) × Z20≤-1.8 × 過7日收高出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_high7c",
        "params": {"require_aux_bull": True, "min_atr_pct": 0.015, "max_atr_pct": 0.050, "max_ext200": 1.35, "z20_max": -1.8, "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 15},
        "perturb_key": "z20_max",
        "perturb_vals": [-1.6, -1.8, -2.0],
    },
    # --- Gen-6: PRO-Prescribed Wide 3x3 Plateau + Unlocked 2021 Vol Band + Daily Entry Cap (2) ---
    {
        "id": "CRYPTO50_G6_B50_R22_A10_LIM06_S5",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜BTC強多 × 因果廣度≥50% × 波動上限10% × RSI2<22 × 0.6ATR(0.3%貫穿) × 單日限2筆 × 5MA出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_sma5",
        "params": {"strong_bench": True, "min_breadth50": 0.50, "max_ext200": 2.0, "max_atr_pct": 0.10, "min_rs60": -5.0, "rsi2_max": 22.0, "limit_dip_atr": 0.6, "stop_loss_pct": 11.0, "max_hold": 14, "max_entries_per_day": 2},
        "perturb_key": "limit_dip_atr",
        "perturb_vals": [0.5, 0.6, 0.7],
        "perturb_key_2": "rsi2_max",
        "perturb_vals_2": [19.0, 22.0, 25.0],
    },
    {
        "id": "CRYPTO50_G6_B50_R25_A10_LIM06_S5",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜BTC強多 × 因果廣度≥50% × 波動上限10% × RSI2<25 × 0.6ATR(0.3%貫穿) × 單日限2筆 × 5MA出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_sma5",
        "params": {"strong_bench": True, "min_breadth50": 0.50, "max_ext200": 2.0, "max_atr_pct": 0.10, "min_rs60": -5.0, "rsi2_max": 25.0, "limit_dip_atr": 0.6, "stop_loss_pct": 11.0, "max_hold": 14, "max_entries_per_day": 2},
        "perturb_key": "limit_dip_atr",
        "perturb_vals": [0.5, 0.6, 0.7],
        "perturb_key_2": "rsi2_max",
        "perturb_vals_2": [22.0, 25.0, 28.0],
    },
    {
        "id": "CRYPTO50_G6_B50_R22_A10_LIM05_S5",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜BTC強多 × 因果廣度≥50% × 波動上限10% × RSI2<22 × 0.5ATR(0.3%貫穿) × 單日限2筆 × 5MA出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_sma5",
        "params": {"strong_bench": True, "min_breadth50": 0.50, "max_ext200": 2.0, "max_atr_pct": 0.10, "min_rs60": -5.0, "rsi2_max": 22.0, "limit_dip_atr": 0.5, "stop_loss_pct": 11.0, "max_hold": 14, "max_entries_per_day": 2},
        "perturb_key": "limit_dip_atr",
        "perturb_vals": [0.4, 0.5, 0.6],
        "perturb_key_2": "rsi2_max",
        "perturb_vals_2": [19.0, 22.0, 25.0],
    },
    {
        "id": "CRYPTO50_G6_B50_R25_A10_LIM05_S5",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜BTC強多 × 因果廣度≥50% × 波動上限10% × RSI2<25 × 0.5ATR(0.3%貫穿) × 單日限2筆 × 5MA出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_sma5",
        "params": {"strong_bench": True, "min_breadth50": 0.50, "max_ext200": 2.0, "max_atr_pct": 0.10, "min_rs60": -5.0, "rsi2_max": 25.0, "limit_dip_atr": 0.5, "stop_loss_pct": 11.0, "max_hold": 14, "max_entries_per_day": 2},
        "perturb_key": "limit_dip_atr",
        "perturb_vals": [0.4, 0.5, 0.6],
        "perturb_key_2": "rsi2_max",
        "perturb_vals_2": [22.0, 25.0, 28.0],
    },
    # --- Gen-7: Paradigm 2 Systematic Index-Dip Liquidity Flush + Anti-Earnings-Gap (PEAD Avoidance) + RS Leaders ---
    {
        "id": "US50_G7_SYS_BR2_15_RS5_VSP12_OPEN_H5",
        "market": "US_50_1D",
        "name": "美股50檔｜純次日開盤零限價 × 大盤系統急跌(SPX RSI2<15) × VIX≤24防突波 × RS≥5%強勢股排除財報跳空 × 過5日高出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_high5",
        "params": {"bench_50_gt_200": True, "max_vix": 24.0, "max_vix_spike": 1.20, "bench_rsi2_max": 15.0, "min_rs60": 5.0, "rsi2_max": 25.0, "max_gap3_pct": 3.0, "min_dret3_pct": -5.0, "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 15, "max_entries_per_day": 2},
        "perturb_key": "bench_rsi2_max",
        "perturb_vals": [12.0, 15.0, 18.0],
        "perturb_key_2": "rsi2_max",
        "perturb_vals_2": [20.0, 25.0, 30.0],
    },
    {
        "id": "US50_G7_SYS_BR2_15_RS5_VSP13_OPEN_S7",
        "market": "US_50_1D",
        "name": "美股50檔｜純次日開盤零限價 × 大盤系統急跌(SPX RSI2<15) × VIX≤25防突波 × RS≥5%排除財報跳空 × 7MA出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_sma7",
        "params": {"bench_50_gt_200": True, "max_vix": 25.0, "max_vix_spike": 1.30, "bench_rsi2_max": 15.0, "min_rs60": 5.0, "rsi2_max": 25.0, "max_gap3_pct": 3.0, "min_dret3_pct": -5.0, "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 14, "max_entries_per_day": 2},
        "perturb_key": "bench_rsi2_max",
        "perturb_vals": [12.0, 15.0, 18.0],
        "perturb_key_2": "rsi2_max",
        "perturb_vals_2": [20.0, 25.0, 30.0],
    },
    {
        "id": "US50_G7_SYS_BRET15_RS5_VSP13_OPEN_S7",
        "market": "US_50_1D",
        "name": "美股50檔｜純次日開盤零限價 × 大盤3日回測≤-1.5% × VIX≤25防突波 × RS≥5%排除財報跳空 × 7MA出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_sma7",
        "params": {"bench_50_gt_200": True, "max_vix": 25.0, "max_vix_spike": 1.30, "bench_ret3_max": -1.5, "min_rs60": 5.0, "rsi2_max": 25.0, "max_gap3_pct": 3.0, "min_dret3_pct": -5.0, "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 14, "max_entries_per_day": 2},
        "perturb_key": "bench_ret3_max",
        "perturb_vals": [-1.2, -1.5, -1.8],
        "perturb_key_2": "rsi2_max",
        "perturb_vals_2": [20.0, 25.0, 30.0],
    },
    {
        "id": "TW50_G7_SYS_BRET15_RS3_L05_H5",
        "market": "TW_50_1D",
        "name": "台股50檔｜大盤3日系統回測≤-1.5% × 費半多頭 × RS≥3%強勢股排除財報跳空 × 0.5ATR台股Tick限價 × 過5日高出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_high5",
        "params": {"bench_50_gt_200": True, "require_aux_bull": True, "bench_ret3_max": -1.5, "min_rs60": 3.0, "rsi2_max": 30.0, "min_atr_pct": 0.015, "max_atr_pct": 0.048, "max_gap3_pct": 3.0, "min_dret3_pct": -5.5, "limit_dip_atr": 0.5, "stop_loss_pct": 10.0, "max_hold": 15, "max_entries_per_day": 2},
        "perturb_key": "bench_ret3_max",
        "perturb_vals": [-1.2, -1.5, -1.8],
        "perturb_key_2": "limit_dip_atr",
        "perturb_vals_2": [0.4, 0.5, 0.6],
    },
    {
        "id": "TW50_G7_SYS_BRET15_RS5_L05_H5",
        "market": "TW_50_1D",
        "name": "台股50檔｜大盤3日系統回測≤-1.5% × 費半多頭 × RS≥5%強勢股排除財報跳空 × 0.5ATR台股Tick限價 × 過5日高出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_high5",
        "params": {"bench_50_gt_200": True, "require_aux_bull": True, "bench_ret3_max": -1.5, "min_rs60": 5.0, "rsi2_max": 30.0, "min_atr_pct": 0.015, "max_atr_pct": 0.048, "max_gap3_pct": 3.0, "min_dret3_pct": -5.5, "limit_dip_atr": 0.5, "stop_loss_pct": 10.0, "max_hold": 15, "max_entries_per_day": 2},
        "perturb_key": "bench_ret3_max",
        "perturb_vals": [-1.2, -1.5, -1.8],
        "perturb_key_2": "limit_dip_atr",
        "perturb_vals_2": [0.4, 0.5, 0.6],
    },
    {
        "id": "TW50_G7_SYS_BRET15_RS3_L05_H7C",
        "market": "TW_50_1D",
        "name": "台股50檔｜大盤3日系統回測≤-1.5% × 費半多頭 × RS≥3%強勢股排除財報跳空 × 0.5ATR台股Tick限價 × 過7日收高出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_high7c",
        "params": {"bench_50_gt_200": True, "require_aux_bull": True, "bench_ret3_max": -1.5, "min_rs60": 3.0, "rsi2_max": 30.0, "min_atr_pct": 0.015, "max_atr_pct": 0.048, "max_gap3_pct": 3.0, "min_dret3_pct": -5.5, "limit_dip_atr": 0.5, "stop_loss_pct": 10.0, "max_hold": 15, "max_entries_per_day": 2},
        "perturb_key": "bench_ret3_max",
        "perturb_vals": [-1.2, -1.5, -1.8],
        "perturb_key_2": "limit_dip_atr",
        "perturb_vals_2": [0.4, 0.5, 0.6],
    },
    # --- Gen-7R: Paradigm 2 + Causal Ex-Ante Slot Ranking (rs_leader for US, low_vol for TW, selected blind Pre-2026) ---
    {
        "id": "US50_G7R_SYS_BR2_15_RS5_VSP12_OPEN_H5",
        "market": "US_50_1D",
        "name": "美股50檔｜純次日開盤零限價 × 大盤急跌(SPX RSI2<15) × VIX≤24防突波 × RS≥5%排除財報跳空 × 強勢領漲優先排序 × 過5日高出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_high5",
        "params": {"bench_50_gt_200": True, "max_vix": 24.0, "max_vix_spike": 1.20, "bench_rsi2_max": 15.0, "min_rs60": 5.0, "rsi2_max": 25.0, "max_gap3_pct": 3.0, "min_dret3_pct": -5.0, "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 15, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "bench_rsi2_max",
        "perturb_vals": [12.0, 15.0, 18.0],
        "perturb_key_2": "rsi2_max",
        "perturb_vals_2": [20.0, 25.0, 30.0],
    },
    {
        "id": "US50_G7R_SYS_BR2_15_RS5_VSP13_OPEN_S7",
        "market": "US_50_1D",
        "name": "美股50檔｜純次日開盤零限價 × 大盤急跌(SPX RSI2<15) × VIX≤25防突波 × RS≥5%排除財報跳空 × 強勢領漲優先排序 × 7MA出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_sma7",
        "params": {"bench_50_gt_200": True, "max_vix": 25.0, "max_vix_spike": 1.30, "bench_rsi2_max": 15.0, "min_rs60": 5.0, "rsi2_max": 25.0, "max_gap3_pct": 3.0, "min_dret3_pct": -5.0, "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 14, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "bench_rsi2_max",
        "perturb_vals": [12.0, 15.0, 18.0],
        "perturb_key_2": "rsi2_max",
        "perturb_vals_2": [20.0, 25.0, 30.0],
    },
    {
        "id": "TW50_G7R_SYS_BRET15_RS3_L05_H5",
        "market": "TW_50_1D",
        "name": "台股50檔｜大盤3日系統回測≤-1.5% × 費半多頭 × RS≥3%排除財報跳空 × 低波優先排序 × 0.5ATR台股Tick限價 × 過5日高出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_high5",
        "params": {"bench_50_gt_200": True, "require_aux_bull": True, "bench_ret3_max": -1.5, "min_rs60": 3.0, "rsi2_max": 30.0, "min_atr_pct": 0.015, "max_atr_pct": 0.048, "max_gap3_pct": 3.0, "min_dret3_pct": -5.5, "limit_dip_atr": 0.5, "stop_loss_pct": 10.0, "max_hold": 15, "max_entries_per_day": 2, "rank_mode": "low_vol"},
        "perturb_key": "bench_ret3_max",
        "perturb_vals": [-1.2, -1.5, -1.8],
        "perturb_key_2": "limit_dip_atr",
        "perturb_vals_2": [0.4, 0.5, 0.6],
    },
    {
        "id": "TW50_G7R_SYS_BRET15_RS3_L05_H7C",
        "market": "TW_50_1D",
        "name": "台股50檔｜大盤3日系統回測≤-1.5% × 費半多頭 × RS≥3%排除財報跳空 × 低波優先排序 × 0.5ATR台股Tick限價 × 過7日收高出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_high7c",
        "params": {"bench_50_gt_200": True, "require_aux_bull": True, "bench_ret3_max": -1.5, "min_rs60": 3.0, "rsi2_max": 30.0, "min_atr_pct": 0.015, "max_atr_pct": 0.048, "max_gap3_pct": 3.0, "min_dret3_pct": -5.5, "limit_dip_atr": 0.5, "stop_loss_pct": 10.0, "max_hold": 15, "max_entries_per_day": 2, "rank_mode": "low_vol"},
        "perturb_key": "bench_ret3_max",
        "perturb_vals": [-1.2, -1.5, -1.8],
        "perturb_key_2": "limit_dip_atr",
        "perturb_vals_2": [0.4, 0.5, 0.6],
    },
    # --- Gen-7R B2050: Universal Benchmark Full Bull Alignment (20MA > 50MA > 200MA) selected blind Pre-2026 ---
    {
        "id": "US50_G7R_B2050_BR2_15_RS5_VSP12_OPEN_H5",
        "market": "US_50_1D",
        "name": "美股50檔｜純次日開盤零限價 × 大盤多頭排列(20>50>200MA)急跌(SPX RSI2<15) × VIX≤24防突波 × RS≥5%排除財報跳空 × 領漲優先排序 × 過5日高出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_high5",
        "params": {"bench_50_gt_200": True, "bench_20_gt_50": True, "max_vix": 24.0, "max_vix_spike": 1.20, "bench_rsi2_max": 15.0, "min_rs60": 5.0, "rsi2_max": 25.0, "max_gap3_pct": 3.0, "min_dret3_pct": -5.0, "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 15, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "bench_rsi2_max",
        "perturb_vals": [12.0, 15.0, 18.0],
        "perturb_key_2": "rsi2_max",
        "perturb_vals_2": [20.0, 25.0, 30.0],
    },
    {
        "id": "TW50_G7R_B2050_BRET12_L04_H5",
        "market": "TW_50_1D",
        "name": "台股50檔｜大盤多頭排列(20>50>200MA)3日回測≤-1.2% × 費半多頭 × RS≥3%排除財報跳空 × 低波優先排序 × 0.4ATR台股Tick限價 × 過5日高出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_high5",
        "params": {"bench_50_gt_200": True, "bench_20_gt_50": True, "require_aux_bull": True, "bench_ret3_max": -1.2, "min_rs60": 3.0, "rsi2_max": 30.0, "min_atr_pct": 0.015, "max_atr_pct": 0.048, "max_gap3_pct": 3.0, "min_dret3_pct": -5.5, "limit_dip_atr": 0.4, "stop_loss_pct": 10.0, "max_hold": 15, "max_entries_per_day": 2, "rank_mode": "low_vol"},
        "perturb_key": "bench_ret3_max",
        "perturb_vals": [-1.0, -1.2, -1.5],
        "perturb_key_2": "limit_dip_atr",
        "perturb_vals_2": [0.3, 0.4, 0.5],
    },
    {
        "id": "TW50_G7R_B2050_BRET12_L04_H7C",
        "market": "TW_50_1D",
        "name": "台股50檔｜大盤多頭排列(20>50>200MA)3日回測≤-1.2% × 費半多頭 × RS≥3%排除財報跳空 × 低波優先排序 × 0.4ATR台股Tick限價 × 過7日收高出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_high7c",
        "params": {"bench_50_gt_200": True, "bench_20_gt_50": True, "require_aux_bull": True, "bench_ret3_max": -1.2, "min_rs60": 3.0, "rsi2_max": 30.0, "min_atr_pct": 0.015, "max_atr_pct": 0.048, "max_gap3_pct": 3.0, "min_dret3_pct": -5.5, "limit_dip_atr": 0.4, "stop_loss_pct": 10.0, "max_hold": 15, "max_entries_per_day": 2, "rank_mode": "low_vol"},
        "perturb_key": "bench_ret3_max",
        "perturb_vals": [-1.0, -1.2, -1.5],
        "perturb_key_2": "limit_dip_atr",
        "perturb_vals_2": [0.3, 0.4, 0.5],
    },
    # --- Gen-8: Taiwan Native 5-DOF Cross-Market SOX-Lead / TWII-Lag Pure-Open Mid-Term Swing (Virgin-Blind Pre-2026) ---
    {
        "id": "TW50_G8_SOX_LAG_B10_SP125_OPEN_H10",
        "market": "TW_50_1D",
        "name": "台股50檔｜5條件純次日開盤零限價 × 跨市場美費半領漲台股滯後背離(SOX-TWII≥1.25%, TWII 3日≤-1.0%) × 過10日高出場(含台股跌停鎖死模擬)",
        "entry": "entry_g8_sox_lead_tw_lag",
        "exit": "exit_high10",
        "params": {"bench_ret3_max": -1.0, "spread3_min": 1.25, "limit_dip_atr": 0.0, "stop_loss_pct": 11.0, "max_hold": 25, "max_entries_per_day": 2, "rank_mode": "oversold"},
        "perturb_key": "bench_ret3_max",
        "perturb_vals": [-0.8, -1.0, -1.2],
        "perturb_key_2": "spread3_min",
        "perturb_vals_2": [1.0, 1.25, 1.5],
    },
    {
        "id": "TW50_G8_SOX_LAG_B10_SP125_OPEN_H7",
        "market": "TW_50_1D",
        "name": "台股50檔｜5條件純次日開盤零限價 × 跨市場美費半領漲台股滯後背離(SOX-TWII≥1.25%, TWII 3日≤-1.0%) × 過7日高出場(含台股跌停鎖死模擬)",
        "entry": "entry_g8_sox_lead_tw_lag",
        "exit": "exit_high7",
        "params": {"bench_ret3_max": -1.0, "spread3_min": 1.25, "limit_dip_atr": 0.0, "stop_loss_pct": 11.0, "max_hold": 20, "max_entries_per_day": 2, "rank_mode": "oversold"},
        "perturb_key": "bench_ret3_max",
        "perturb_vals": [-0.8, -1.0, -1.2],
        "perturb_key_2": "spread3_min",
        "perturb_vals_2": [1.0, 1.25, 1.5],
    },
    # --- Gen-9: Scale-Invariant 5-DOF Volatility-Normalized (Dimensionless Sigma) Cross-Market SOX-Lead / TWII-Lag (Virgin-Blind Pre-2026) ---
    {
        "id": "TW50_G9_VN_A50_BZ08_Z10_OPEN_H10",
        "market": "TW_50_1D",
        "name": "台股50檔｜5條件無因次波動標準化(TWII≤-0.8σ × SOX-TWII≥+1.0σ) × 個股站穩50>200MA × 純次日開盤零限價 × 過10日高出場(含跌停鎖死模擬)",
        "entry": "entry_g9_volnorm_sox_lag",
        "exit": "exit_high10",
        "params": {"bench_z3_max": -0.8, "zspread_min": 1.0, "limit_dip_atr": 0.0, "stop_loss_pct": 14.0, "max_hold": 25, "max_entries_per_day": 2, "rank_mode": "oversold"},
        "perturb_key": "bench_z3_max",
        "perturb_vals": [-0.6, -0.8, -1.0],
        "perturb_key_2": "zspread_min",
        "perturb_vals_2": [0.8, 1.0, 1.2],
    },
    {
        "id": "TW50_G9_VN_A50_BZ08_Z09_OPEN_H10",
        "market": "TW_50_1D",
        "name": "台股50檔｜5條件無因次波動標準化(TWII≤-0.8σ × SOX-TWII≥+0.9σ) × 個股站穩50>200MA × 純次日開盤零限價 × 過10日高出場(含跌停鎖死模擬)",
        "entry": "entry_g9_volnorm_sox_lag",
        "exit": "exit_high10",
        "params": {"bench_z3_max": -0.8, "zspread_min": 0.9, "limit_dip_atr": 0.0, "stop_loss_pct": 14.0, "max_hold": 25, "max_entries_per_day": 2, "rank_mode": "oversold"},
        "perturb_key": "bench_z3_max",
        "perturb_vals": [-0.6, -0.8, -1.0],
        "perturb_key_2": "zspread_min",
        "perturb_vals_2": [0.7, 0.9, 1.0],
    },
    {
        "id": "TW50_G9C_SOX_A50_B10_SP125_OPEN_H10",
        "market": "TW_50_1D",
        "name": "台股50檔｜5條件純次日開盤零限價 × 跨市場費半領漲台股滯後(SOX-TWII≥1.25%) × 個股站穩50>200MA防接刀 × 過10日高出場(含跌停鎖死模擬)",
        "entry": "entry_g8_sox_lead_tw_lag",
        "exit": "exit_high10",
        "params": {"bench_ret3_max": -1.0, "spread3_min": 1.25, "require_above_50": True, "limit_dip_atr": 0.0, "stop_loss_pct": 11.0, "max_hold": 25, "max_entries_per_day": 2, "rank_mode": "oversold"},
        "perturb_key": "bench_ret3_max",
        "perturb_vals": [-0.8, -1.0, -1.2],
        "perturb_key_2": "spread3_min",
        "perturb_vals_2": [1.0, 1.25, 1.5],
    },
    # --- Gen-10: Crypto 4H Multi-Timeframe (4H Real-Time Observation of 24h 1D-ATR Liquidation Flush + Native BTC Vol-Norm Stability) ---
    {
        "id": "CRYPTO4H_G10_B40_K125_Z14_S36",
        "market": "CRYPTO_50_4H",
        "name": "加密50檔4H｜5條件純下根開盤零限價 × BTC原生24h穩盤(z6≥-1.4σ) × 廣度≥40% × 4H即時偵測24h≥1.25×1D-ATR山寨急殺 × 6日均線(SMA36)出場",
        "entry": "entry_g10_4h_volnorm_flush",
        "exit": "exit_sma36",
        "params": {"min_breadth50": 0.40, "min_bench_z6": -1.4, "dip_datr": 1.25, "max_datr_pct": 0.10, "limit_dip_atr": 0.0, "stop_loss_pct": 12.0, "max_hold": 72, "max_entries_per_day": 2, "rank_mode": "oversold"},
        "perturb_key": "dip_datr",
        "perturb_vals": [1.20, 1.25, 1.30],
        "perturb_key_2": "min_bench_z6",
        "perturb_vals_2": [-1.6, -1.4, -1.2],
    },
    {
        "id": "CRYPTO4H_G10_B40_K125_Z12_S42",
        "market": "CRYPTO_50_4H",
        "name": "加密50檔4H｜5條件純下根開盤零限價 × BTC原生24h穩盤(z6≥-1.2σ) × 廣度≥40% × 4H即時偵測24h≥1.25×1D-ATR山寨急殺 × 7日均線(SMA42)出場",
        "entry": "entry_g10_4h_volnorm_flush",
        "exit": "exit_sma42",
        "params": {"min_breadth50": 0.40, "min_bench_z6": -1.2, "dip_datr": 1.25, "max_datr_pct": 0.10, "limit_dip_atr": 0.0, "stop_loss_pct": 12.0, "max_hold": 72, "max_entries_per_day": 2, "rank_mode": "oversold"},
        "perturb_key": "dip_datr",
        "perturb_vals": [1.20, 1.25, 1.30],
        "perturb_key_2": "min_bench_z6",
        "perturb_vals_2": [-1.4, -1.2, -1.0],
    },
    # --- Gen-11: PRO Audit #6 Structural Overhaul (strict close < sma36 entry, min_datr_pct>=2% excluding PAXG/low-vol churn, clean BTC>sma300, rs_leader ranking, lean minimal DOF) ---
    {
        "id": "CRYPTO4H_G11_B40_K125_Z12_V20_RS_S36",
        "market": "CRYPTO_50_4H",
        "name": "加密50檔4H｜Gen-11極簡純開盤零限價 × 嚴格進場低於6日線(防1棒洗單) × 經濟波動下限≥2%(剔除PAXG/死低波) × BTC原生24h穩盤(z6≥-1.2σ) × 強勢領漲排序 × 6日均線(SMA36)出場",
        "entry": "entry_g11_4h_lean_flush",
        "exit": "exit_sma36",
        "params": {"exit_sma_key": "sma36", "min_breadth50": 0.40, "min_bench_z6": -1.2, "dip_datr": 1.25, "min_datr_pct": 0.020, "max_datr_pct": 0.12, "limit_dip_atr": 0.0, "stop_loss_pct": 12.0, "max_hold": 72, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "dip_datr",
        "perturb_vals": [1.20, 1.25, 1.30],
        "perturb_key_2": "min_bench_z6",
        "perturb_vals_2": [-1.4, -1.2, -1.0],
    },
    # --- Gen-12: Orthogonal Regime-Diverse Pure-Open Expansion (24 Hypotheses: 6 per Market · Blind First-Principles Design) ---
    # 12A. CRYPTO_50_1D (6): Pure-Open Vol-Norm Dip, Decoupled Recovery, Right-Foot Reclaim, ETH-Lead Dispersion, All-Weather Washout
    {
        "id": "CRYPTO50_G12_OPEN_B45_Z3_14_V20_RS_S5",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜Gen-12純開盤零限價 × BTC多頭(50/200MA)穩盤 × 廣度≥45% × 幣別無因次3日急殺≤-1.4σ × 波動2%~12% × 領漲排序 × 5MA出場",
        "entry": "entry_g12_crypto_1d",
        "exit": "exit_sma5",
        "params": {"regime_mode": "bull", "min_breadth50": 0.45, "min_bench_z3": -1.2, "max_stock_z3": -1.4, "min_atr_pct": 0.020, "max_atr_pct": 0.12, "exit_target_key": "sma5", "limit_dip_atr": 0.0, "stop_loss_pct": 12.0, "max_hold": 14, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "max_stock_z3",
        "perturb_vals": [-1.2, -1.4, -1.6],
        "perturb_key_2": "min_breadth50",
        "perturb_vals_2": [0.40, 0.45, 0.50],
    },
    {
        "id": "CRYPTO50_G12_OPEN_B40_Z3_16_V20_RS_S7",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜Gen-12純開盤零限價 × BTC多頭穩盤(z3≥-1.2σ) × 廣度≥40% × 幣別3日急殺≤-1.6σ × 波動2%~12% × 領漲排序 × 7MA出場",
        "entry": "entry_g12_crypto_1d",
        "exit": "exit_sma7",
        "params": {"regime_mode": "bull", "min_breadth50": 0.40, "min_bench_z3": -1.2, "max_stock_z3": -1.6, "min_atr_pct": 0.020, "max_atr_pct": 0.12, "exit_target_key": "sma7", "limit_dip_atr": 0.0, "stop_loss_pct": 12.0, "max_hold": 14, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "max_stock_z3",
        "perturb_vals": [-1.4, -1.6, -1.8],
        "perturb_key_2": "min_bench_z3",
        "perturb_vals_2": [-1.4, -1.2, -1.0],
    },
    {
        "id": "CRYPTO50_G12_DECOUP_B50_Z3_15_RS_S5",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜Gen-12脫鉤復甦體制(不鎖BTC>200MA) × BTC站50MA且廣度≥50% × 強勢幣50>200MA急殺≤-1.5σ × 領漲排序 × 5MA出場",
        "entry": "entry_g12_crypto_1d",
        "exit": "exit_sma5",
        "params": {"regime_mode": "decoupled", "min_breadth50": 0.50, "min_bench_z3": -1.0, "max_stock_z3": -1.5, "min_atr_pct": 0.020, "max_atr_pct": 0.12, "exit_target_key": "sma5", "limit_dip_atr": 0.0, "stop_loss_pct": 11.0, "max_hold": 14, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "max_stock_z3",
        "perturb_vals": [-1.3, -1.5, -1.7],
        "perturb_key_2": "min_breadth50",
        "perturb_vals_2": [0.45, 0.50, 0.55],
    },
    {
        "id": "CRYPTO50_G12_RFOOT_B40_Z3_15_RS_S7",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜Gen-12右腳止跌確認(不接第一天飛刀) × BTC多頭廣度≥40% × 前日急殺≤-1.5σ＋當日收紅IBS≥0.55 × 7MA出場",
        "entry": "entry_g12_crypto_1d",
        "exit": "exit_sma7",
        "params": {"regime_mode": "bull", "trigger_mode": "right_foot", "min_breadth50": 0.40, "min_bench_z3": -1.2, "prev_z3_max": -1.5, "min_rebound_ibs": 0.55, "min_atr_pct": 0.020, "max_atr_pct": 0.12, "exit_target_key": "sma7", "limit_dip_atr": 0.0, "stop_loss_pct": 12.0, "max_hold": 14, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "prev_z3_max",
        "perturb_vals": [-1.3, -1.5, -1.7],
        "perturb_key_2": "min_rebound_ibs",
        "perturb_vals_2": [0.50, 0.55, 0.60],
    },
    {
        "id": "CRYPTO50_G12_ETHLEAD_B40_Z3_14_S5",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜Gen-12跨幣ETH領先流動性濾網(ETH>50MA且ETH-BTC≥-0.3σ) × 廣度≥40% × 山寨3日急殺≤-1.4σ × 5MA出場",
        "entry": "entry_g12_crypto_1d",
        "exit": "exit_sma5",
        "params": {"regime_mode": "eth_lead", "min_breadth50": 0.40, "min_bench_z3": -1.2, "min_eth_spread": -0.3, "max_stock_z3": -1.4, "min_atr_pct": 0.020, "max_atr_pct": 0.12, "exit_target_key": "sma5", "limit_dip_atr": 0.0, "stop_loss_pct": 12.0, "max_hold": 14, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "max_stock_z3",
        "perturb_vals": [-1.2, -1.4, -1.6],
        "perturb_key_2": "min_eth_spread",
        "perturb_vals_2": [-0.5, -0.3, -0.1],
    },
    {
        "id": "CRYPTO50_G12_WASHOUT_Z20_22_RF_S7",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜Gen-12全天候恐慌洗盤右腳反彈(不鎖BTC>200MA) × 前日Z20≤-2.2＋當日強錘IBS≥0.60 × 單日限1筆控回撤 × 7MA出場",
        "entry": "entry_g12_panic_washout",
        "exit": "exit_sma7",
        "params": {"asset_class": "crypto_1d", "min_bench_z": -1.5, "prev_z20_max": -2.2, "min_rebound_ibs": 0.60, "min_atr_pct": 0.025, "max_atr_pct": 0.12, "exit_target_key": "sma7", "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 10, "max_entries_per_day": 1, "rank_mode": "rs_leader"},
        "perturb_key": "prev_z20_max",
        "perturb_vals": [-2.0, -2.2, -2.4],
        "perturb_key_2": "min_rebound_ibs",
        "perturb_vals_2": [0.55, 0.60, 0.65],
    },
    # 12B. CRYPTO_50_4H (6): Decoupled Recovery 4H, Fast 4-Day Exit, Right-Foot 4H, ETH-Lead 4H, 5-Day Breakout Exit, All-Weather 4H Washout
    {
        "id": "CRYPTO4H_G12_DECOUP_B45_K125_Z12_S36",
        "market": "CRYPTO_50_4H",
        "name": "加密50檔4H｜Gen-12脫鉤復甦體制(不鎖BTC>200d) × BTC站50d且20d>50d × 廣度≥45% × 強勢幣24h急殺≥1.25×1D-ATR × 6日線(SMA36)出場",
        "entry": "entry_g12_crypto_4h",
        "exit": "exit_sma36",
        "params": {"regime_mode": "decoupled", "min_breadth50": 0.45, "min_bench_z6": -1.2, "dip_datr": 1.25, "min_datr_pct": 0.020, "max_datr_pct": 0.12, "exit_target_key": "sma36", "limit_dip_atr": 0.0, "stop_loss_pct": 12.0, "max_hold": 72, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "dip_datr",
        "perturb_vals": [1.15, 1.25, 1.35],
        "perturb_key_2": "min_bench_z6",
        "perturb_vals_2": [-1.4, -1.2, -1.0],
    },
    {
        "id": "CRYPTO4H_G12_DECOUP_B50_K130_Z10_S24",
        "market": "CRYPTO_50_4H",
        "name": "加密50檔4H｜Gen-12脫鉤復甦短波段(不鎖BTC>200d) × BTC站50d且廣度≥50% × 強勢幣急殺≥1.30×1D-ATR × 4日均線(SMA24)快收出場",
        "entry": "entry_g12_crypto_4h",
        "exit": "exit_sma24",
        "params": {"regime_mode": "decoupled", "min_breadth50": 0.50, "min_bench_z6": -1.0, "dip_datr": 1.30, "min_datr_pct": 0.020, "max_datr_pct": 0.12, "exit_target_key": "sma24", "limit_dip_atr": 0.0, "stop_loss_pct": 11.0, "max_hold": 60, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "dip_datr",
        "perturb_vals": [1.20, 1.30, 1.40],
        "perturb_key_2": "min_breadth50",
        "perturb_vals_2": [0.45, 0.50, 0.55],
    },
    {
        "id": "CRYPTO4H_G12_RFOOT_B40_K120_IBS55_S36",
        "market": "CRYPTO_50_4H",
        "name": "加密50檔4H｜Gen-12右腳止跌確認(防插針連殺) × BTC多頭廣度≥40% × 前棒24h急殺≥1.20ATR＋當棒收紅IBS≥0.55 × 6日線(SMA36)出場",
        "entry": "entry_g12_crypto_4h",
        "exit": "exit_sma36",
        "params": {"regime_mode": "bull", "trigger_mode": "right_foot", "min_breadth50": 0.40, "min_bench_z6": -1.2, "dip_datr": 1.20, "min_rebound_ibs": 0.55, "min_datr_pct": 0.020, "max_datr_pct": 0.12, "exit_target_key": "sma36", "limit_dip_atr": 0.0, "stop_loss_pct": 12.0, "max_hold": 72, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "dip_datr",
        "perturb_vals": [1.10, 1.20, 1.30],
        "perturb_key_2": "min_rebound_ibs",
        "perturb_vals_2": [0.50, 0.55, 0.60],
    },
    {
        "id": "CRYPTO4H_G12_ETHLEAD_B40_K125_Z12_S36",
        "market": "CRYPTO_50_4H",
        "name": "加密50檔4H｜Gen-12跨幣ETH流動性確認(ETH>50d且ETH_z6≥-1.0σ) × BTC多頭廣度≥40% × 山寨24h急殺≥1.25ATR × 6日線出場",
        "entry": "entry_g12_crypto_4h",
        "exit": "exit_sma36",
        "params": {"regime_mode": "eth_lead", "min_breadth50": 0.40, "min_bench_z6": -1.2, "min_aux_z6": -1.0, "dip_datr": 1.25, "min_datr_pct": 0.020, "max_datr_pct": 0.12, "exit_target_key": "sma36", "limit_dip_atr": 0.0, "stop_loss_pct": 12.0, "max_hold": 72, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "dip_datr",
        "perturb_vals": [1.15, 1.25, 1.35],
        "perturb_key_2": "min_aux_z6",
        "perturb_vals_2": [-1.2, -1.0, -0.8],
    },
    {
        "id": "CRYPTO4H_G12_HIGH30_B40_K125_Z12_RS",
        "market": "CRYPTO_50_4H",
        "name": "加密50檔4H｜Gen-12突破型出場實驗 × BTC多頭穩盤廣度≥40% × 24h急殺≥1.25ATR × 改採過5日高(High30)波段出場",
        "entry": "entry_g12_crypto_4h",
        "exit": "exit_high30",
        "params": {"regime_mode": "bull", "min_breadth50": 0.40, "min_bench_z6": -1.2, "dip_datr": 1.25, "min_datr_pct": 0.020, "max_datr_pct": 0.12, "exit_target_key": "high30", "limit_dip_atr": 0.0, "stop_loss_pct": 12.0, "max_hold": 72, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "dip_datr",
        "perturb_vals": [1.15, 1.25, 1.35],
        "perturb_key_2": "min_bench_z6",
        "perturb_vals_2": [-1.4, -1.2, -1.0],
    },
    {
        "id": "CRYPTO4H_G12_WASHOUT_Z20_24_RF_S24",
        "market": "CRYPTO_50_4H",
        "name": "加密50檔4H｜Gen-12全天候4H恐慌洗盤右腳反彈(不鎖BTC>200d) × 前棒Z20≤-2.4＋強錘IBS≥0.60 × 單日限1筆 × 4日線(SMA24)出場",
        "entry": "entry_g12_panic_washout",
        "exit": "exit_sma24",
        "params": {"asset_class": "crypto_4h", "min_bench_z": -1.5, "prev_z20_max": -2.4, "dip_datr_prev": 1.30, "min_rebound_ibs": 0.60, "min_datr_pct": 0.025, "max_datr_pct": 0.12, "exit_target_key": "sma24", "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 48, "max_entries_per_day": 1, "rank_mode": "rs_leader"},
        "perturb_key": "prev_z20_max",
        "perturb_vals": [-2.2, -2.4, -2.6],
        "perturb_key_2": "min_rebound_ibs",
        "perturb_vals_2": [0.55, 0.60, 0.65],
    },
    # 12C. US_50_1D (6): Scale-Invariant Vol-Norm Dip, Decoupled Leader, Right-Foot Reclaim, SPX Dispersion, VIX-Cooling, All-Weather Washout
    {
        "id": "US50_G12_VN_DIP_Z3_15_VIX24_RS_H5",
        "market": "US_50_1D",
        "name": "美股50檔｜Gen-12無因次個股波動急殺(stock_z3≤-1.5σ) × SPX多頭VIX≤24防突波 × RS≥3%防財報跳空 × 領漲排序 × 過5日高出場",
        "entry": "entry_g12_equity_1d",
        "exit": "exit_high5",
        "params": {"regime_mode": "bull", "trigger_mode": "volnorm_dip", "max_vix": 24.0, "max_vix_spike": 1.20, "min_rs60": 3.0, "max_gap3_pct": 3.0, "max_stock_z3": -1.5, "exit_target_key": "high5", "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 15, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "max_stock_z3",
        "perturb_vals": [-1.3, -1.5, -1.7],
        "perturb_key_2": "min_rs60",
        "perturb_vals_2": [1.0, 3.0, 5.0],
    },
    {
        "id": "US50_G12_DECOUP_B45_Z3_16_RS5_H5",
        "market": "US_50_1D",
        "name": "美股50檔｜Gen-12脫鉤強勢領頭羊(不鎖SPX 20>50或>200MA) × SPX站50MA廣度≥45%且VIX≤23 × RS≥5%個股急殺≤-1.6σ × 過5日高出場",
        "entry": "entry_g12_equity_1d",
        "exit": "exit_high5",
        "params": {"regime_mode": "decoupled", "trigger_mode": "volnorm_dip", "min_breadth50": 0.45, "max_vix": 23.0, "max_vix_spike": 1.15, "min_rs60": 5.0, "max_gap3_pct": 3.0, "max_stock_z3": -1.6, "exit_target_key": "high5", "limit_dip_atr": 0.0, "stop_loss_pct": 9.5, "max_hold": 15, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "max_stock_z3",
        "perturb_vals": [-1.4, -1.6, -1.8],
        "perturb_key_2": "min_breadth50",
        "perturb_vals_2": [0.40, 0.45, 0.50],
    },
    {
        "id": "US50_G12_RFOOT_Z3_14_IBS55_RS_H5",
        "market": "US_50_1D",
        "name": "美股50檔｜Gen-12右腳止跌確認(防接飛刀) × SPX多頭VIX≤24 × 前日stock_z3≤-1.4σ＋當日收紅IBS≥0.55 × 領漲排序 × 過5日高出場",
        "entry": "entry_g12_equity_1d",
        "exit": "exit_high5",
        "params": {"regime_mode": "bull", "trigger_mode": "right_foot", "max_vix": 24.0, "max_vix_spike": 1.20, "min_rs60": 2.0, "max_gap3_pct": 3.0, "prev_z3_max": -1.4, "min_rebound_ibs": 0.55, "exit_target_key": "high5", "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 15, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "prev_z3_max",
        "perturb_vals": [-1.2, -1.4, -1.6],
        "perturb_key_2": "min_rebound_ibs",
        "perturb_vals_2": [0.50, 0.55, 0.60],
    },
    {
        "id": "US50_G12_DISP_VS_SPX_Z12_VIX24_S7",
        "market": "US_50_1D",
        "name": "美股50檔｜Gen-12個股相對大盤錯殺背離(stock_z3-SPX_z3≤-1.2σ) × 大盤穩盤VIX≤24 × RS≥3%防財報跳空 × 低波排序 × 7MA出場",
        "entry": "entry_g12_equity_1d",
        "exit": "exit_sma7",
        "params": {"regime_mode": "bull", "trigger_mode": "dispersion", "min_bench_z3": -0.8, "max_vix": 24.0, "max_vix_spike": 1.15, "min_rs60": 3.0, "max_gap3_pct": 3.0, "max_disp_z3": -1.2, "exit_target_key": "sma7", "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 14, "max_entries_per_day": 2, "rank_mode": "low_vol"},
        "perturb_key": "max_disp_z3",
        "perturb_vals": [-1.0, -1.2, -1.4],
        "perturb_key_2": "min_rs60",
        "perturb_vals_2": [1.0, 3.0, 5.0],
    },
    {
        "id": "US50_G12_VIXCOOL_R2_15_RS3_OPEN_H7",
        "market": "US_50_1D",
        "name": "美股50檔｜Gen-12恐慌降溫體制(VIX 3日回落≤0%且VIX≤26) × SPX站200MA × RS≥3%強勢股RSI2<15 × 領漲排序 × 過7日高出場",
        "entry": "entry_g12_equity_1d",
        "exit": "exit_high7",
        "params": {"regime_mode": "vix_cool", "trigger_mode": "rsi2_dip", "max_vix": 26.0, "max_vix_spike": 1.05, "max_aux_ret3": 0.0, "min_rs60": 3.0, "max_gap3_pct": 3.0, "rsi2_max": 15.0, "exit_target_key": "high7", "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 15, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "rsi2_max",
        "perturb_vals": [12.0, 15.0, 18.0],
        "perturb_key_2": "min_rs60",
        "perturb_vals_2": [1.0, 3.0, 5.0],
    },
    {
        "id": "US50_G12_WASHOUT_Z20_22_RF_S7",
        "market": "US_50_1D",
        "name": "美股50檔｜Gen-12全天候恐慌洗盤右腳反彈(不鎖SPX>200MA) × VIX≤35防崩盤 × 前日Z20≤-2.2＋強錘IBS≥0.60 × 單日限1筆 × 7MA出場",
        "entry": "entry_g12_panic_washout",
        "exit": "exit_sma7",
        "params": {"asset_class": "us_1d", "max_vix": 35.0, "max_vix_spike": 1.35, "max_gap3_pct": 4.0, "prev_z20_max": -2.2, "min_rebound_ibs": 0.60, "exit_target_key": "sma7", "limit_dip_atr": 0.0, "stop_loss_pct": 8.5, "max_hold": 10, "max_entries_per_day": 1, "rank_mode": "low_vol"},
        "perturb_key": "prev_z20_max",
        "perturb_vals": [-2.0, -2.2, -2.4],
        "perturb_key_2": "min_rebound_ibs",
        "perturb_vals_2": [0.55, 0.60, 0.65],
    },
    # 12D. TW_50_1D (6): Scale-Invariant Stock Dip, Decoupled SOX Leader, Right-Foot Reclaim, Broad SOX-Spread + RS, TWII Dispersion, All-Weather Washout
    {
        "id": "TW50_G12_VN_DIP_Z3_15_SOX_OPEN_H10",
        "market": "TW_50_1D",
        "name": "台股50檔｜Gen-12純開盤零限價 × 大盤費半雙多 × 稅費波動下限≥1.5% × 個股無因次急殺≤-1.5σ × 低波排序 × 過10日高出場",
        "entry": "entry_g12_equity_1d",
        "exit": "exit_high10",
        "params": {"regime_mode": "bull", "trigger_mode": "volnorm_dip", "require_aux_bull": True, "min_atr_pct": 0.015, "max_atr_pct": 0.050, "min_rs60": 2.0, "max_gap3_pct": 3.0, "max_stock_z3": -1.5, "exit_target_key": "high10", "limit_dip_atr": 0.0, "stop_loss_pct": 11.0, "max_hold": 20, "max_entries_per_day": 2, "rank_mode": "low_vol"},
        "perturb_key": "max_stock_z3",
        "perturb_vals": [-1.3, -1.5, -1.7],
        "perturb_key_2": "min_rs60",
        "perturb_vals_2": [0.0, 2.0, 4.0],
    },
    {
        "id": "TW50_G12_DECOUP_SOX_B45_Z3_15_H10",
        "market": "TW_50_1D",
        "name": "台股50檔｜Gen-12脫鉤強勢領頭羊(不鎖大盤>200MA) × 大盤站50MA廣度≥45%＋費半站50MA × RS≥5%個股急殺≤-1.5σ × 過10日高出場",
        "entry": "entry_g12_equity_1d",
        "exit": "exit_high10",
        "params": {"regime_mode": "decoupled", "trigger_mode": "volnorm_dip", "require_aux_50": True, "min_breadth50": 0.45, "min_atr_pct": 0.015, "max_atr_pct": 0.050, "min_rs60": 5.0, "max_gap3_pct": 3.0, "max_stock_z3": -1.5, "exit_target_key": "high10", "limit_dip_atr": 0.0, "stop_loss_pct": 10.5, "max_hold": 20, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "max_stock_z3",
        "perturb_vals": [-1.3, -1.5, -1.7],
        "perturb_key_2": "min_breadth50",
        "perturb_vals_2": [0.40, 0.45, 0.50],
    },
    {
        "id": "TW50_G12_RFOOT_SOX_Z3_14_IBS55_H10",
        "market": "TW_50_1D",
        "name": "台股50檔｜Gen-12右腳止跌確認(純開盤) × 大盤費半雙多 × 前日stock_z3≤-1.4σ＋當日收紅IBS≥0.55 × 低波排序 × 過10日高出場",
        "entry": "entry_g12_equity_1d",
        "exit": "exit_high10",
        "params": {"regime_mode": "bull", "trigger_mode": "right_foot", "require_aux_bull": True, "min_atr_pct": 0.015, "max_atr_pct": 0.050, "min_rs60": 0.0, "max_gap3_pct": 3.0, "prev_z3_max": -1.4, "min_rebound_ibs": 0.55, "exit_target_key": "high10", "limit_dip_atr": 0.0, "stop_loss_pct": 11.0, "max_hold": 20, "max_entries_per_day": 2, "rank_mode": "low_vol"},
        "perturb_key": "prev_z3_max",
        "perturb_vals": [-1.2, -1.4, -1.6],
        "perturb_key_2": "min_rebound_ibs",
        "perturb_vals_2": [0.50, 0.55, 0.60],
    },
    {
        "id": "TW50_G12_SOX_DISP_Z08_RS3_OPEN_H7",
        "market": "TW_50_1D",
        "name": "台股50檔｜Gen-12費半領漲台股滯後擴頻版(TWII≤-0.5σ, SOX-TWII≥+0.8σ) × RS≥3%強勢股 × 領漲排序 × 過7日高出場",
        "entry": "entry_g12_equity_1d",
        "exit": "exit_high7",
        "params": {"regime_mode": "bull", "trigger_mode": "sox_spread", "require_aux_bull": True, "bench_z3_max": -0.5, "zspread_min": 0.8, "min_rs60": 3.0, "exit_target_key": "sma10", "limit_dip_atr": 0.0, "stop_loss_pct": 12.0, "max_hold": 20, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "bench_z3_max",
        "perturb_vals": [-0.3, -0.5, -0.7],
        "perturb_key_2": "zspread_min",
        "perturb_vals_2": [0.6, 0.8, 1.0],
    },
    {
        "id": "TW50_G12_DISP_VS_TWII_Z12_SOX_H7",
        "market": "TW_50_1D",
        "name": "台股50檔｜Gen-12個股相對加權錯殺背離(stock_z3-TWII_z3≤-1.2σ) × 大盤穩盤費半多頭 × RS≥3% × 低波排序 × 過7日高出場",
        "entry": "entry_g12_equity_1d",
        "exit": "exit_high7",
        "params": {"regime_mode": "bull", "trigger_mode": "dispersion", "require_aux_bull": True, "min_bench_z3": -0.8, "min_atr_pct": 0.015, "max_atr_pct": 0.050, "min_rs60": 3.0, "max_gap3_pct": 3.0, "max_disp_z3": -1.2, "exit_target_key": "high7", "limit_dip_atr": 0.0, "stop_loss_pct": 11.0, "max_hold": 18, "max_entries_per_day": 2, "rank_mode": "low_vol"},
        "perturb_key": "max_disp_z3",
        "perturb_vals": [-1.0, -1.2, -1.4],
        "perturb_key_2": "min_rs60",
        "perturb_vals_2": [1.0, 3.0, 5.0],
    },
    {
        "id": "TW50_G12_WASHOUT_Z20_22_RF_H10",
        "market": "TW_50_1D",
        "name": "台股50檔｜Gen-12全天候恐慌洗盤右腳反彈(不鎖大盤>200MA) × 費半未崩盤 × 前日Z20≤-2.2＋強錘IBS≥0.60 × 單日限1筆 × 過10日高出場",
        "entry": "entry_g12_panic_washout",
        "exit": "exit_high10",
        "params": {"asset_class": "tw_1d", "min_aux_z3": -1.5, "min_atr_pct": 0.015, "max_atr_pct": 0.055, "max_gap3_pct": 4.0, "prev_z20_max": -2.2, "min_rebound_ibs": 0.60, "exit_target_key": "high10", "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 15, "max_entries_per_day": 1, "rank_mode": "low_vol"},
        "perturb_key": "prev_z20_max",
        "perturb_vals": [-2.0, -2.2, -2.4],
        "perturb_key_2": "min_rebound_ibs",
        "perturb_vals_2": [0.55, 0.60, 0.65],
    },
    # --- Gen-13: Precision Purification on Expanded Tiered Pools (US-100 Vol/RS Floor + Crypto 4H RFOOT/DECOUP + TW-80 + Crypto 1D) ---
    {
        "id": "US100_G13_B2050_BR15_RS8_ATR15_OPEN_H5",
        "market": "US_50_1D",
        "name": "美股100檔｜Gen-13百檔純化版 × 大盤20>50>200MA急跌(SPX RSI2<15) × VIX≤24防突波 × RS≥8%＋波動下限≥1.5%(剔除死防守股) × 領漲排序 × 過5日高出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_high5",
        "params": {"bench_50_gt_200": True, "bench_20_gt_50": True, "max_vix": 24.0, "max_vix_spike": 1.20, "bench_rsi2_max": 15.0, "min_rs60": 8.0, "min_atr_pct": 0.015, "rsi2_max": 25.0, "max_gap3_pct": 3.0, "min_dret3_pct": -5.0, "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 15, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "bench_rsi2_max",
        "perturb_vals": [12.0, 15.0, 18.0],
        "perturb_key_2": "min_rs60",
        "perturb_vals_2": [5.0, 8.0, 11.0],
    },
    {
        "id": "US100_G13_B2050_BR15_RS10_ATR18_OPEN_H5",
        "market": "US_50_1D",
        "name": "美股100檔｜Gen-13百檔強者恆強版 × 大盤多頭排列急跌 × VIX≤24防突波 × RS≥10%＋波動≥1.8%排除財報跳空 × 領漲排序 × 過5日高出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_high5",
        "params": {"bench_50_gt_200": True, "bench_20_gt_50": True, "max_vix": 24.0, "max_vix_spike": 1.20, "bench_rsi2_max": 15.0, "min_rs60": 10.0, "min_atr_pct": 0.018, "rsi2_max": 25.0, "max_gap3_pct": 3.0, "min_dret3_pct": -5.0, "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 15, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "bench_rsi2_max",
        "perturb_vals": [12.0, 15.0, 18.0],
        "perturb_key_2": "min_atr_pct",
        "perturb_vals_2": [0.015, 0.018, 0.021],
    },
    {
        "id": "US100_G13_B2050_BR15_RS8_ATR15_OPEN_H7",
        "market": "US_50_1D",
        "name": "美股100檔｜Gen-13百檔波段延伸版 × 大盤多頭排列急跌 × VIX≤24 × RS≥8%＋波動≥1.5%排除跳空 × 領漲排序 × 過7日高出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_high7",
        "params": {"bench_50_gt_200": True, "bench_20_gt_50": True, "max_vix": 24.0, "max_vix_spike": 1.20, "bench_rsi2_max": 15.0, "min_rs60": 8.0, "min_atr_pct": 0.015, "rsi2_max": 25.0, "max_gap3_pct": 3.0, "min_dret3_pct": -5.0, "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 18, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "bench_rsi2_max",
        "perturb_vals": [12.0, 15.0, 18.0],
        "perturb_key_2": "min_rs60",
        "perturb_vals_2": [5.0, 8.0, 11.0],
    },
    {
        "id": "US100_G13_B2050_BR15_RS8_A15_38_OPEN_H5",
        "market": "US_50_1D",
        "name": "美股100檔｜Gen-13百檔雙邊波動帶(1.5%~3.8%) × 大盤多頭急跌 × RS≥8%排除暴雷股與死魚股 × 領漲排序 × 過5日高出場",
        "entry": "entry_g5_institutional_flush",
        "exit": "exit_high5",
        "params": {"bench_50_gt_200": True, "bench_20_gt_50": True, "max_vix": 24.0, "max_vix_spike": 1.20, "bench_rsi2_max": 15.0, "min_rs60": 8.0, "min_atr_pct": 0.015, "max_atr_pct": 0.038, "rsi2_max": 25.0, "max_gap3_pct": 3.0, "min_dret3_pct": -5.0, "limit_dip_atr": 0.0, "stop_loss_pct": 10.0, "max_hold": 15, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "bench_rsi2_max",
        "perturb_vals": [12.0, 15.0, 18.0],
        "perturb_key_2": "min_rs60",
        "perturb_vals_2": [5.0, 8.0, 11.0],
    },
    {
        "id": "CRYPTO4H_G13_RFOOT_B40_K130_IBS55_S36",
        "market": "CRYPTO_50_4H",
        "name": "加密50檔4H｜Gen-13右腳止跌精煉版 × 前棒24h急殺≥1.30ATR＋當棒收紅IBS≥0.55 × 領漲排序 × 6日線(SMA36)出場",
        "entry": "entry_g12_crypto_4h",
        "exit": "exit_sma36",
        "params": {"regime_mode": "bull", "trigger_mode": "right_foot", "min_breadth50": 0.40, "min_bench_z6": -1.2, "dip_datr": 1.30, "min_rebound_ibs": 0.55, "min_datr_pct": 0.020, "max_datr_pct": 0.12, "exit_target_key": "sma36", "limit_dip_atr": 0.0, "stop_loss_pct": 12.0, "max_hold": 72, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "dip_datr",
        "perturb_vals": [1.20, 1.30, 1.40],
        "perturb_key_2": "min_rebound_ibs",
        "perturb_vals_2": [0.50, 0.55, 0.60],
    },
    {
        "id": "CRYPTO4H_G13_RFOOT_B45_K125_IBS55_S24",
        "market": "CRYPTO_50_4H",
        "name": "加密50檔4H｜Gen-13右腳止跌快收版 × 廣度≥45% × 前棒急殺≥1.25ATR＋當棒IBS≥0.55 × 領漲排序 × 4日線(SMA24)快收",
        "entry": "entry_g12_crypto_4h",
        "exit": "exit_sma24",
        "params": {"regime_mode": "bull", "trigger_mode": "right_foot", "min_breadth50": 0.45, "min_bench_z6": -1.2, "dip_datr": 1.25, "min_rebound_ibs": 0.55, "min_datr_pct": 0.020, "max_datr_pct": 0.12, "exit_target_key": "sma24", "limit_dip_atr": 0.0, "stop_loss_pct": 11.0, "max_hold": 60, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "dip_datr",
        "perturb_vals": [1.15, 1.25, 1.35],
        "perturb_key_2": "min_rebound_ibs",
        "perturb_vals_2": [0.50, 0.55, 0.60],
    },
    {
        "id": "CRYPTO4H_G13_DECOUP_B40_K120_Z12_S36",
        "market": "CRYPTO_50_4H",
        "name": "加密50檔4H｜Gen-13脫鉤復甦擴樣本版(不鎖BTC>200d) × BTC站50d且20d>50d × 廣度≥40% × 強勢幣急殺≥1.20ATR × 6日線出場",
        "entry": "entry_g12_crypto_4h",
        "exit": "exit_sma36",
        "params": {"regime_mode": "decoupled", "min_breadth50": 0.40, "min_bench_z6": -1.2, "dip_datr": 1.20, "min_datr_pct": 0.020, "max_datr_pct": 0.12, "exit_target_key": "sma36", "limit_dip_atr": 0.0, "stop_loss_pct": 12.0, "max_hold": 72, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "dip_datr",
        "perturb_vals": [1.10, 1.20, 1.30],
        "perturb_key_2": "min_breadth50",
        "perturb_vals_2": [0.35, 0.40, 0.45],
    },
    {
        "id": "CRYPTO4H_G13_DECOUP_B40_K120_Z12_S24",
        "market": "CRYPTO_50_4H",
        "name": "加密50檔4H｜Gen-13脫鉤復甦4日快收版(不鎖BTC>200d) × 廣度≥40% × 強勢幣急殺≥1.20ATR × 4日線(SMA24)出場",
        "entry": "entry_g12_crypto_4h",
        "exit": "exit_sma24",
        "params": {"regime_mode": "decoupled", "min_breadth50": 0.40, "min_bench_z6": -1.2, "dip_datr": 1.20, "min_datr_pct": 0.020, "max_datr_pct": 0.12, "exit_target_key": "sma24", "limit_dip_atr": 0.0, "stop_loss_pct": 11.0, "max_hold": 60, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "dip_datr",
        "perturb_vals": [1.10, 1.20, 1.30],
        "perturb_key_2": "min_breadth50",
        "perturb_vals_2": [0.35, 0.40, 0.45],
    },
    {
        "id": "TW80_G13_VN_A50_BZ07_Z09_OPEN_H10",
        "market": "TW_50_1D",
        "name": "台股80檔｜Gen-13擴頻無因次費半背離(TWII≤-0.7σ × SOX-TWII≥+0.9σ) × 個股站50>200MA × 純開盤 × 過10日高出場",
        "entry": "entry_g9_volnorm_sox_lag",
        "exit": "exit_high10",
        "params": {"bench_z3_max": -0.7, "zspread_min": 0.9, "limit_dip_atr": 0.0, "stop_loss_pct": 14.0, "max_hold": 25, "max_entries_per_day": 2, "rank_mode": "oversold"},
        "perturb_key": "bench_z3_max",
        "perturb_vals": [-0.5, -0.7, -0.9],
        "perturb_key_2": "zspread_min",
        "perturb_vals_2": [0.7, 0.9, 1.1],
    },
    {
        "id": "TW80_G13_VN_A50_RS3_BZ08_Z10_OPEN_H10",
        "market": "TW_50_1D",
        "name": "台股80檔｜Gen-13無因次費半背離＋強勢領漲(RS60≥3%) × 80檔中型優選 × 純開盤 × 過10日高出場",
        "entry": "entry_g9_volnorm_sox_lag",
        "exit": "exit_high10",
        "params": {"bench_z3_max": -0.8, "zspread_min": 1.0, "min_rs60": 3.0, "limit_dip_atr": 0.0, "stop_loss_pct": 14.0, "max_hold": 25, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "bench_z3_max",
        "perturb_vals": [-0.6, -0.8, -1.0],
        "perturb_key_2": "zspread_min",
        "perturb_vals_2": [0.8, 1.0, 1.2],
    },
    {
        "id": "CRYPTO50_G13_DECOUP_B45_Z3_13_RS_S5",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜Gen-13脫鉤復甦擴樣本版(不鎖BTC>200MA) × BTC站50MA廣度≥45% × 強勢幣急殺≤-1.3σ × 5MA出場",
        "entry": "entry_g12_crypto_1d",
        "exit": "exit_sma5",
        "params": {"regime_mode": "decoupled", "min_breadth50": 0.45, "min_bench_z3": -1.0, "max_stock_z3": -1.3, "min_atr_pct": 0.020, "max_atr_pct": 0.12, "exit_target_key": "sma5", "limit_dip_atr": 0.0, "stop_loss_pct": 11.0, "max_hold": 14, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "max_stock_z3",
        "perturb_vals": [-1.1, -1.3, -1.5],
        "perturb_key_2": "min_breadth50",
        "perturb_vals_2": [0.40, 0.45, 0.50],
    },
    {
        "id": "CRYPTO50_G13_DECOUP_B40_Z3_14_RS_S7",
        "market": "CRYPTO_50_1D",
        "name": "加密50檔日線｜Gen-13脫鉤復甦波段版(不鎖BTC>200MA) × BTC站50MA廣度≥40% × 強勢幣急殺≤-1.4σ × 7MA出場",
        "entry": "entry_g12_crypto_1d",
        "exit": "exit_sma7",
        "params": {"regime_mode": "decoupled", "min_breadth50": 0.40, "min_bench_z3": -1.0, "max_stock_z3": -1.4, "min_atr_pct": 0.020, "max_atr_pct": 0.12, "exit_target_key": "sma7", "limit_dip_atr": 0.0, "stop_loss_pct": 11.0, "max_hold": 14, "max_entries_per_day": 2, "rank_mode": "rs_leader"},
        "perturb_key": "max_stock_z3",
        "perturb_vals": [-1.2, -1.4, -1.6],
        "perturb_key_2": "min_breadth50",
        "perturb_vals_2": [0.35, 0.40, 0.45],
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


def exit_high7c(k, bars, ind, p) -> bool:
    h7 = ind["high7c"][k]
    return h7 is not None and bars[k].close >= h7


def entry_g5_institutional_flush(i, bars, ind, bench, aux, p) -> bool:
    """
    Gen-5 Institutional Mean-Reversion-in-Uptrend Entry (strictly causal at bar[i] close):
    Supports causal 50-asset breadth (breadth50/breadth200), VIX-spike guard (VIX/VIX_SMA20),
    benchmark Golden Cross (50>200, 20>50), volatility band (min/max ATR%), 3-day flush + IBS,
    Z-Score 20d, and RSI(2) oversold setups.
    """
    bi = bench[i]
    if bi["close"] is None or bi["sma200"] is None or bi["close"] <= bi["sma200"]:
        return False
    if p.get("bench_50_gt_200") and (bi["sma50"] is None or bi["sma50"] <= bi["sma200"]):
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
    if p.get("require_aux_bull") and not bench_bull(aux[i]):
        return False
    if p.get("max_vix") is not None and aux[i]["close"] is not None and aux[i]["close"] > p["max_vix"]:
        return False
    if p.get("max_vix_spike") is not None:
        vc, vs = aux[i]["close"], ind["aux_sma20"][i]
        if vc is not None and vs is not None and vs > 0 and (vc / vs) > p["max_vix_spike"]:
            return False
    if p.get("min_breadth50") is not None and ind["breadth50"][i] < p["min_breadth50"]:
        return False
    if p.get("min_breadth200") is not None and ind["breadth200"][i] < p["min_breadth200"]:
        return False

    b = bars[i]
    s200, s50, atr, r2, r60 = ind["sma200"][i], ind["sma50"][i], ind["atr14"][i], ind["rsi2"][i], ind["ret60d"][i]
    br60 = bi.get("ret60d")
    if None in (s200, s50, atr, r2, r60, br60) or atr <= 0:
        return False
    if b.close <= s200:
        return False
    if p.get("require_50_gt_200", True) and s50 <= s200:
        return False
    if p.get("max_ext200") is not None and (b.close / s200) > p["max_ext200"]:
        return False
    atr_pct = atr / b.close
    if p.get("min_atr_pct") is not None and atr_pct < p["min_atr_pct"]:
        return False
    if p.get("max_atr_pct") is not None and atr_pct > p["max_atr_pct"]:
        return False
    if p.get("min_rs60") is not None and (r60 - br60) < p["min_rs60"]:
        return False
    if p.get("ret3d_max") is not None:
        if ind["ret3d"][i] is None or ind["ret3d"][i] > p["ret3d_max"]:
            return False
    if p.get("z20_max") is not None:
        if ind["z20"][i] is None or ind["z20"][i] > p["z20_max"]:
            return False
    if p.get("rsi2_max") is not None and r2 >= p["rsi2_max"]:
        return False
    if p.get("ibs_max") is not None and ind["ibs"][i] >= p["ibs_max"]:
        return False
    if p.get("bench_rsi2_max") is not None:
        br2 = ind["bench_rsi2"][i]
        if br2 is None or br2 >= p["bench_rsi2_max"]:
            return False
    if p.get("bench_ret3_max") is not None:
        br3 = ind["bench_ret3"][i]
        if br3 is None or br3 > p["bench_ret3_max"]:
            return False
    if p.get("max_gap3_pct") is not None and ind["max_gap3"][i] > p["max_gap3_pct"]:
        return False
    if p.get("min_dret3_pct") is not None and ind["min_dret3"][i] < p["min_dret3_pct"]:
        return False
    return True


def entry_g6_4h_regime(i, bars, ind, bench, aux, p) -> bool:
    """
    Gen-6 4H-Native Institutional Spot Mean-Reversion Entry (100% causally synchronized on 4H bars):
    Uses 4H-native sma1200 (~200d) and sma300 (~50d) on BOTH BTCUSDT 4H and each coin,
    causal 4H 50-coin breadth50/breadth200, volatility cap, and oversold dip (rsi2 / cum_rsi2 / ibs / z20).
    """
    bi = bench[i]
    if bi["close"] is None or bi["sma1200"] is None or bi["close"] <= bi["sma1200"]:
        return False
    if p.get("bench_above_50d") and (bi["sma300"] is None or bi["close"] <= bi["sma300"]):
        return False
    elif p.get("strong_bench") and (bi["sma300"] is None or bi["close"] <= bi["sma300"] * 0.985):
        return False
    if p.get("bench_50d_gt_200d") and (bi["sma300"] is None or bi["sma300"] <= bi["sma1200"]):
        return False
    if p.get("require_aux_bull") and (aux[i]["close"] is None or aux[i]["sma1200"] is None or aux[i]["close"] <= aux[i]["sma1200"]):
        return False
    if p.get("min_breadth50") is not None and ind["breadth50"][i] < p["min_breadth50"]:
        return False
    if p.get("min_breadth200") is not None and ind["breadth200"][i] < p["min_breadth200"]:
        return False

    b = bars[i]
    s1200, s300, s200, atr, r2, r2p = (
        ind["sma1200"][i], ind["sma300"][i], ind["sma200"][i],
        ind["atr14"][i], ind["rsi2"][i], ind["rsi2"][i - 1],
    )
    if None in (s1200, s300, s200, atr, r2, r2p) or atr <= 0:
        return False
    if b.close <= s1200:
        return False
    if p.get("require_50d_gt_200d", True) and s300 <= s1200:
        return False
    if p.get("require_above_200bar") and b.close <= s200:
        return False
    if p.get("max_ext200") is not None and (b.close / s1200) > p["max_ext200"]:
        return False
    atr_pct = atr / b.close
    if p.get("min_atr_pct") is not None and atr_pct < p["min_atr_pct"]:
        return False
    if p.get("max_atr_pct") is not None and atr_pct > p["max_atr_pct"]:
        return False
    if p.get("rsi2_max") is not None and r2 >= p["rsi2_max"]:
        return False
    if p.get("cum_rsi2_max") is not None and ((r2 + r2p) / 2.0) >= p["cum_rsi2_max"]:
        return False
    if p.get("ibs_max") is not None and ind["ibs"][i] >= p["ibs_max"]:
        return False
    if p.get("z20_max") is not None and (ind["z20"][i] is None or ind["z20"][i] > p["z20_max"]):
        return False
    if p.get("ret3d_max") is not None and (ind["ret3d"][i] is None or ind["ret3d"][i] > p["ret3d_max"]):
        return False
    return True


def exit_high7(k, bars, ind, p) -> bool:
    h7 = ind["high7"][k]
    return h7 is not None and bars[k].close > h7


def exit_high10(k, bars, ind, p) -> bool:
    h10 = ind["high10"][k]
    return h10 is not None and bars[k].close > h10


def entry_g8_sox_lead_tw_lag(i, bars, ind, bench, aux, p) -> bool:
    """
    Gen-8 Lean 5-DOF Cross-Market SOX-Lead / TWII-Lag Pure-Open Swing Entry (100% causal):
    1. Benchmark primary bull: close > 200MA & 50MA > 200MA
    2. Aux (^SOX, strictly D-1 closed before TW open) primary bull: close > 200MA
    3. Local benchmark pullback: bench_ret3 <= bench_ret3_max
    4. Cross-market divergence: (aux_ret3 - bench_ret3) >= spread3_min
    5. Stock trend pullback: close > 200MA & 50MA > 200MA (opt close > 50MA) & close < 10MA
    """
    bi, ai = bench[i], aux[i]
    if bi["close"] is None or bi["sma200"] is None or bi["sma50"] is None:
        return False
    if bi["close"] <= bi["sma200"] or bi["sma50"] <= bi["sma200"]:
        return False
    if ai["close"] is None or ai["sma200"] is None or ai["close"] <= ai["sma200"]:
        return False
    br3 = ind["bench_ret3"][i]
    ar3 = ind["aux_ret3"][i]
    if br3 is None or ar3 is None:
        return False
    if br3 > p["bench_ret3_max"] or (ar3 - br3) < p["spread3_min"]:
        return False
    s200, s50, s10 = ind["sma200"][i], ind["sma50"][i], ind["sma10"][i]
    if None in (s200, s50, s10):
        return False
    b = bars[i]
    if p.get("require_above_50") and b.close <= s50:
        return False
    return b.close > s200 and s50 > s200 and b.close < s10


def entry_g9_volnorm_sox_lag(i, bars, ind, bench, aux, p) -> bool:
    """
    Gen-9 Scale-Invariant 5-DOF Volatility-Normalized Cross-Market SOX-Lead / TWII-Lag Entry:
    Dimensionless sigma thresholds remain invariant across 0.5%-2.2% daily volatility regimes.
    1. Benchmark primary bull: close > 200MA & 50MA > 200MA
    2. Aux (^SOX, strictly D-1 closed before TW open) primary bull: close > 200MA
    3. Volatility-normalized local pullback: bench_z3 <= bench_z3_max
    4. Volatility-normalized cross-market divergence: (aux_z3 - bench_z3) >= zspread_min
    5. Stock institutional support pullback: close > 50MA > 200MA & close < 10MA
    """
    bi, ai = bench[i], aux[i]
    if bi["close"] is None or bi["sma200"] is None or bi["sma50"] is None:
        return False
    if bi["close"] <= bi["sma200"] or bi["sma50"] <= bi["sma200"]:
        return False
    if ai["close"] is None or ai["sma200"] is None or ai["close"] <= ai["sma200"]:
        return False
    bz = ind["bench_z3"][i]
    az = ind["aux_z3"][i]
    if bz is None or az is None:
        return False
    if bz > p["bench_z3_max"] or (az - bz) < p["zspread_min"]:
        return False
    s200, s50, s10 = ind["sma200"][i], ind["sma50"][i], ind["sma10"][i]
    if None in (s200, s50, s10):
        return False
    if p.get("min_rs60") is not None:
        r60, br60 = ind["ret60d"][i], bi.get("ret60d")
        if r60 is None or br60 is None or (r60 - br60) < p["min_rs60"]:
            return False
    b = bars[i]
    return b.close > s50 > s200 and b.close < s10


def exit_sma36(k, bars, ind, p) -> bool:
    s36 = ind["sma36"][k]
    return s36 is not None and bars[k].close > s36


def exit_sma42(k, bars, ind, p) -> bool:
    s42 = ind["sma42"][k]
    return s42 is not None and bars[k].close > s42


def entry_g10_4h_volnorm_flush(i, bars, ind, bench, aux, p) -> bool:
    """
    Gen-10 4H Real-Time Multi-Timeframe 24h Liquidation Flush Entry (strictly causal, 5 DOF):
    1. BTCUSDT 4H primary bull alignment: close > sma1200 (200d) & close > sma300*0.985 (50d)
    2. Causal 50-coin breadth >= min_breadth50 (40%)
    3. Native BTCUSDT 24h volatility-normalized stability: bench[i]['z6'] >= min_bench_z6 (no active BTC waterfall)
    4. Coin primary bull & non-parabolic volatility guard: close > sma1200, sma300 > sma1200, ext <= 2.0, datr14/close <= max_datr_pct
    5. 4H real-time detection of 24h idiosyncratic flush: (bars[i-6].close - close) / datr14 >= dip_datr
    """
    if i < 6:
        return False
    bi = bench[i]
    if bi["close"] is None or bi["sma1200"] is None or bi["sma300"] is None:
        return False
    if bi["close"] <= bi["sma1200"] or bi["close"] <= bi["sma300"] * 0.985:
        return False
    if ind["breadth50"][i] < p.get("min_breadth50", 0.40):
        return False
    bz6 = bi.get("z6")
    if bz6 is None or bz6 < p["min_bench_z6"]:
        return False
    s1200, s300, datr = ind["sma1200"][i], ind["sma300"][i], ind["datr14"][i]
    if None in (s1200, s300, datr) or datr <= 0:
        return False
    b = bars[i]
    if b.close <= s1200 or s300 <= s1200:
        return False
    if (b.close / s1200) > p.get("max_ext200", 2.0):
        return False
    if (datr / b.close) > p.get("max_datr_pct", 0.10):
        return False
    return (bars[i - 6].close - b.close) / datr >= p["dip_datr"]


def entry_g11_4h_lean_flush(i, bars, ind, bench, aux, p) -> bool:
    """
    Gen-11 Lean 4H Real-Time Multi-Timeframe 24h Liquidation Flush (PRO Audit #6 Overhaul):
    1. Clean BTCUSDT 4H primary bull: close > sma1200 (200d) & close > sma300 (50d) (zero magic 0.985)
    2. Causal 50-coin breadth >= min_breadth50 (0.40)
    3. Native BTCUSDT 24h volatility-normalized stability: bench[i]['z6'] >= min_bench_z6 (-1.2)
    4. Coin bull + PRO Gate 0 structural fix: close > sma1200 AND strictly close < exit_sma (zero 1-bar above-target churn!)
    5. Economic fee-viability volatility band: min_datr_pct (0.020) <= datr14/close <= max_datr_pct (0.12) (excludes PAXG/dead low-vol)
    6. Real-time 4H detection of 24h idiosyncratic flush: (bars[i-6].close - close) / datr14 >= dip_datr (1.25)
    """
    if i < 6:
        return False
    bi = bench[i]
    if bi["close"] is None or bi["sma1200"] is None or bi["sma300"] is None:
        return False
    if bi["close"] <= bi["sma1200"] or bi["close"] <= bi["sma300"]:
        return False
    if ind["breadth50"][i] < p.get("min_breadth50", 0.40):
        return False
    bz6 = bi.get("z6")
    if bz6 is None or bz6 < p["min_bench_z6"]:
        return False
    s1200, datr = ind["sma1200"][i], ind["datr14"][i]
    ex_ma = ind[p.get("exit_sma_key", "sma36")][i]
    if None in (s1200, datr, ex_ma) or datr <= 0:
        return False
    b = bars[i]
    if b.close <= s1200 or b.close >= ex_ma:
        return False
    datr_pct = datr / b.close
    if datr_pct < p.get("min_datr_pct", 0.020) or datr_pct > p.get("max_datr_pct", 0.12):
        return False
    return (bars[i - 6].close - b.close) / datr >= p["dip_datr"]


def _below_exit_target(i: int, bars: List[Bar], ind: Dict[str, List[Optional[float]]], p: dict) -> bool:
    """PRO Audit #6 Gate 0 invariant: signal bar close must sit strictly below the exit target."""
    key = p.get("exit_target_key")
    if not key:
        return True
    arr = ind.get(key)
    if not arr or i >= len(arr) or arr[i] is None:
        return False
    return bars[i].close < arr[i]


def exit_sma24(k, bars, ind, p) -> bool:
    s24 = ind["sma24"][k]
    return s24 is not None and bars[k].close > s24


def exit_high30(k, bars, ind, p) -> bool:
    h30 = ind["high30"][k]
    return h30 is not None and bars[k].close > h30


def entry_g12_crypto_1d(i, bars, ind, bench, aux, p) -> bool:
    """
    Gen-12 Crypto 1D Pure-Open Orthogonal Families:
    - regime_mode='bull': BTC > SMA200 & BTC > SMA50
    - regime_mode='decoupled': BTC > SMA50 (no 200MA lock) + coin strict SMA50 > SMA200
    - regime_mode='eth_lead': BTC > SMA200 & ETH > SMA50 & (ETH_z3 - BTC_z3) >= min_eth_spread
    - trigger_mode='volnorm_dip' (default) or 'right_foot' (bar[i-1] z3 dip + bar[i] green IBS reclaim)
    """
    if i < 2:
        return False
    bi, ai = bench[i], aux[i]
    rmode = p.get("regime_mode", "bull")
    if bi["close"] is None or bi["sma50"] is None:
        return False
    if rmode == "bull":
        if bi["sma200"] is None or bi["close"] <= bi["sma200"] or bi["close"] <= bi["sma50"]:
            return False
    elif rmode == "decoupled":
        if bi["close"] <= bi["sma50"]:
            return False
    elif rmode == "eth_lead":
        if bi["sma200"] is None or bi["close"] <= bi["sma200"]:
            return False
        if ai["close"] is None or ai["sma50"] is None or ai["close"] <= ai["sma50"]:
            return False
        bz3_e, az3_e = ind["bench_z3"][i], ind["aux_z3"][i]
        if bz3_e is None or az3_e is None or (az3_e - bz3_e) < p["min_eth_spread"]:
            return False
    else:
        return False

    if ind["breadth50"][i] < p.get("min_breadth50", 0.40):
        return False
    bz3 = ind["bench_z3"][i]
    if bz3 is None or bz3 < p.get("min_bench_z3", -1.2):
        return False

    s200, s50, atr = ind["sma200"][i], ind["sma50"][i], ind["atr14"][i]
    if None in (s200, s50, atr) or atr <= 0:
        return False
    b = bars[i]
    if b.close <= s200:
        return False
    if rmode == "decoupled" and s50 <= s200:
        return False
    atr_pct = atr / b.close
    if atr_pct < p.get("min_atr_pct", 0.020) or atr_pct > p.get("max_atr_pct", 0.12):
        return False
    if not _below_exit_target(i, bars, ind, p):
        return False

    tmode = p.get("trigger_mode", "volnorm_dip")
    if tmode == "right_foot":
        pz3 = ind["stock_z3"][i - 1]
        if pz3 is None or pz3 > p["prev_z3_max"]:
            return False
        return b.close > bars[i - 1].close and ind["ibs"][i] >= p["min_rebound_ibs"]
    sz3 = ind["stock_z3"][i]
    return sz3 is not None and sz3 <= p["max_stock_z3"]


def entry_g12_crypto_4h(i, bars, ind, bench, aux, p) -> bool:
    """
    Gen-12 Crypto 4H Orthogonal Families:
    - regime_mode='bull': BTC > SMA1200 (200d) & BTC > SMA300 (50d)
    - regime_mode='decoupled': BTC > SMA300 & SMA120 > SMA300 (no 200d lock) + coin SMA300 > SMA1200
    - regime_mode='eth_lead': BTC bull + ETH > SMA300 & ETH_z6 >= min_aux_z6
    - trigger_mode='flush' (default) or 'right_foot' (bar[i-1] 24h flush + bar[i] stabilization)
    """
    if i < 7:
        return False
    bi, ai = bench[i], aux[i]
    rmode = p.get("regime_mode", "bull")
    if bi["close"] is None or bi["sma300"] is None:
        return False
    if rmode == "bull":
        if bi["sma1200"] is None or bi["close"] <= bi["sma1200"] or bi["close"] <= bi["sma300"]:
            return False
    elif rmode == "decoupled":
        if bi["sma120"] is None or bi["close"] <= bi["sma300"] or bi["sma120"] <= bi["sma300"]:
            return False
    elif rmode == "eth_lead":
        if bi["sma1200"] is None or bi["close"] <= bi["sma1200"] or bi["close"] <= bi["sma300"]:
            return False
        if ai["close"] is None or ai["sma300"] is None or ai["close"] <= ai["sma300"]:
            return False
        az6 = ind["aux_z6"][i]
        if az6 is None or az6 < p["min_aux_z6"]:
            return False
    else:
        return False

    if ind["breadth50"][i] < p.get("min_breadth50", 0.40):
        return False
    bz6 = bi.get("z6")
    if bz6 is None or bz6 < p["min_bench_z6"]:
        return False

    s1200, s300, datr = ind["sma1200"][i], ind["sma300"][i], ind["datr14"][i]
    if None in (s1200, s300, datr) or datr <= 0:
        return False
    b = bars[i]
    if b.close <= s1200:
        return False
    if rmode == "decoupled" and s300 <= s1200:
        return False
    datr_pct = datr / b.close
    if datr_pct < p.get("min_datr_pct", 0.020) or datr_pct > p.get("max_datr_pct", 0.12):
        return False
    if not _below_exit_target(i, bars, ind, p):
        return False

    tmode = p.get("trigger_mode", "flush")
    if tmode == "right_foot":
        pdatr = ind["datr14"][i - 1]
        if pdatr is None or pdatr <= 0:
            return False
        if (bars[i - 7].close - bars[i - 1].close) / pdatr < p["dip_datr"]:
            return False
        return b.close > bars[i - 1].close and ind["ibs"][i] >= p["min_rebound_ibs"]
    return (bars[i - 6].close - b.close) / datr >= p["dip_datr"]


def entry_g12_equity_1d(i, bars, ind, bench, aux, p) -> bool:
    """
    Gen-12 US/TW Equity Pure-Open Orthogonal Families:
    - regime_mode: 'bull' (bench > 200 & 50>200), 'decoupled' (bench > 50 & breadth50 >= min),
                   'vix_cool' (bench > 200 & aux_ret3 <= max_aux_ret3)
    - trigger_mode: 'volnorm_dip', 'right_foot', 'dispersion', 'rsi2_dip', 'sox_spread'
    """
    if i < 2:
        return False
    bi, ai = bench[i], aux[i]
    rmode = p.get("regime_mode", "bull")
    if bi["close"] is None or bi["sma50"] is None or bi["sma200"] is None:
        return False
    if rmode == "bull":
        if bi["close"] <= bi["sma200"] or bi["sma50"] <= bi["sma200"]:
            return False
    elif rmode == "decoupled":
        if bi["close"] <= bi["sma50"] or ind["breadth50"][i] < p.get("min_breadth50", 0.45):
            return False
    elif rmode == "vix_cool":
        ar3 = ind["aux_ret3"][i]
        if bi["close"] <= bi["sma200"] or ar3 is None or ar3 > p.get("max_aux_ret3", 0.0):
            return False
    else:
        return False

    if p.get("require_aux_bull") and not bench_bull(ai):
        return False
    if p.get("require_aux_50") and (ai["close"] is None or ai["sma50"] is None or ai["close"] <= ai["sma50"]):
        return False
    if p.get("max_vix") is not None and ai["close"] is not None and ai["close"] > p["max_vix"]:
        return False
    if p.get("max_vix_spike") is not None:
        vc, vs = ai["close"], ind["aux_sma20"][i]
        if vc is not None and vs is not None and vs > 0 and (vc / vs) > p["max_vix_spike"]:
            return False
    if p.get("min_bench_z3") is not None:
        bz3_min = ind["bench_z3"][i]
        if bz3_min is None or bz3_min < p["min_bench_z3"]:
            return False

    s200, s50, atr, r60 = ind["sma200"][i], ind["sma50"][i], ind["atr14"][i], ind["ret60d"][i]
    br60 = bi.get("ret60d")
    if None in (s200, s50, atr, r60, br60) or atr <= 0:
        return False
    b = bars[i]
    if b.close <= s50 or s50 <= s200:
        return False
    atr_pct = atr / b.close
    if p.get("min_atr_pct") is not None and atr_pct < p["min_atr_pct"]:
        return False
    if p.get("max_atr_pct") is not None and atr_pct > p["max_atr_pct"]:
        return False
    if p.get("min_rs60") is not None and (r60 - br60) < p["min_rs60"]:
        return False
    if p.get("max_gap3_pct") is not None and ind["max_gap3"][i] > p["max_gap3_pct"]:
        return False
    if not _below_exit_target(i, bars, ind, p):
        return False

    tmode = p.get("trigger_mode", "volnorm_dip")
    if tmode == "volnorm_dip":
        sz3 = ind["stock_z3"][i]
        return sz3 is not None and sz3 <= p["max_stock_z3"]
    if tmode == "right_foot":
        pz3 = ind["stock_z3"][i - 1]
        if pz3 is None or pz3 > p["prev_z3_max"]:
            return False
        return b.close > bars[i - 1].close and ind["ibs"][i] >= p["min_rebound_ibs"]
    if tmode == "dispersion":
        sz3, bz3 = ind["stock_z3"][i], ind["bench_z3"][i]
        if sz3 is None or bz3 is None:
            return False
        return (sz3 - bz3) <= p["max_disp_z3"]
    if tmode == "rsi2_dip":
        r2 = ind["rsi2"][i]
        return r2 is not None and r2 < p["rsi2_max"]
    if tmode == "sox_spread":
        bz3, az3 = ind["bench_z3"][i], ind["aux_z3"][i]
        if bz3 is None or az3 is None:
            return False
        return bz3 <= p["bench_z3_max"] and (az3 - bz3) >= p["zspread_min"]
    return False


def entry_g12_panic_washout(i, bars, ind, bench, aux, p) -> bool:
    """
    Gen-12 All-Weather Capitulation Exhaustion + Right-Foot Hammer Reclaim (No 200MA bull lock):
    Tests whether ultra-selective panic exhaustion + hammer stabilization can achieve >=70% WR
    across bull/neutral/bear regimes while strictly capping 2022 Intraday-Low MTM MDD <= 12%.
    """
    if i < 2:
        return False
    ac = p.get("asset_class", "us_1d")
    bi, ai = bench[i], aux[i]
    b = bars[i]

    if ac == "crypto_1d":
        bz = ind["bench_z3"][i]
        atr = ind["atr14"][i]
        if bz is None or bz < p.get("min_bench_z", -1.5) or atr is None or atr <= 0:
            return False
        atr_pct = atr / b.close
        if atr_pct < p.get("min_atr_pct", 0.025) or atr_pct > p.get("max_atr_pct", 0.12):
            return False
    elif ac == "crypto_4h":
        if i < 7:
            return False
        bz = bi.get("z6")
        datr = ind["datr14"][i]
        pdatr = ind["datr14"][i - 1]
        if bz is None or bz < p.get("min_bench_z", -1.5) or datr is None or datr <= 0 or pdatr is None or pdatr <= 0:
            return False
        datr_pct = datr / b.close
        if datr_pct < p.get("min_datr_pct", 0.025) or datr_pct > p.get("max_datr_pct", 0.12):
            return False
        if p.get("dip_datr_prev") is not None:
            if (bars[i - 7].close - bars[i - 1].close) / pdatr < p["dip_datr_prev"]:
                return False
    elif ac == "us_1d":
        if p.get("max_vix") is not None and ai["close"] is not None and ai["close"] > p["max_vix"]:
            return False
        if p.get("max_vix_spike") is not None:
            vc, vs = ai["close"], ind["aux_sma20"][i]
            if vc is not None and vs is not None and vs > 0 and (vc / vs) > p["max_vix_spike"]:
                return False
        if p.get("max_gap3_pct") is not None and ind["max_gap3"][i] > p["max_gap3_pct"]:
            return False
    elif ac == "tw_1d":
        az3 = ind["aux_z3"][i]
        atr = ind["atr14"][i]
        if az3 is None or az3 < p.get("min_aux_z3", -1.5) or atr is None or atr <= 0:
            return False
        atr_pct = atr / b.close
        if atr_pct < p.get("min_atr_pct", 0.015) or atr_pct > p.get("max_atr_pct", 0.055):
            return False
        if p.get("max_gap3_pct") is not None and ind["max_gap3"][i] > p["max_gap3_pct"]:
            return False
    else:
        return False

    pz20 = ind["z20"][i - 1]
    if pz20 is None or pz20 > p["prev_z20_max"]:
        return False
    if not _below_exit_target(i, bars, ind, p):
        return False
    return b.close > b.open and b.close > bars[i - 1].close and ind["ibs"][i] >= p["min_rebound_ibs"]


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
    "entry_g5_institutional_flush": entry_g5_institutional_flush,
    "entry_g6_4h_regime": entry_g6_4h_regime,
    "entry_g8_sox_lead_tw_lag": entry_g8_sox_lead_tw_lag,
    "entry_g9_volnorm_sox_lag": entry_g9_volnorm_sox_lag,
    "entry_g10_4h_volnorm_flush": entry_g10_4h_volnorm_flush,
    "entry_g11_4h_lean_flush": entry_g11_4h_lean_flush,
    "entry_g12_crypto_1d": entry_g12_crypto_1d,
    "entry_g12_crypto_4h": entry_g12_crypto_4h,
    "entry_g12_equity_1d": entry_g12_equity_1d,
    "entry_g12_panic_washout": entry_g12_panic_washout,
    "exit_sma5": exit_sma5,
    "exit_sma7": exit_sma7,
    "exit_sma10": exit_sma10,
    "exit_sma20": exit_sma20,
    "exit_sma24": exit_sma24,
    "exit_sma36": exit_sma36,
    "exit_sma42": exit_sma42,
    "exit_prev_high": exit_prev_high,
    "exit_high3": exit_high3,
    "exit_high5": exit_high5,
    "exit_high7": exit_high7,
    "exit_high7c": exit_high7c,
    "exit_high10": exit_high10,
    "exit_high30": exit_high30,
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


def evaluate_strict_verdict_v33(
    market: str,
    m_3yr: dict,
    p5_3yr: dict,
    stress_2x: dict,
    bear_2022_p5: dict,
    per_slice: Dict[str, dict],
    m_2024: dict,
    m_full: dict,
    p5_full: dict,
    p5_2026: dict,
    plateau_2d: dict,
    signal_alpha_wr: float,
    symbols_loaded: int,
    core14_3yr_2x: Optional[dict] = None,
    core14_full_2x: Optional[dict] = None,
    target_count: int = 50,
) -> Tuple[str, str]:
    """
    v3.3 Institutional 14-Gate Anti-Cheating Verdict Engine (Incorporating ALL PRO Devil Auditor Fixes):
      1. Universe coverage >= 70% of target pool (US >=70/100, TW >=56/80, Crypto >=35/50)
      2. 3yr non-contiguous (21/23/25) Raw: n >= 60, WR >= 70.0%, PF >= 1.60, Exp > 0
      3. Anti-Martingale Payoff >= 0.55 (min_signal_exit_gain_pct permanently banned)
      4. True Ex-Ante 5-Slot Portfolio (3yr, max_entries_per_day cap): n >= 40, WR >= 68.0%, PF >= 1.60, Intraday-Low MTM MDD <= 15.0%
      5. 2x Severe Slippage Stress (3yr): Exp > 0, PF >= 1.25
      6. 2022 Bear Market Stress (Ex-Ante 5-Slot Intraday-Low MTM): MDD <= 12.0%
      7. Monkey Random-Entry Baseline Alpha: >= +5.0% WR above random entry
      8. Per-Year Integrity (21/23/25): EVERY ONE of 3 years MUST have n >= 8, WR >= 60%, PF >= 1.15, Exp > 0; >=2 years WR >= 68%
      9. Anti-Jump-Year 2024 Bridge Check: n >= 8, WR >= 58.0%, PF >= 1.15, Exp > 0
     10. Full Multi-Year History: n >= 100, WR >= 67.0%, PF >= 1.50, Ex-Ante Intraday-Low MTM MDD <= 18.0%
     11. Ex-Ante 5-Slot 2026 Live OOS + Anti-Clustering Lock:
         Fail if p5_2026 n >= 10 & (WR < 62% or PF < 1.20);
         Require p5_2026 n >= 20, unique_entry_days >= 10, unique_entry_months >= 3, WR >= 65%, PF >= 1.30 else PENDING_OOS_SAMPLE
     12. True Active 3x3 Ex-Ante 5-Slot 2D Plateau: >= 7/9 cells (77.8%) with WR >= 68% & PF >= 1.60, worst WR >= 64% & PF >= 1.35, no dead axes
     13. Crypto Core-14 Majors (Ex-PAXG) Anti-Survivorship Gate: 3yr n >= 15, BOTH 3yr & Full 2x-slippage PF >= 1.30
     14. Trade-Set Deduplication applied when registering usableStrategiesByMarket
    """
    reasons = []
    min_cov = max(35, int(math.ceil(target_count * 0.70)))
    if symbols_loaded < min_cov:
        reasons.append(f"有效載入標的僅 {symbols_loaded}/{target_count} 檔 (<{min_cov})")
    if m_3yr["trades"] < 60:
        reasons.append(f"3年樣本僅 {m_3yr['trades']} 筆 (<60)")
    if m_3yr["win_rate_pct"] < 70.0:
        reasons.append(f"3年全訊號勝率 {m_3yr['win_rate_pct']}% (<70%)")
    if m_3yr["expectancy_pct"] <= 0 or m_3yr["profit_factor"] < 1.60:
        reasons.append(f"3年 PF={m_3yr['profit_factor']} (<1.60) / Exp={m_3yr['expectancy_pct']}%")
    if m_3yr.get("payoff_ratio", 0.0) < 0.55:
        reasons.append(f"盈虧比過低 ({m_3yr.get('payoff_ratio', 0.0):.2f} < 0.55)，防範小賺大賠凹單")

    # Gate 4: True Ex-Ante 5-slot portfolio + Intraday-Low MTM MDD
    if p5_3yr["trades"] < 40:
        reasons.append(f"Ex-Ante 5檔組合樣本僅 {p5_3yr['trades']} 筆 (<40)")
    elif p5_3yr["win_rate_pct"] < 68.0 or p5_3yr["profit_factor"] < 1.60 or p5_3yr["max_drawdown_pct"] > 15.0:
        reasons.append(
            f"Ex-Ante 5檔組合不達標 (WR {p5_3yr['win_rate_pct']}%, PF {p5_3yr['profit_factor']}, Intraday MTM MDD {p5_3yr['max_drawdown_pct']}%)"
        )

    # Gate 5: 2x Severe Slippage Stress
    if stress_2x["expectancy_pct"] <= 0 or stress_2x["profit_factor"] < 1.25:
        reasons.append(f"2x嚴苛滑價壓力失敗 (PF {stress_2x['profit_factor']}, Exp {stress_2x['expectancy_pct']}%)")

    # Gate 6: 2022 Bear Market Stress (Ex-Ante Intraday-Low MTM MDD)
    if bear_2022_p5["max_drawdown_pct"] > 12.0:
        reasons.append(f"2022大熊市濾網失靈 (Intraday MTM MDD {bear_2022_p5['max_drawdown_pct']}% > 12%)")

    # Gate 7: Signal Alpha vs Monkey Random Baseline
    if signal_alpha_wr < 5.0:
        reasons.append(f"超額勝率 vs 隨機買進僅 {signal_alpha_wr:+.1f}% (<+5%)")

    # Gate 8: Per-Year Integrity — NO skipping sparse years (every year >= 8 trades!)
    all_3_slices = [per_slice[s["id"]] for s in NON_CONTIGUOUS_SLICES]
    sparse_yrs = [s["id"] for s in NON_CONTIGUOUS_SLICES if per_slice[s["id"]]["trades"] < 8]
    if sparse_yrs:
        reasons.append(f"跨年度樣本覆蓋不足 ({','.join(sparse_yrs)} < 8筆)")
    else:
        min_slice_wr = min(x["win_rate_pct"] for x in all_3_slices)
        min_slice_pf = min(x["profit_factor"] for x in all_3_slices)
        min_slice_exp = min(x["expectancy_pct"] for x in all_3_slices)
        strong_slices = sum(1 for x in all_3_slices if x["win_rate_pct"] >= 68.0)
        if min_slice_wr < 60.0:
            reasons.append(f"單一年度最低勝率 {min_slice_wr}% (<60%)")
        if min_slice_pf < 1.15 or min_slice_exp <= 0:
            reasons.append(f"單一年度盈虧崩壞 (最低 PF {min_slice_pf} < 1.15 / Exp {min_slice_exp}%)")
        if strong_slices < 2:
            reasons.append(f"僅 {strong_slices}/3 年 ≥68% 勝率")

    # Gate 9: Anti-Jump-Year 2024 Bridge Check
    if m_2024["trades"] < 8:
        reasons.append(f"2024防跳年樣本不足 (n={m_2024['trades']} < 8)")
    elif m_2024["win_rate_pct"] < 58.0 or m_2024["profit_factor"] < 1.15 or m_2024["expectancy_pct"] <= 0:
        reasons.append(
            f"2024跳年防禦失敗 (WR {m_2024['win_rate_pct']}%, PF {m_2024['profit_factor']}, n={m_2024['trades']})"
        )

    # Gate 10: Full Multi-Year History
    if m_full["trades"] < 100 or m_full["win_rate_pct"] < 67.0 or m_full["profit_factor"] < 1.50 or p5_full["max_drawdown_pct"] > 18.0:
        reasons.append(
            f"全歷史長週期不達標 (n={m_full['trades']}, WR {m_full['win_rate_pct']}%, PF {m_full['profit_factor']}, Intraday MTM MDD {p5_full['max_drawdown_pct']}%)"
        )

    # Gate 11a: Ex-Ante 5-Slot 2026 OOS Failure Check
    if p5_2026["trades"] >= 10 and (p5_2026["win_rate_pct"] < 62.0 or p5_2026["profit_factor"] < 1.20):
        reasons.append(
            f"Ex-Ante 2026 OOS 崩退 (WR {p5_2026['win_rate_pct']}%, PF {p5_2026['profit_factor']}, n={p5_2026['trades']})"
        )

    # Gate 12: True Active 3x3 Ex-Ante 5-Slot 2D Plateau
    p_cells = plateau_2d.get("cells", [])
    pass_cnt = plateau_2d.get("pass_count", 0)
    total_cnt = len(p_cells)
    min_plat_wr = plateau_2d.get("min_wr", 0.0)
    min_plat_pf = plateau_2d.get("min_pf", 0.0)
    if not plateau_2d.get("both_axes_active", False):
        reasons.append("2D高原檢核失敗（偵測到無效死參數軸，嚴禁假聯合壓測）")
    elif total_cnt < 9 or pass_cnt < 7 or min_plat_wr < 64.0 or min_plat_pf < 1.35:
        reasons.append(
            f"真Ex-Ante 3×3高原不穩 ({pass_cnt}/{total_cnt} 格達68%/1.60，最低 WR {min_plat_wr}%, PF {min_plat_pf})"
        )

    # Gate 13: Crypto Core-14 Majors Anti-Survivorship Gate
    if market.startswith("CRYPTO_"):
        if not core14_3yr_2x or not core14_full_2x:
            reasons.append("缺少 Core-14 主流老幣對照數據")
        elif core14_3yr_2x["trades"] < 15 or core14_3yr_2x["profit_factor"] < 1.30 or core14_full_2x["profit_factor"] < 1.30:
            reasons.append(
                f"Core-14 主流老幣 2x滑價未達標 (3yr n={core14_3yr_2x['trades']} PF={core14_3yr_2x['profit_factor']}, Full PF={core14_full_2x['profit_factor']} < 1.30)"
            )

    if not reasons:
        # Gate 11b: Ex-Ante 5-Slot OOS Anti-Clustering Sample Lock
        if (
            p5_2026["trades"] < 20
            or p5_2026.get("unique_entry_days", 0) < 10
            or p5_2026.get("unique_entry_months", 0) < 3
        ):
            return (
                "PENDING_OOS_SAMPLE",
                f"⏳ 通過其餘 13 關（3年 WR {m_3yr['win_rate_pct']}% / 全歷史 {m_full['win_rate_pct']}% / 3×3高原 {pass_cnt}/9），但 Ex-Ante 2026 OOS 僅 {p5_2026['trades']}筆 / {p5_2026.get('unique_entry_days',0)}獨立日 / {p5_2026.get('unique_entry_months',0)}月（須≥20筆且≥10獨立日且≥3個月）",
            )
        if p5_2026["win_rate_pct"] < 65.0 or p5_2026["profit_factor"] < 1.30:
            return (
                "NEAR_TARGET_ITERATE",
                f"Ex-Ante 2026 OOS 樣本達標但強度不足 (WR {p5_2026['win_rate_pct']}% < 65% 或 PF {p5_2026['profit_factor']} < 1.30)",
            )
        return (
            "USABLE_VERIFIED_70",
            f"🏆 通過 v3.3 全部 14 關反作弊鐵律！3年 WR {m_3yr['win_rate_pct']}% / Ex-Ante 5檔 {p5_3yr['win_rate_pct']}% (Intraday MTM {p5_3yr['max_drawdown_pct']}%) / 全歷史 {m_full['win_rate_pct']}% (PF {m_full['profit_factor']}) / 3×3高原 {pass_cnt}/9 / Ex-Ante 2026 OOS {p5_2026['win_rate_pct']}% (n={p5_2026['trades']}, {p5_2026['unique_entry_days']}日/{p5_2026['unique_entry_months']}月)",
        )

    if m_3yr["win_rate_pct"] >= 66.0 and m_3yr["profit_factor"] >= 1.50 and stress_2x["expectancy_pct"] > 0:
        return ("NEAR_TARGET_ITERATE", "；".join(reasons))
    return ("REJECT_CONTINUE_SEARCH", "；".join(reasons))


# ---------------------------------------------------------------------------
# Universe Loader (1D + 4H Native Synchronized)
# ---------------------------------------------------------------------------

def load_market_universe(market_key: str) -> dict:
    is_4h = False
    if market_key == "TW_50_1D":
        symbols, bench_sym, aux_sym = TW_50_SYMBOLS, "^TWII", "^SOX"
        fetcher = lambda s: fetch_yahoo_daily(s, "10y")
        label = UNIVERSE_TIER_CONFIG["TW_50_1D"]["label"]
        min_bars = 220
    elif market_key == "US_50_1D":
        symbols, bench_sym, aux_sym = US_50_SYMBOLS, "^GSPC", "^VIX"
        fetcher = lambda s: fetch_yahoo_daily(s, "10y")
        label = UNIVERSE_TIER_CONFIG["US_50_1D"]["label"]
        min_bars = 220
    elif market_key == "CRYPTO_50_1D":
        symbols, bench_sym, aux_sym = CRYPTO_50_SYMBOLS, "BTCUSDT", "ETHUSDT"
        fetcher = lambda s: fetch_binance_klines(s, "1d", 2600)
        label = UNIVERSE_TIER_CONFIG["CRYPTO_50_1D"]["label"]
        min_bars = 220
    elif market_key == "CRYPTO_50_4H":
        symbols, bench_sym, aux_sym = CRYPTO_50_SYMBOLS, "BTCUSDT", "ETHUSDT"
        fetcher = lambda s: fetch_binance_klines(s, "4h", 14000)
        label = UNIVERSE_TIER_CONFIG["CRYPTO_50_4H"]["label"]
        min_bars = 1250
        is_4h = True
    else:
        raise ValueError(f"Unknown market {market_key}")

    print(f"[DATA] Loading {market_key}: benchmark={bench_sym}, aux={aux_sym}, pool={len(symbols)} symbols...")
    bench_bars = fetcher(bench_sym)
    aux_bars = fetcher(aux_sym)

    sym_data: Dict[str, dict] = {}
    date_set = set()

    def _fetch_one(sym: str):
        try:
            return sym, fetcher(sym)
        except Exception:
            return sym, []

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for sym, bars in ex.map(_fetch_one, symbols):
            if len(bars) >= min_bars:
                d2i = {b.dt: idx for idx, b in enumerate(bars)}
                date_set.update(d2i.keys())
                sym_data[sym] = {
                    "bars": bars,
                    "date_to_idx": d2i,
                    "ind": precompute_indicators(bars),
                    "bench": align_series(bars, bench_bars, vol_floor=0.3),
                    "aux": align_series(bars, aux_bars, vol_floor=0.5),
                }

    # Strictly causal bar[i] 50-asset universe breadth & Gen-5/6 rolling features
    b50_key = "sma300" if is_4h else "sma50"
    b200_key = "sma1200" if is_4h else "sma200"
    date_breadth: Dict[str, List[int]] = {}
    for sym, sdata in sym_data.items():
        bars, ind = sdata["bars"], sdata["ind"]
        s50_arr, s200_arr = ind[b50_key], ind[b200_key]
        for idx, b in enumerate(bars):
            d = b.dt
            st = date_breadth.setdefault(d, [0, 0, 0, 0])
            if s50_arr[idx] is not None:
                st[1] += 1
                if b.close > s50_arr[idx]:
                    st[0] += 1
            if s200_arr[idx] is not None:
                st[3] += 1
                if b.close > s200_arr[idx]:
                    st[2] += 1
    b50_map = {d: (v[0] / v[1] if v[1] >= 10 else 0.5) for d, v in date_breadth.items()}
    b200_map = {d: (v[2] / v[3] if v[3] >= 10 else 0.5) for d, v in date_breadth.items()}

    for sym, sdata in sym_data.items():
        bars, ind, aux = sdata["bars"], sdata["ind"], sdata["aux"]
        n = len(bars)
        closes = [b.close for b in bars]
        ind["breadth50"] = [b50_map.get(b.dt, 0.5) for b in bars]
        ind["breadth200"] = [b200_map.get(b.dt, 0.5) for b in bars]
        ret3d, z20, high7c, aux_sma20 = [None] * n, [None] * n, [None] * n, [None] * n
        for k in range(n):
            if k >= 3 and closes[k - 3] > 0:
                ret3d[k] = (closes[k] / closes[k - 3] - 1.0) * 100.0
            if k >= 7:
                high7c[k] = max(closes[k - 6 : k + 1])
            if k >= 20:
                w = closes[k - 19 : k + 1]
                mu = sum(w) / 20.0
                sd = (sum((x - mu) ** 2 for x in w) / 20.0) ** 0.5
                z20[k] = (closes[k] - mu) / sd if sd > 1e-9 else 0.0
                av = [aux[j]["close"] for j in range(k - 19, k + 1) if aux[j]["close"] is not None]
                if len(av) >= 15:
                    aux_sma20[k] = sum(av) / len(av)
        ind["ret3d"] = ret3d
        ind["z20"] = z20
        ind["high7c"] = high7c
        ind["aux_sma20"] = aux_sma20
        bench = sdata["bench"]
        b_closes = [x["close"] for x in bench]
        ind["bench_rsi2"] = calc_rsi_wilder([c if c is not None else 0.0 for c in b_closes], 2)
        # PRO Audit #5 Gate 0: strictly native trading-day ret3 & z3 from align_series
        ind["bench_ret3"] = [x["ret3"] for x in bench]
        ind["aux_ret3"] = [x["ret3"] for x in aux]
        ind["bench_z3"] = [x["z3"] for x in bench]
        ind["aux_z3"] = [x["z3"] for x in aux]
        max_gap3, min_dret3 = [0.0] * n, [0.0] * n
        high5, high7, high10 = [None] * n, [None] * n, [None] * n
        stock_z3: List[Optional[float]] = [None] * n
        highs = [b.high for b in bars]
        s_dret: List[Optional[float]] = [
            ((closes[k] / closes[k - 1] - 1.0) * 100.0) if k >= 1 and closes[k - 1] > 0 else None
            for k in range(n)
        ]
        sq3 = math.sqrt(3.0)
        for k in range(3, n):
            if k >= 5:
                high5[k] = max(highs[k - 5 : k])
            if k >= 7:
                high7[k] = max(highs[k - 7 : k])
            if k >= 10:
                high10[k] = max(highs[k - 10 : k])
            if k >= 25 and ret3d[k] is not None:
                w = [x for x in s_dret[k - 19 : k + 1] if x is not None]
                if len(w) >= 15:
                    vol = max(0.3, (sum(x * x for x in w) / len(w)) ** 0.5)
                    stock_z3[k] = ret3d[k] / (vol * sq3)
            gaps, drets = [], []
            for j in range(k - 2, k + 1):
                pc = bars[j - 1].close
                if pc > 0:
                    gaps.append(abs(bars[j].open / pc - 1.0) * 100.0)
                    drets.append((bars[j].close / pc - 1.0) * 100.0)
            if gaps:
                max_gap3[k] = max(gaps)
            if drets:
                min_dret3[k] = min(drets)
        ind["high5"] = high5
        ind["high7"] = high7
        ind["high10"] = high10
        ind["stock_z3"] = stock_z3
        ind["max_gap3"] = max_gap3
        ind["min_dret3"] = min_dret3
        if is_4h:
            ind["sma24"] = calc_sma(closes, 24)
            ind["sma36"] = calc_sma(closes, 36)
            ind["sma42"] = calc_sma(closes, 42)
            ind["bench_z6"] = [x["z6"] for x in bench]
            ind["aux_z6"] = [x["z6"] for x in aux]
            high30: List[Optional[float]] = [None] * n
            for k in range(30, n):
                high30[k] = max(highs[k - 30 : k])
            ind["high30"] = high30
            lows = [b.low for b in bars]
            tr6: List[Optional[float]] = [None] * n
            datr14: List[Optional[float]] = [None] * n
            for k in range(6, n):
                hi6 = max(highs[k - 5 : k + 1])
                lo6 = min(lows[k - 5 : k + 1])
                pc6 = closes[k - 6]
                tr6[k] = max(hi6 - lo6, abs(hi6 - pc6), abs(lo6 - pc6))
                if k >= 90:
                    vals = [tr6[k - 6 * j] for j in range(14) if tr6[k - 6 * j] is not None]
                    if len(vals) == 14:
                        datr14[k] = sum(vals) / 14.0
            ind["datr14"] = datr14

    slice_coverage = {}
    all_slices = NON_CONTIGUOUS_SLICES + [BEAR_STRESS_SLICE, BRIDGE_2024_SLICE, LATEST_OOS_SLICE, HIST_PRE2021_SLICE]
    for sl in all_slices:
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
        "all_dates": sorted(date_set),
        "data": sym_data,
    }


def _resolve_active_2d_axes(hyp: dict) -> Tuple[str, List[float], str, List[float]]:
    """Return 2 ACTIVE perturbation axes (never dead `max_hold`) for true 3x3 Ex-Ante 2D plateau."""
    k1 = hyp["perturb_key"]
    v1 = list(hyp["perturb_vals"])
    if hyp.get("perturb_key_2") and hyp.get("perturb_vals_2"):
        return k1, v1, hyp["perturb_key_2"], list(hyp["perturb_vals_2"])
    p = hyp["params"]
    candidate_keys = [
        "rsi2_max", "cum_rsi2_max", "limit_dip_atr", "min_breadth50", "ibs_max",
        "max_atr_pct", "ret3d_max", "z20_max", "atr_dip_min", "atr_dip_mult",
        "rsi2_thresh", "max_ibs", "bb_mult", "stop_loss_pct",
    ]
    k2 = next((ck for ck in candidate_keys if ck != k1 and p.get(ck) is not None and p[ck] != 0), None)
    if k2 is None:
        k2 = "stop_loss_pct"
    base2 = float(p.get(k2, 9.0))
    if k2 == "min_breadth50":
        v2 = [round(max(0.15, base2 - 0.05), 3), round(base2, 3), round(min(0.85, base2 + 0.05), 3)]
    elif k2 == "limit_dip_atr":
        v2 = [round(max(0.1, base2 - 0.1), 3), round(base2, 3), round(base2 + 0.1, 3)]
    else:
        v2 = [round(base2 * 0.85, 4), round(base2, 4), round(base2 * 1.15, 4)]
    return k1, v1, k2, v2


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
    slice_set_3yr = set(slice_ids)
    full_slice_set = slice_set_3yr | {
        BEAR_STRESS_SLICE["id"], BRIDGE_2024_SLICE["id"], LATEST_OOS_SLICE["id"], HIST_PRE2021_SLICE["id"]
    }

    trades_3yr = [t for t in all_trades if t.slice_id in slice_set_3yr]
    trades_2024 = [t for t in all_trades if t.slice_id == BRIDGE_2024_SLICE["id"]]
    trades_2026 = [t for t in all_trades if t.slice_id == LATEST_OOS_SLICE["id"]]
    trades_full = [t for t in all_trades if t.slice_id in full_slice_set]

    m_3yr = compute_metrics(trades_3yr, use_stress_cost=False, slot_weight=0.15)
    stress_2x = compute_metrics(trades_3yr, use_stress_cost=True, slot_weight=0.15)
    m_2024 = compute_metrics(trades_2024, use_stress_cost=False, slot_weight=0.15)
    m_2026 = compute_metrics(trades_2026, use_stress_cost=False, slot_weight=0.15)
    m_full = compute_metrics(trades_full, use_stress_cost=False, slot_weight=0.15)

    # True Ex-Ante 5-Slot Resting-Order Portfolio + Intraday-Low MTM MDD
    ex_ante_signals = collect_ex_ante_signals(universe, entry_fn, params)
    p5_3yr = simulate_portfolio_ex_ante(
        universe, ex_ante_signals, hyp["market"], hyp["id"], exit_fn, params,
        allowed_slices=slice_set_3yr, max_slots=5, slot_weight=0.20,
    )
    bear_2022_p5 = simulate_portfolio_ex_ante(
        universe, ex_ante_signals, hyp["market"], hyp["id"], exit_fn, params,
        allowed_slices={BEAR_STRESS_SLICE["id"]}, max_slots=5, slot_weight=0.20,
    )
    p5_full = simulate_portfolio_ex_ante(
        universe, ex_ante_signals, hyp["market"], hyp["id"], exit_fn, params,
        allowed_slices=full_slice_set, max_slots=5, slot_weight=0.20,
    )
    p5_2026 = simulate_portfolio_ex_ante(
        universe, ex_ante_signals, hyp["market"], hyp["id"], exit_fn, params,
        allowed_slices={LATEST_OOS_SLICE["id"]}, max_slots=5, slot_weight=0.20,
    )

    per_slice = {
        sid: compute_metrics([t for t in all_trades if t.slice_id == sid], use_stress_cost=False, slot_weight=0.15)
        for sid in slice_ids
    }

    # Gate 13: Crypto Core-14 Majors (Ex-PAXG) 2x-Slippage Anti-Survivorship Sub-Audit
    crypto_core15 = None
    core14_3yr_2x = None
    core14_full_2x = None
    if hyp["market"].startswith("CRYPTO_"):
        core15_trades = [t for t in trades_3yr if t.symbol in CRYPTO_CORE_15]
        crypto_core15 = compute_metrics(core15_trades, use_stress_cost=False, slot_weight=0.20)
        core14_3yr_2x = compute_metrics([t for t in trades_3yr if t.symbol in CRYPTO_CORE_14], use_stress_cost=True, slot_weight=0.20)
        core14_full_2x = compute_metrics([t for t in trades_full if t.symbol in CRYPTO_CORE_14], use_stress_cost=True, slot_weight=0.20)

    # Monkey baseline comparison (cached per market + rounded hold horizon)
    hold_key = (hyp["market"], max(2, min(24, int(round(m_3yr["avg_bars_held"] or 6)))))
    if hold_key not in monkey_cache:
        monkey_cache[hold_key] = run_monkey_baseline(universe, hold_key[1], n_samples=600)
    monkey = monkey_cache[hold_key]
    signal_alpha_wr = round(m_3yr["win_rate_pct"] - monkey["baseline_wr_pct"], 2)

    # Gate 12: True Active 3x3 Ex-Ante 5-Slot 2D Plateau
    k1, v1, k2, v2 = _resolve_active_2d_axes(hyp)
    cells = []
    row_counts_1 = set()
    col_counts_2 = set()
    mid1 = v1[len(v1) // 2]
    mid2 = v2[len(v2) // 2]
    for a in v1:
        for b in v2:
            p_copy = dict(params)
            p_copy[k1] = a
            p_copy[k2] = b
            sigs_ab = collect_ex_ante_signals(universe, entry_fn, p_copy)
            pm = simulate_portfolio_ex_ante(
                universe, sigs_ab, hyp["market"], hyp["id"], exit_fn, p_copy,
                allowed_slices=slice_set_3yr, max_slots=5, slot_weight=0.20,
            )
            if b == mid2:
                row_counts_1.add(pm["trades"])
            if a == mid1:
                col_counts_2.add(pm["trades"])
            cells.append({
                "param": f"{k1}={a},{k2}={b}",
                "trades_3yr": pm["trades"],
                "wr_3yr": pm["win_rate_pct"],
                "pf_3yr": pm["profit_factor"],
                "mdd_3yr": pm["max_drawdown_pct"],
                "passed": (pm["trades"] >= 35 and pm["win_rate_pct"] >= 68.0 and pm["profit_factor"] >= 1.60),
            })

    pass_count = sum(1 for c in cells if c["passed"])
    plateau_2d = {
        "axis1": k1,
        "axis2": k2,
        "both_axes_active": (len(row_counts_1) >= 2 and len(col_counts_2) >= 2),
        "pass_count": pass_count,
        "total_cells": len(cells),
        "min_wr": min((c["wr_3yr"] for c in cells), default=0.0),
        "min_pf": min((c["pf_3yr"] for c in cells), default=0.0),
        "cells": cells,
    }

    verdict, note = evaluate_strict_verdict_v33(
        market=hyp["market"],
        m_3yr=m_3yr,
        p5_3yr=p5_3yr,
        stress_2x=stress_2x,
        bear_2022_p5=bear_2022_p5,
        per_slice=per_slice,
        m_2024=m_2024,
        m_full=m_full,
        p5_full=p5_full,
        p5_2026=p5_2026,
        plateau_2d=plateau_2d,
        signal_alpha_wr=signal_alpha_wr,
        symbols_loaded=universe["loaded_count"],
        core14_3yr_2x=core14_3yr_2x,
        core14_full_2x=core14_full_2x,
        target_count=universe["target_count"],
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
        "cal_2024_slice": m_2024,
        "full_history_10yr": m_full,
        "portfolio_5slot_full": p5_full,
        "portfolio_5slot_2026_oos": p5_2026,
        "monkey_baseline": monkey,
        "signal_alpha_wr_pct": signal_alpha_wr,
        "crypto_core15_3yr": crypto_core15,
        "core14_3yr_2x": core14_3yr_2x,
        "core14_full_2x": core14_full_2x,
        "per_year_slices": per_slice,
        "latest_2026_oos": m_2026,
        "parameter_plateau_3yr": cells,
        "plateau_2d_summary": {k: v for k, v in plateau_2d.items() if k != "cells"},
        "verdict": verdict,
        "verdict_note": note,
        "testedAt": datetime.now(TWT).strftime("%Y-%m-%d %H:%M:%S"),
    }


# ---------------------------------------------------------------------------
# State Persistence & Report Writers
# ---------------------------------------------------------------------------

ALL_MARKET_KEYS = ["TW_50_1D", "US_50_1D", "CRYPTO_50_1D", "CRYPTO_50_4H"]


def load_research_state() -> dict:
    sf = RESULTS_DIR / "research_state.json"
    if sf.exists():
        st = json.loads(sf.read_text(encoding="utf-8"))
        prev_ver = st.get("engineVersion")
        if prev_ver != ENGINE_VERSION:
            st["engineVersion"] = ENGINE_VERSION
            has_v33_fields = bool(st.get("evaluatedStrategies")) and all(
                "portfolio_5slot_2026_oos" in ev and "plateau_2d_summary" in ev
                for ev in st.get("evaluatedStrategies", {}).values()
            )
            if not has_v33_fields:
                st["legacyEvaluatedArchiveCount"] = int(st.get("legacyEvaluatedArchiveCount", 0)) + len(
                    st.get("evaluatedStrategies", {})
                )
                st["evaluatedStrategies"] = {}
                st["usableStrategiesByMarket"] = {m: [] for m in ALL_MARKET_KEYS}
        for m in ALL_MARKET_KEYS:
            st.setdefault("usableStrategiesByMarket", {}).setdefault(m, [])
        return st
    return {
        "engineVersion": ENGINE_VERSION,
        "division": "第四事業部：跨市場量化策略研究院（Quant Strategy Lab）",
        "antiCheatingCharter": [
            "嚴禁做假資料、嚴禁偷看未來、嚴禁事後挑選飆股迎合 70% 勝率",
            "50 檔跨產業免費公開標的 × 不連續 3 年 (21/23/25，每年皆須 ≥8 筆且 PF≥1.15) ＋ 2022 熊市 ＋ 2024 防跳年 (≥8 筆) ＋ 全歷史",
            "真 Ex-Ante 5 檔掛單組合 + 單日進場上限 (max_entries_per_day=2) + 盤中最低價 Intraday-Low MTM MDD",
            "Ex-Ante 2026 OOS 反群聚樣本鎖：實盤 5 檔須 ≥20 筆、≥10 獨立進場日、橫跨 ≥3 個月",
            "真 Ex-Ante 3×3 活躍雙參數 2D 九宮格高原 (≥7/9 格達 68%/PF≥1.60，禁死參數空轉)",
            "Crypto Core-14 主流老幣 (剔除PAXG) 2x 滑價 PF ≥ 1.30 雙過 + 雙胞胎交易集合去重",
            "額度安全鐵律：5 小時額度保留 >= 5%，週額度保留 >= 10%",
        ],
        "pollRunCount": 0,
        "lastPollAt": None,
        "status": "POLLING_ACTIVE_SEARCHING",
        "usableStrategiesByMarket": {m: [] for m in ALL_MARKET_KEYS},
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
                "cal_2024_slice": item.get("cal_2024_slice"),
                "full_history_10yr": item.get("full_history_10yr"),
                "portfolio_5slot_full": item.get("portfolio_5slot_full"),
                "portfolio_5slot_2026_oos": item.get("portfolio_5slot_2026_oos"),
                "monkey_baseline": item["monkey_baseline"],
                "signal_alpha_wr_pct": item["signal_alpha_wr_pct"],
                "crypto_core15_3yr": item.get("crypto_core15_3yr"),
                "core14_3yr_2x": item.get("core14_3yr_2x"),
                "core14_full_2x": item.get("core14_full_2x"),
                "per_year_slices": item["per_year_slices"],
                "latest_2026_oos": m26,
                "plateau_2d_summary": item.get("plateau_2d_summary"),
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
            "execution": "Zero Look-Ahead (0.3%-Penetration Limit / Ex-Ante 5-Slot / Daily Entry Cap / Intraday-Low MTM) · 14-Gate v3.3",
            "direction": "Pure Spot Long-Only (0x Leverage)",
            "universeTiers": UNIVERSE_TIER_CONFIG,
            "validationDesign": "分級大池(美股100/台股80/加密50) × 不連續3年(每年≥8筆) + 2022熊市 + 2024防跳年 + 全歷史 + Ex-Ante 5檔Intraday MTM + 2x滑價 + 隨機基準 + Payoff≥0.55 + Ex-Ante 2026 OOS(≥20筆/10日/3月) + 真3×3 2D高原 + Core-14 2xPF≥1.30 + 去重",
            "friction": {"TW_norm": "0.635%", "TW_2x": "1.00%", "US_norm": "0.15%", "US_2x": "0.40%", "Crypto_norm": "0.25%", "Crypto_2x": "0.60%"},
        },
        "strategies": strategies_list,
    }
    (RESULTS_DIR / "backtest_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (RESULTS_DIR / "universes.json").write_text(
        json.dumps(
            {
                "updatedAt": now_twt,
                "tiers": UNIVERSE_TIER_CONFIG,
                "lists": {
                    "US_100": US_50_SYMBOLS,
                    "TW_80": TW_50_SYMBOLS,
                    "CRYPTO_50": CRYPTO_50_SYMBOLS,
                },
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )

    lines = [
        f"# 🧪 第四事業部（量化策略研究院）v3.3 終極 14 關反作弊回測總表",
        "",
        f"- **最新輪詢時間**：`{now_twt} (Asia/Taipei)`（累計第 **{state['pollRunCount']}** 輪自動研究）",
        f"- **監控名單規模**：美股 **{len(US_50_SYMBOLS)} 檔**（S&P 100）｜台股 **{len(TW_50_SYMBOLS)} 檔**（台灣50＋高流動性中型30）｜加密 **{len(CRYPTO_50_SYMBOLS)} 檔**（主流大池）",
        f"- **輪詢狀態**：`{state['status']}`（已完成 `{len(state['evaluatedStrategies'])} / {len(HYPOTHESIS_QUEUE)}` 組科學假說）",
        f"- **額度安全閘門**：`{quota['status']}` — {quota['note']}",
        "- **14 關反作弊標準**：分級大池（美100 / 台80 / 幣50）× 3 年 (`21/23/25`，每年皆≥8筆且PF≥1.15) ＋ **2024 防跳年** ＋ **全歷史** ＋ **真 Ex-Ante 5 檔 (單日上限2筆 + Intraday-Low MTM MDD)** ＋ **Ex-Ante 2026 OOS (≥20筆/10獨立日/3個月)** ＋ **真 3×3 活躍雙參數高原 (≥7/9)** ＋ **Core-14 主流幣 2xPF≥1.30** ＋ **雙胞胎去重**。",
        "",
        "| 策略代號 | 市場 | 3年 WR / PF / Pay | **Ex-Ante 5檔 WR/PF/MTM** | **3×3高原** | **全歷史 WR/PF (n)** | **Core-14 2xPF** | **Ex5 2026 OOS (筆/日/月)** | 判定 |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]
    for s in sorted(strategies_list, key=lambda x: (x["verdict"] == "USABLE_VERIFIED_70", x["verdict"] == "PENDING_OOS_SAMPLE", x["portfolio_5slot_3yr"]["win_rate_pct"]), reverse=True):
        m3 = s["out_of_sample"]
        p5 = s["portfolio_5slot_3yr"]
        mfull = s.get("full_history_10yr") or {"win_rate_pct": 0.0, "profit_factor": 0.0, "trades": 0}
        p26 = s.get("portfolio_5slot_2026_oos") or {"win_rate_pct": 0.0, "profit_factor": 0.0, "trades": 0, "unique_entry_days": 0, "unique_entry_months": 0}
        p2d = s.get("plateau_2d_summary") or {"pass_count": 0, "total_cells": 9}
        c14 = s.get("core14_3yr_2x")
        c14_str = f"{c14['profit_factor']:.2f}" if c14 else "N/A"
        badge = {
            "USABLE_VERIFIED_70": "✅ 通過14關待PRO審",
            "PENDING_OOS_SAMPLE": "⏳ 待OOS滿20筆/10日",
            "NEAR_TARGET_ITERATE": "🟡 逼近待優化",
            "REJECT_CONTINUE_SEARCH": "❌ 退件續找",
        }.get(s["verdict"], s["verdict"])
        y26 = f"{p26['win_rate_pct']:.1f}% ({p26['trades']}/{p26.get('unique_entry_days',0)}d/{p26.get('unique_entry_months',0)}m)" if p26["trades"] else "—"
        lines.append(
            f"| `{s['id']}` | {s['market']} | **{m3['win_rate_pct']:.1f}%** / {m3['profit_factor']:.2f} / {m3.get('payoff_ratio', 0):.2f} ({m3['trades']}) | "
            f"**{p5['win_rate_pct']:.1f}%** / {p5['profit_factor']:.2f} / {p5['max_drawdown_pct']:.1f}% ({p5['trades']}) | "
            f"{p2d['pass_count']}/{p2d['total_cells']} | **{mfull['win_rate_pct']:.1f}%**/{mfull['profit_factor']:.2f} ({mfull['trades']}) | "
            f"{c14_str} | {y26} | {badge} |"
        )

    lines.extend(["", "## 逐項 14 關反作弊審計明細", ""])
    for s in strategies_list:
        m3 = s["out_of_sample"]
        p5 = s["portfolio_5slot_3yr"]
        ps = s["per_year_slices"]
        m24 = s.get("cal_2024_slice") or {"win_rate_pct": 0.0, "profit_factor": 0.0, "trades": 0}
        mfull = s.get("full_history_10yr") or {"win_rate_pct": 0.0, "profit_factor": 0.0, "trades": 0}
        p5full = s.get("portfolio_5slot_full") or {"max_drawdown_pct": 0.0}
        p26 = s.get("portfolio_5slot_2026_oos") or {"win_rate_pct": 0.0, "profit_factor": 0.0, "trades": 0, "unique_entry_days": 0, "unique_entry_months": 0}
        yr_str = " ｜ ".join(f"{k}: {v['win_rate_pct']}% / PF {v['profit_factor']} (n={v['trades']})" for k, v in ps.items())
        plat = " ｜ ".join(f"`{p['param']}`: {p['oos_win_rate_pct']}% (PF {p['oos_pf']}, n={p['oos_trades']})" for p in s["parameter_plateau_oos"])
        extra = ""
        if s.get("core14_3yr_2x") and s.get("core14_full_2x"):
            c3, cf = s["core14_3yr_2x"], s["core14_full_2x"]
            extra = f"\n- **Core-14 主流老幣 2x 滑價**：3yr WR `{c3['win_rate_pct']}%` / PF `{c3['profit_factor']}` (n={c3['trades']}) ｜ Full WR `{cf['win_rate_pct']}%` / PF `{cf['profit_factor']}` (n={cf['trades']})"
        lines.extend(
            [
                f"### `{s['id']}` — {s['name']}",
                f"- **切片覆蓋**：`{s['slice_coverage']}` ｜ **逐年**：{yr_str}",
                f"- **防跳年 & 全歷史**：2024 `{m24['win_rate_pct']}% / PF {m24['profit_factor']} (n={m24['trades']})` ｜ 全歷史 `{mfull['win_rate_pct']}% / PF {mfull['profit_factor']} (n={mfull['trades']})` ｜ 全歷史 Intraday MTM MDD `{p5full['max_drawdown_pct']}%`",
                f"- **Ex-Ante 執行細節**：3年掛單 `{p5.get('orders_placed', 0)}` 筆 (成交率 `{p5.get('fill_rate_pct', 0)}%`, `{p5.get('unique_entry_days', 0)}`獨立日) ｜ Close MTM `{p5.get('mtm_mdd_pct', 0)}%` / **Intraday-Low MTM `{p5.get('intraday_mdd_pct', p5['max_drawdown_pct'])}%`**",
                f"- **Ex-Ante 2026 OOS**：WR `{p26['win_rate_pct']}%` / PF `{p26['profit_factor']}` (`n={p26['trades']}`, `{p26.get('unique_entry_days',0)}` 獨立日, `{p26.get('unique_entry_months',0)}` 個月)",
                f"- **損益結構**：均賺 `{m3['avg_win_pct']:+.2f}%` / 均賠 `{m3['avg_loss_pct']:+.2f}%` ｜ **Payoff `{m3.get('payoff_ratio', 0):.2f}`** ｜ 均持倉 `{m3['avg_bars_held']}`K",
                f"- **隨機基準**：閉眼亂買 WR `{s['monkey_baseline']['baseline_wr_pct']}%`（持倉 {s['monkey_baseline'].get('hold_bars')}K）➔ 真實訊號超額勝率 **`{s['signal_alpha_wr_pct']:+.2f}%`**{extra}",
                f"- **真 3×3 Ex-Ante 2D 高原**：{plat}",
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
    parser = argparse.ArgumentParser(description="Division 4 Quant Lab v3.3 14-Gate Continuous Polling Engine")
    parser.add_argument("--batch-size", type=int, default=4, help="Hypotheses to test per poll cycle")
    parser.add_argument("--retest-all", action="store_true", help="Re-evaluate entire queue")
    parser.add_argument("--market", type=str, default=None, help="Optional filter for a single market key")
    parser.add_argument("--only-prefix", type=str, default=None, help="Optional filter for hypothesis ID prefix")
    args = parser.parse_args()

    quota = check_quota_guard()
    print(f"[QUOTA GUARD] {quota['status']} — {quota['note']}")

    state = load_research_state()
    if args.retest_all:
        state["evaluatedStrategies"] = {}

    queue = HYPOTHESIS_QUEUE
    if args.market:
        queue = [h for h in queue if h["market"] == args.market]
    if args.only_prefix:
        queue = [h for h in queue if args.only_prefix in h["id"]]

    untested = [h for h in queue if h["id"] not in state["evaluatedStrategies"]]
    usable_by_mkt = {m: [] for m in ALL_MARKET_KEYS}
    seen_sigs = set()
    for sid, ev in state["evaluatedStrategies"].items():
        if ev.get("verdict") == "USABLE_VERIFIED_70":
            sig = ev.get("portfolio_5slot_full", {}).get("trade_signature", sid)
            if sig not in seen_sigs:
                seen_sigs.add(sig)
                usable_by_mkt.setdefault(ev["market"], []).append(sid)

    missing_markets = [m for m, arr in usable_by_mkt.items() if not arr]
    if not untested:
        print(f"[POLL] All {len(queue)} queued hypotheses already evaluated; skipping redundant re-backtest to save CI minutes.")
        write_outputs(state, quota)
        return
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
        print(f"[BACKTEST v3.3] Running {hyp['id']} ({hyp['name']})...")
        res = run_single_hypothesis(hyp, loaded_universes[mkey], monkey_cache)
        state["evaluatedStrategies"][hyp["id"]] = res
        tested_ids.append(hyp["id"])
        m3 = res["non_contiguous_3yr"]
        p5 = res["portfolio_5slot_3yr"]
        mfull = res["full_history_10yr"]
        p26 = res["portfolio_5slot_2026_oos"]
        p2d = res["plateau_2d_summary"]
        c14 = res.get("core14_3yr_2x")
        c14s = f"C14={c14['profit_factor']:4.2f}" if c14 else "C14=N/A "
        print(
            f"  -> {hyp['id']:32s} | 3yr {m3['win_rate_pct']:5.1f}% PF {m3['profit_factor']:4.2f} Pay {m3['payoff_ratio']:4.2f} (n={m3['trades']:3d}) | "
            f"Ex5 {p5['win_rate_pct']:5.1f}% MTM {p5['max_drawdown_pct']:4.1f}% | "
            f"3x3 {p2d['pass_count']}/{p2d['total_cells']} | {c14s} | "
            f"Full {mfull['win_rate_pct']:5.1f}%/{mfull['profit_factor']:4.2f} | "
            f"Ex26 {p26['win_rate_pct']:5.1f}% ({p26['trades']:2d}/{p26['unique_entry_days']:2d}d/{p26['unique_entry_months']}m) | {res['verdict']}"
        )
        if res["verdict"] == "USABLE_VERIFIED_70":
            new_usable += 1

    # Gate 14: Trade-Set Deduplication when recording usableStrategiesByMarket
    usable_by_mkt = {m: [] for m in ALL_MARKET_KEYS}
    seen_sigs = set()
    for sid, ev in state["evaluatedStrategies"].items():
        if ev.get("verdict") == "USABLE_VERIFIED_70":
            sig = ev.get("portfolio_5slot_full", {}).get("trade_signature", sid)
            if sig not in seen_sigs:
                seen_sigs.add(sig)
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
        state["status"] = f"POLLING_ACTIVE_SEARCHING (v3.3 · 待解鎖: {', '.join(still_missing)} · 剩餘假說 {remaining_q})"
    else:
        state["status"] = f"NEEDS_NEXT_GEN_HYPOTHESIS_EXPANSION (v3.3 · 待解鎖: {', '.join(still_missing)})"

    usable_str = " / ".join(f"{k.replace('_50_', '')}:{len(v)}" for k, v in usable_by_mkt.items())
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
    print(f"\n[DONE] v3.3 Poll Run #{state['pollRunCount']} complete -> Status: {state['status']}")


if __name__ == "__main__":
    main()


