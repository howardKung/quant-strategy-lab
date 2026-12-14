#!/usr/bin/env python3
"""
Antigravity Division 4: Quant Strategy Lab
Zero-Quota, Zero-Dependency, Zero-Look-Ahead Cross-Market Backtest Engine

Markets covered (100% free public data):
  - TW_1D      : Taiwan blue-chip & ETFs via Yahoo Finance (5y daily)
  - US_1D      : US indices & mega-cap leaders via Yahoo Finance (5y daily)
  - CRYPTO_1D  : Major spot crypto pairs via Binance Vision (1000d daily)
  - CRYPTO_4H  : Major spot crypto pairs via Binance Vision (~3000 4H bars / ~500d)

Strict Quant Rules:
  1. Pure Spot Long-Only, 0x Leverage.
  2. Zero Look-Ahead Bias: signals computed at bar[i] close -> entry at bar[i+1] open.
  3. Conservative intrabar check: if a bar hits both stop-loss and take-profit, STOP-LOSS wins.
  4. Full real-world friction deducted per round trip:
     - TW stock: 0.635% (0.1425%*2 fee + 0.30% tax + 0.05% slippage)
     - TW ETF  : 0.435% (0.1425%*2 fee + 0.10% tax + 0.05% slippage)
     - US stock: 0.150% (commission + spread/slippage)
     - Crypto  : 0.250% (0.10%*2 spot fee + 0.05% slippage)
  5. Walk-Forward split: In-Sample (first 65%) vs Out-of-Sample (last 35%).
  6. Parameter Plateau Robustness: ±15% perturbation check on key parameters.
"""

from __future__ import annotations

import json
import math
import statistics
import time
import urllib.request
from dataclasses import dataclass, asdict
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / "results" / "cache"
RESULTS_DIR = ROOT / "results"
TWT = timezone(timedelta(hours=8))

CACHE_DIR.mkdir(parents=True, exist_ok=True)
RESULTS_DIR.mkdir(parents=True, exist_ok=True)


@dataclass
class Bar:
    ts: int          # unix seconds
    dt: str          # YYYY-MM-DD or YYYY-MM-DD HH:MM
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
    exit_reason: str
    split: str       # "IS" or "OOS"


# ---------------------------------------------------------------------------
# Free Public Data Fetchers (Zero External Dependencies)
# ---------------------------------------------------------------------------

def http_get_json(url: str, retries: int = 2) -> dict | list:
    last_err = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) QuantLab/1.0"},
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            last_err = exc
            time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(f"Failed GET {url}: {last_err}")


def fetch_yahoo_daily(symbol: str, range_str: str = "5y") -> List[Bar]:
    safe_name = symbol.replace("^", "IDX_").replace(".", "_")
    cache_file = CACHE_DIR / f"yahoo_{safe_name}_{range_str}_1d.json"
    if cache_file.exists() and (time.time() - cache_file.stat().st_mtime) < 12 * 3600:
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
        return [Bar(**b) for b in raw]

    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.request.quote(symbol)}"
        f"?range={range_str}&interval=1d&events=div%2Csplits"
    )
    data = http_get_json(url)
    result = data["chart"]["result"][0]
    timestamps = result.get("timestamp", [])
    quote = result["indicators"]["quote"][0]
    adj = result["indicators"].get("adjclose", [{}])[0].get("adjclose")

    bars: List[Bar] = []
    for i, ts in enumerate(timestamps):
        o = quote["open"][i]
        h = quote["high"][i]
        l = quote["low"][i]
        c = quote["close"][i]
        v = quote["volume"][i] or 0.0
        if None in (o, h, l, c) or o <= 0 or c <= 0 or h <= 0 or l <= 0:
            continue
        # Adjust OHLC consistently using adjclose ratio (handles splits & dividends cleanly)
        ratio = 1.0
        if adj and i < len(adj) and adj[i] is not None and adj[i] > 0:
            ratio = adj[i] / c
        dt_str = datetime.fromtimestamp(ts, tz=TWT).strftime("%Y-%m-%d")
        bars.append(
            Bar(
                ts=int(ts),
                dt=dt_str,
                open=round(o * ratio, 4),
                high=round(h * ratio, 4),
                low=round(l * ratio, 4),
                close=round(c * ratio, 4),
                volume=float(v),
            )
        )

    cache_file.write_text(json.dumps([asdict(b) for b in bars]), encoding="utf-8")
    return bars


def fetch_binance_klines(symbol: str, interval: str = "1d", total_bars: int = 1000) -> List[Bar]:
    cache_file = CACHE_DIR / f"binance_{symbol}_{interval}_{total_bars}.json"
    if cache_file.exists() and (time.time() - cache_file.stat().st_mtime) < 6 * 3600:
        raw = json.loads(cache_file.read_text(encoding="utf-8"))
        return [Bar(**b) for b in raw]

    all_rows: List[list] = []
    end_time_ms: Optional[int] = None
    remaining = total_bars

    while remaining > 0:
        limit = min(1000, remaining)
        url = (
            f"https://data-api.binance.vision/api/v3/klines"
            f"?symbol={symbol}&interval={interval}&limit={limit}"
        )
        if end_time_ms is not None:
            url += f"&endTime={end_time_ms}"
        rows = http_get_json(url)
        if not rows:
            break
        all_rows = rows + all_rows
        if len(rows) < limit:
            break
        end_time_ms = int(rows[0][0]) - 1
        remaining -= len(rows)
        time.sleep(0.15)

    # Drop the latest still-open candle so we never use incomplete bar data
    if len(all_rows) > 1:
        now_ms = int(time.time() * 1000)
        if int(all_rows[-1][6]) > now_ms:
            all_rows = all_rows[:-1]

    bars: List[Bar] = []
    seen_ts = set()
    for r in all_rows:
        ts = int(r[0]) // 1000
        if ts in seen_ts:
            continue
        seen_ts.add(ts)
        fmt = "%Y-%m-%d" if interval == "1d" else "%Y-%m-%d %H:%M"
        dt_str = datetime.fromtimestamp(ts, tz=TWT).strftime(fmt)
        bars.append(
            Bar(
                ts=ts,
                dt=dt_str,
                open=float(r[1]),
                high=float(r[2]),
                low=float(r[3]),
                close=float(r[4]),
                volume=float(r[5]),
            )
        )

    cache_file.write_text(json.dumps([asdict(b) for b in bars]), encoding="utf-8")
    return bars


# ---------------------------------------------------------------------------
# Technical Indicators (Strictly Causal: Bar[i] uses <= i only)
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
        prev_c = bars[i - 1].close
        trs[i] = max(
            bars[i].high - bars[i].low,
            abs(bars[i].high - prev_c),
            abs(bars[i].low - prev_c),
        )
    atr = sum(trs[1 : period + 1]) / period
    out[period] = atr
    for i in range(period + 1, n):
        atr = (atr * (period - 1) + trs[i]) / period
        out[i] = atr
    return out


def precompute_indicators(bars: List[Bar]) -> Dict[str, List[Optional[float]]]:
    closes = [b.close for b in bars]
    sma20 = calc_sma(closes, 20)
    return {
        "sma5": calc_sma(closes, 5),
        "sma10": calc_sma(closes, 10),
        "sma20": sma20,
        "std20": calc_std(closes, 20, sma20),
        "sma50": calc_sma(closes, 50),
        "sma200": calc_sma(closes, 200),
        "rsi2": calc_rsi_wilder(closes, 2),
        "rsi14": calc_rsi_wilder(closes, 14),
        "atr14": calc_atr(bars, 14),
    }


def align_benchmark_regime(bars: List[Bar], bench_bars: List[Bar]) -> List[bool]:
    """
    Strictly causal alignment: for each bar[i].dt, look up the latest benchmark bar
    whose timestamp <= bar[i].ts and check whether bench_close > bench_sma200.
    """
    b_ind = precompute_indicators(bench_bars)
    regime: List[bool] = []
    j = 0
    nb = len(bench_bars)
    for b in bars:
        while j + 1 < nb and bench_bars[j + 1].ts <= b.ts:
            j += 1
        if j < nb and bench_bars[j].ts <= b.ts and b_ind["sma200"][j] is not None:
            regime.append(bench_bars[j].close > b_ind["sma200"][j])
        else:
            regime.append(False)
    return regime


# ---------------------------------------------------------------------------
# Friction Model & Strategy Simulator (Zero Look-Ahead)
# ---------------------------------------------------------------------------

def round_trip_cost_pct(market: str, symbol: str) -> float:
    if market == "TW_1D":
        # Taiwan ETFs have 0.1% sell tax vs 0.3% for individual stocks
        if symbol.startswith("00"):
            return 0.435
        return 0.635
    if market == "US_1D":
        return 0.150
    return 0.250  # CRYPTO_1D / CRYPTO_4H


def simulate_symbol(
    market: str,
    symbol: str,
    bars: List[Bar],
    ind: Dict[str, List[Optional[float]]],
    bench_ok: List[bool],
    strategy_name: str,
    entry_fn: Callable[[int, List[Bar], Dict[str, List[Optional[float]]], List[bool], dict], bool],
    exit_signal_fn: Callable[[int, List[Bar], Dict[str, List[Optional[float]]], dict], bool],
    params: dict,
    split_idx: int,
) -> List[Trade]:
    trades: List[Trade] = []
    n = len(bars)
    cost_pct = round_trip_cost_pct(market, symbol)
    stop_loss_pct = params["stop_loss_pct"]
    take_profit_pct = params.get("take_profit_pct")  # optional hard TP
    max_hold = params["max_hold"]

    i = 205  # ensure 200MA + slope warm-up
    while i < n - 2:
        if entry_fn(i, bars, ind, bench_ok, params):
            entry_idx = i + 1
            entry_bar = bars[entry_idx]
            entry_price = entry_bar.open
            stop_price = entry_price * (1.0 - stop_loss_pct / 100.0)
            tp_price = (
                entry_price * (1.0 + take_profit_pct / 100.0)
                if take_profit_pct is not None
                else None
            )

            exit_idx = None
            exit_price = None
            exit_reason = None

            # Evaluate holding period starting from entry_idx
            for k in range(entry_idx, min(n - 1, entry_idx + max_hold)):
                b = bars[k]
                # 1. Conservative Hard Stop check first (gap down open or intrabar low)
                if b.open <= stop_price:
                    exit_idx = k
                    exit_price = b.open
                    exit_reason = "STOP_GAP"
                    break
                if b.low <= stop_price:
                    exit_idx = k
                    exit_price = stop_price
                    exit_reason = "STOP_LOSS"
                    break
                # 2. Optional fixed hard take-profit
                if tp_price is not None and b.high >= tp_price:
                    exit_idx = k
                    exit_price = max(b.open, tp_price) if b.open >= tp_price else tp_price
                    exit_reason = "TAKE_PROFIT"
                    break
                # 3. Close-based mean-reversion exit -> execute at next bar open (zero look-ahead)
                if exit_signal_fn(k, bars, ind, params) and (k + 1) < n:
                    exit_idx = k + 1
                    exit_price = bars[k + 1].open
                    exit_reason = "SIGNAL_EXIT"
                    break

            if exit_idx is None:
                # Time stop: exit at open of bar after max_hold
                exit_idx = min(n - 1, entry_idx + max_hold)
                exit_price = bars[exit_idx].open
                exit_reason = "TIME_STOP"

            gross_ret = (exit_price - entry_price) / entry_price * 100.0
            net_ret = gross_ret - cost_pct
            split = "IS" if entry_idx < split_idx else "OOS"
            trades.append(
                Trade(
                    market=market,
                    symbol=symbol,
                    strategy=strategy_name,
                    entry_dt=entry_bar.dt,
                    exit_dt=bars[exit_idx].dt,
                    entry_price=round(entry_price, 4),
                    exit_price=round(exit_price, 4),
                    bars_held=max(1, exit_idx - entry_idx),
                    gross_ret_pct=round(gross_ret, 3),
                    net_ret_pct=round(net_ret, 3),
                    exit_reason=exit_reason,
                    split=split,
                )
            )
            # No overlapping position in same symbol; resume scanning from exit_idx
            i = max(exit_idx, i + 1)
        else:
            i += 1
    return trades


# ---------------------------------------------------------------------------
# Strategy Archetypes (Spot Long-Only, Mean-Reversion + Regime Filters)
# ---------------------------------------------------------------------------

def entry_s1_rsi2(i, bars, ind, bench_ok, p) -> bool:
    if not bench_ok[i]:
        return False
    sma200 = ind["sma200"][i]
    sma200_prev = ind["sma200"][i - 5]
    rsi2 = ind["rsi2"][i]
    if None in (sma200, sma200_prev, rsi2):
        return False
    b = bars[i]
    return (
        b.close > sma200
        and sma200 >= sma200_prev
        and rsi2 < p["rsi2_thresh"]
        and b.close < b.open
    )


def exit_sma5(k, bars, ind, p) -> bool:
    s5 = ind["sma5"][k]
    return s5 is not None and bars[k].close > s5


def entry_s2_consec_down(i, bars, ind, bench_ok, p) -> bool:
    if not bench_ok[i]:
        return False
    sma200 = ind["sma200"][i]
    sma50 = ind["sma50"][i]
    sma20 = ind["sma20"][i]
    rsi2 = ind["rsi2"][i]
    if None in (sma200, sma50, sma20, rsi2):
        return False
    c0, c1, c2, c3 = bars[i].close, bars[i - 1].close, bars[i - 2].close, bars[i - 3].close
    return (
        c0 > sma200
        and sma50 > sma200
        and (c0 < c1 < c2 < c3)
        and rsi2 < p["rsi2_thresh"]
        and c0 > sma20 * 0.92
    )


def entry_s3_bb_snap(i, bars, ind, bench_ok, p) -> bool:
    if not bench_ok[i]:
        return False
    sma200 = ind["sma200"][i]
    sma20 = ind["sma20"][i]
    std20 = ind["std20"][i]
    rsi14 = ind["rsi14"][i]
    if None in (sma200, sma20, std20, rsi14) or std20 == 0:
        return False
    b = bars[i]
    lower_bb = sma20 - p["bb_mult"] * std20
    candle_rng = b.high - b.low
    rebound_ratio = ((b.close - b.low) / candle_rng) if candle_rng > 0 else 0.5
    touched_lower = (b.low <= lower_bb) or (bars[i - 1].low <= lower_bb)
    return (
        b.close > sma200
        and touched_lower
        and rsi14 < p["rsi14_thresh"]
        and rebound_ratio >= 0.35
    )


def exit_sma10(k, bars, ind, p) -> bool:
    s10 = ind["sma10"][k]
    return s10 is not None and bars[k].close > s10


def entry_s4_crypto4h_pullback(i, bars, ind, bench_ok, p) -> bool:
    if not bench_ok[i]:
        return False
    sma200 = ind["sma200"][i]
    rsi2 = ind["rsi2"][i]
    rsi14 = ind["rsi14"][i]
    atr14 = ind["atr14"][i]
    if None in (sma200, rsi2, rsi14, atr14):
        return False
    b = bars[i]
    return (
        b.close > sma200
        and rsi2 < p["rsi2_thresh"]
        and rsi14 < p["rsi14_thresh"]
        and (atr14 / b.close) < p["max_atr_pct"]
    )


# ---------------------------------------------------------------------------
# Performance Metrics & Statistical Significance
# ---------------------------------------------------------------------------

def binom_pvalue_gt_50(wins: int, n: int) -> float:
    """One-sided exact binomial test p-value for H0: p = 0.5, H1: p > 0.5."""
    if n <= 0:
        return 1.0
    # Use log-sum for stability
    if n <= 60:
        total = 0.0
        for k in range(wins, n + 1):
            total += math.comb(n, k) * (0.5 ** n)
        return round(min(1.0, total), 5)
    # Normal approximation with continuity correction for large n
    z = (wins - 0.5 - 0.5 * n) / (0.5 * math.sqrt(n))
    p = 0.5 * math.erfc(z / math.sqrt(2.0))
    return round(min(1.0, max(0.0, p)), 5)


def compute_metrics(trades: List[Trade]) -> dict:
    n = len(trades)
    if n == 0:
        return {
            "trades": 0,
            "win_rate_pct": 0.0,
            "profit_factor": 0.0,
            "expectancy_pct": 0.0,
            "avg_win_pct": 0.0,
            "avg_loss_pct": 0.0,
            "payoff_ratio": 0.0,
            "avg_bars_held": 0.0,
            "max_consec_losses": 0,
            "max_drawdown_pct": 0.0,
            "total_compounded_pct": 0.0,
            "p_value_vs_50": 1.0,
        }

    ordered = sorted(trades, key=lambda t: (t.exit_dt, t.entry_dt))
    rets = [t.net_ret_pct for t in ordered]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]

    win_rate = len(wins) / n * 100.0
    gross_win = sum(wins)
    gross_loss = abs(sum(losses))
    pf = (gross_win / gross_loss) if gross_loss > 0 else (99.0 if gross_win > 0 else 0.0)
    avg_win = statistics.mean(wins) if wins else 0.0
    avg_loss = abs(statistics.mean(losses)) if losses else 0.0
    payoff = (avg_win / avg_loss) if avg_loss > 0 else (99.0 if avg_win > 0 else 0.0)
    expectancy = statistics.mean(rets)

    # Max consecutive losses & sequential equity curve (20% per slot simulation)
    max_consec = 0
    cur_consec = 0
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in rets:
        if r <= 0:
            cur_consec += 1
            max_consec = max(max_consec, cur_consec)
        else:
            cur_consec = 0
        # Assume conservative 25% allocation per trade signal
        equity *= (1.0 + 0.25 * (r / 100.0))
        peak = max(peak, equity)
        dd = (peak - equity) / peak * 100.0
        max_dd = max(max_dd, dd)

    return {
        "trades": n,
        "win_rate_pct": round(win_rate, 2),
        "profit_factor": round(pf, 2),
        "expectancy_pct": round(expectancy, 3),
        "avg_win_pct": round(avg_win, 2),
        "avg_loss_pct": round(-avg_loss, 2),
        "payoff_ratio": round(payoff, 2),
        "avg_bars_held": round(statistics.mean([t.bars_held for t in ordered]), 1),
        "max_consec_losses": max_consec,
        "max_drawdown_pct": round(max_dd, 2),
        "total_compounded_pct": round((equity - 1.0) * 100.0, 2),
        "p_value_vs_50": binom_pvalue_gt_50(len(wins), n),
    }


def classify_verdict(oos: dict, plateau_min_wr: float) -> Tuple[str, str]:
    """Preliminary automated gate before PRO Quant Devil Auditor deep review."""
    if oos["trades"] < 20:
        return "REJECT_LOW_SAMPLE", f"OOS 樣本僅 {oos['trades']} 筆（<20），統計顯著性不足"
    if oos["expectancy_pct"] <= 0 or oos["profit_factor"] < 1.3:
        return "REJECT_NEG_EDGE", f"OOS PF={oos['profit_factor']} / Exp={oos['expectancy_pct']}%，無正期望優勢"
    if oos["win_rate_pct"] >= 70.0 and oos["profit_factor"] >= 1.6 and plateau_min_wr >= 64.0:
        return "CANDIDATE_PASS_70", "達標 70%+ 勝率、PF>=1.6 且參數高原穩健，提報 PRO 驗證官終審"
    if oos["win_rate_pct"] >= 65.0 and oos["profit_factor"] >= 1.5:
        return "ITERATE_NEAR_70", "逼近 70%（65%~69.9%）且正期望值，建議體制濾網師強化濾網"
    return "ITERATE_BELOW_TARGET", f"OOS 勝率 {oos['win_rate_pct']}% 未達 70% 門檻，退回架構師重設計"


# ---------------------------------------------------------------------------
# Main Cross-Market Research Runner
# ---------------------------------------------------------------------------

def run_suite() -> dict:
    now_twt = datetime.now(TWT).strftime("%Y-%m-%d %H:%M:%S")

    universes = {
        "TW_1D": {
            "label": "台股日線短波段 (TW 1D)",
            "benchmark": "^TWII",
            "symbols": [
                "0050.TW", "2330.TW", "2317.TW", "2454.TW", "2308.TW",
                "2382.TW", "3711.TW", "2412.TW", "2881.TW", "2882.TW",
                "2303.TW", "2357.TW",
            ],
            "fetcher": lambda s: fetch_yahoo_daily(s, "5y"),
        },
        "US_1D": {
            "label": "美股日線短波段 (US 1D)",
            "benchmark": "^GSPC",
            "symbols": [
                "SPY", "QQQ", "SMH", "AAPL", "MSFT", "NVDA",
                "AMZN", "GOOGL", "META", "AVGO", "TSM", "JPM",
            ],
            "fetcher": lambda s: fetch_yahoo_daily(s, "5y"),
        },
        "CRYPTO_1D": {
            "label": "加密現貨日線 (Crypto 1D)",
            "benchmark": "BTCUSDT",
            "symbols": ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "LINKUSDT", "AVAXUSDT", "PAXGUSDT"],
            "fetcher": lambda s: fetch_binance_klines(s, "1d", 1000),
        },
        "CRYPTO_4H": {
            "label": "加密現貨 4H 結構 (Crypto 4H)",
            "benchmark": "BTCUSDT",
            "symbols": ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "LINKUSDT", "AVAXUSDT"],
            "fetcher": lambda s: fetch_binance_klines(s, "4h", 3000),
        },
    }

    # Fetch & precompute all datasets
    market_data: Dict[str, dict] = {}
    for mkey, cfg in universes.items():
        print(f"[FETCH] {mkey}: benchmark {cfg['benchmark']} + {len(cfg['symbols'])} symbols...")
        bench_bars = cfg["fetcher"](cfg["benchmark"])
        sym_map = {}
        for sym in cfg["symbols"]:
            try:
                bars = cfg["fetcher"](sym)
                if len(bars) < 260:
                    continue
                sym_map[sym] = {
                    "bars": bars,
                    "ind": precompute_indicators(bars),
                    "bench_ok": align_benchmark_regime(bars, bench_bars),
                    "split_idx": int(len(bars) * 0.65),
                }
            except Exception as exc:
                print(f"  [WARN] Skip {sym}: {exc}")
        market_data[mkey] = {
            "label": cfg["label"],
            "benchmark": cfg["benchmark"],
            "symbols_loaded": list(sym_map.keys()),
            "data": sym_map,
        }

    # Define strategy experiments
    experiments = [
        {
            "id": "TW_S1_RSI2_MR",
            "market": "TW_1D",
            "name": "台股長多體制 × RSI(2) 極端超賣均值回歸",
            "entry_fn": entry_s1_rsi2,
            "exit_fn": exit_sma5,
            "params": {"rsi2_thresh": 12.0, "stop_loss_pct": 6.0, "max_hold": 12},
            "perturb_key": "rsi2_thresh",
            "perturb_vals": [10.0, 12.0, 15.0],
        },
        {
            "id": "TW_S2_CONSEC3_SNAP",
            "market": "TW_1D",
            "name": "台股長多三連黑急殺回測支撐反彈",
            "entry_fn": entry_s2_consec_down,
            "exit_fn": exit_sma5,
            "params": {"rsi2_thresh": 20.0, "stop_loss_pct": 6.0, "max_hold": 12},
            "perturb_key": "rsi2_thresh",
            "perturb_vals": [16.0, 20.0, 25.0],
        },
        {
            "id": "US_S1_RSI2_MR",
            "market": "US_1D",
            "name": "美股長多體制 × RSI(2) 極端超賣均值回歸",
            "entry_fn": entry_s1_rsi2,
            "exit_fn": exit_sma5,
            "params": {"rsi2_thresh": 12.0, "stop_loss_pct": 6.0, "max_hold": 12},
            "perturb_key": "rsi2_thresh",
            "perturb_vals": [10.0, 12.0, 15.0],
        },
        {
            "id": "US_S2_CONSEC3_SNAP",
            "market": "US_1D",
            "name": "美股長多三連黑急殺回測支撐反彈",
            "entry_fn": entry_s2_consec_down,
            "exit_fn": exit_sma5,
            "params": {"rsi2_thresh": 20.0, "stop_loss_pct": 6.0, "max_hold": 12},
            "perturb_key": "rsi2_thresh",
            "perturb_vals": [16.0, 20.0, 25.0],
        },
        {
            "id": "US_S3_BB_RECLAIM",
            "market": "US_1D",
            "name": "美股多頭布林下軌超跌止跌反彈",
            "entry_fn": entry_s3_bb_snap,
            "exit_fn": exit_sma10,
            "params": {"bb_mult": 1.8, "rsi14_thresh": 42.0, "stop_loss_pct": 6.5, "max_hold": 15},
            "perturb_key": "bb_mult",
            "perturb_vals": [1.6, 1.8, 2.0],
        },
        {
            "id": "CRYPTO_1D_S1_RSI2_MR",
            "market": "CRYPTO_1D",
            "name": "加密日線 BTC 保護 × RSI(2) 極端超賣回歸",
            "entry_fn": entry_s1_rsi2,
            "exit_fn": exit_sma5,
            "params": {"rsi2_thresh": 12.0, "stop_loss_pct": 7.0, "max_hold": 10},
            "perturb_key": "rsi2_thresh",
            "perturb_vals": [10.0, 12.0, 15.0],
        },
        {
            "id": "CRYPTO_4H_S4_PULLBACK",
            "market": "CRYPTO_4H",
            "name": "加密 4H BTC 多頭體制 × RSI(2) 急洗回抽",
            "entry_fn": entry_s4_crypto4h_pullback,
            "exit_fn": exit_sma5,
            "params": {"rsi2_thresh": 10.0, "rsi14_thresh": 45.0, "max_atr_pct": 0.045, "stop_loss_pct": 4.5, "max_hold": 30},
            "perturb_key": "rsi2_thresh",
            "perturb_vals": [8.0, 10.0, 12.0],
        },
        {
            "id": "CRYPTO_4H_S3_BB_SNAP",
            "market": "CRYPTO_4H",
            "name": "加密 4H 多頭布林下軌止跌反彈",
            "entry_fn": entry_s3_bb_snap,
            "exit_fn": exit_sma10,
            "params": {"bb_mult": 1.8, "rsi14_thresh": 42.0, "stop_loss_pct": 4.5, "max_hold": 36},
            "perturb_key": "bb_mult",
            "perturb_vals": [1.6, 1.8, 2.0],
        },
    ]

    results_list = []
    for exp in experiments:
        mkey = exp["market"]
        mobj = market_data[mkey]
        all_trades: List[Trade] = []
        for sym, sdata in mobj["data"].items():
            t = simulate_symbol(
                market=mkey,
                symbol=sym,
                bars=sdata["bars"],
                ind=sdata["ind"],
                bench_ok=sdata["bench_ok"],
                strategy_name=exp["id"],
                entry_fn=exp["entry_fn"],
                exit_signal_fn=exp["exit_fn"],
                params=exp["params"],
                split_idx=sdata["split_idx"],
            )
            all_trades.extend(t)

        is_trades = [t for t in all_trades if t.split == "IS"]
        oos_trades = [t for t in all_trades if t.split == "OOS"]

        is_m = compute_metrics(is_trades)
        oos_m = compute_metrics(oos_trades)
        all_m = compute_metrics(all_trades)

        # Parameter plateau check across OOS
        plateau = []
        for pv in exp["perturb_vals"]:
            p_copy = dict(exp["params"])
            p_copy[exp["perturb_key"]] = pv
            p_trades = []
            for sym, sdata in mobj["data"].items():
                p_trades.extend(
                    simulate_symbol(
                        market=mkey,
                        symbol=sym,
                        bars=sdata["bars"],
                        ind=sdata["ind"],
                        bench_ok=sdata["bench_ok"],
                        strategy_name=exp["id"],
                        entry_fn=exp["entry_fn"],
                        exit_signal_fn=exp["exit_fn"],
                        params=p_copy,
                        split_idx=sdata["split_idx"],
                    )
                )
            p_oos = compute_metrics([t for t in p_trades if t.split == "OOS"])
            plateau.append(
                {
                    "param": f"{exp['perturb_key']}={pv}",
                    "oos_trades": p_oos["trades"],
                    "oos_win_rate_pct": p_oos["win_rate_pct"],
                    "oos_pf": p_oos["profit_factor"],
                }
            )

        plateau_min_wr = min(x["oos_win_rate_pct"] for x in plateau) if plateau else 0.0
        verdict, verdict_note = classify_verdict(oos_m, plateau_min_wr)

        # Sample date span
        dates = [t.entry_dt for t in all_trades]
        oos_dates = [t.entry_dt for t in oos_trades]

        results_list.append(
            {
                "id": exp["id"],
                "market": mkey,
                "market_label": mobj["label"],
                "name": exp["name"],
                "params": exp["params"],
                "symbols_tested": len(mobj["symbols_loaded"]),
                "full_span": f"{min(dates)} ~ {max(dates)}" if dates else "N/A",
                "oos_span": f"{min(oos_dates)} ~ {max(oos_dates)}" if oos_dates else "N/A",
                "in_sample": is_m,
                "out_of_sample": oos_m,
                "combined": all_m,
                "parameter_plateau_oos": plateau,
                "verdict": verdict,
                "verdict_note": verdict_note,
                "recent_oos_trades": [asdict(t) for t in sorted(oos_trades, key=lambda x: x.exit_dt)[-8:]],
            }
        )

    summary = {
        "generatedAt": now_twt,
        "timezone": "Asia/Taipei",
        "division": "第四事業部：跨市場量化策略研究院（Quant Strategy Lab）",
        "isolatedFrom": ["alpha-stock-warroom", "crypto-alpha-warroom"],
        "methodology": {
            "execution": "Zero Look-Ahead (Next-Bar Open)",
            "direction": "Pure Spot Long-Only (0x Leverage)",
            "walkForward": "In-Sample 65% / Out-of-Sample 35%",
            "friction": {"TW_stock": "0.635%", "TW_ETF": "0.435%", "US": "0.150%", "Crypto": "0.250%"},
        },
        "universes": {
            k: {"label": v["label"], "benchmark": v["benchmark"], "symbols": v["symbols_loaded"]}
            for k, v in market_data.items()
        },
        "strategies": results_list,
    }

    (RESULTS_DIR / "backtest_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    write_markdown_report(summary)
    return summary


def write_markdown_report(summary: dict) -> None:
    lines = [
        "# 🧪 第四事業部（量化策略研究院）首輪跨市場基準回測報告",
        "",
        f"- **產出時間**：`{summary['generatedAt']} (Asia/Taipei)`",
        "- **隔離聲明**：100% 獨立於二部（`alpha-stock-warroom`）與三部（`crypto-alpha-warroom`）",
        "- **執行模型**：純現貨做多（0x 槓桿）｜零未來函數（次根開盤進場）｜全額扣除真實稅費滑價｜IS 65% / OOS 35% 樣本外切分",
        "",
        "## 一、 首輪 8 組跨市場策略樣本外（OOS）成績單",
        "",
        "| 策略代號 | 市場 | 樣本外交易數 | **OOS 勝率** | IS 勝率 | **OOS PF** | OOS 單筆期望 | 均持倉(K) | OOS MDD | 參數高原最低勝率 | 自動初篩判定 |",
        "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
    ]

    for s in summary["strategies"]:
        oos = s["out_of_sample"]
        ins = s["in_sample"]
        min_wr = min(x["oos_win_rate_pct"] for x in s["parameter_plateau_oos"])
        badge = {
            "CANDIDATE_PASS_70": "✅ 達標 70%+（送審 PRO）",
            "ITERATE_NEAR_70": "🟡 逼近 70%（待濾網強化）",
            "ITERATE_BELOW_TARGET": "🟠 未達標（退回重練）",
            "REJECT_LOW_SAMPLE": "❌ 樣本不足退件",
            "REJECT_NEG_EDGE": "❌ 負期望值退件",
        }.get(s["verdict"], s["verdict"])
        lines.append(
            f"| `{s['id']}` | {s['market']} | {oos['trades']} | **{oos['win_rate_pct']:.1f}%** | "
            f"{ins['win_rate_pct']:.1f}% | **{oos['profit_factor']:.2f}** | {oos['expectancy_pct']:+.2f}% | "
            f"{oos['avg_bars_held']} | {oos['max_drawdown_pct']:.1f}% | {min_wr:.1f}% | {badge} |"
        )

    lines.extend(["", "## 二、 參數高原敏感度與逐項筆記", ""])
    for s in summary["strategies"]:
        oos = s["out_of_sample"]
        plateau_str = " ｜ ".join(
            f"`{x['param']}`: WR {x['oos_win_rate_pct']}% / PF {x['oos_pf']} (n={x['oos_trades']})"
            for x in s["parameter_plateau_oos"]
        )
        lines.extend(
            [
                f"### `{s['id']}` — {s['name']}",
                f"- **回測區間**：全期 `{s['full_span']}` ｜ OOS `{s['oos_span']}`（測試標的 {s['symbols_tested']} 檔）",
                f"- **OOS 統計**：勝率 **{oos['win_rate_pct']}%**（p={oos['p_value_vs_50']}）、PF **{oos['profit_factor']}**、均賺 `{oos['avg_win_pct']:+.2f}%` / 均賠 `{oos['avg_loss_pct']:+.2f}%`、最大連虧 `{oos['max_consec_losses']}` 筆",
                f"- **參數高原（OOS）**：{plateau_str}",
                f"- **初篩結論**：`{s['verdict']}` — {s['verdict_note']}",
                "",
            ]
        )

    (RESULTS_DIR / "BASELINE_REPORT.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    res = run_suite()
    print("\n=== QUANT STRATEGY LAB BASELINE SUMMARY (OOS) ===")
    for s in res["strategies"]:
        oos = s["out_of_sample"]
        print(
            f"{s['id']:22s} | {s['market']:9s} | OOS n={oos['trades']:3d} | "
            f"WR={oos['win_rate_pct']:5.1f}% | PF={oos['profit_factor']:4.2f} | "
            f"Exp={oos['expectancy_pct']:+6.2f}% | MDD={oos['max_drawdown_pct']:4.1f}% | {s['verdict']}"
        )
