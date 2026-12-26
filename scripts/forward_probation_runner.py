#!/usr/bin/env python3
"""
Antigravity Division 4: Quant Strategy Lab
0%-Quota Autonomous Forward Paper Probation Runner ($0 Real Capital)

Monitors PRO-approved probation strategies in `forward_sandbox/ledger.json`:
  - Checks live Binance 1D closed bars (strictly bar[i] close -> bar[i+1] resting orders)
  - Tracks primary (0.6 ATR limit), dual-tranche shadow (50%@0.5 + 50%@0.6), and Core-14 sub-ledger
  - Enforces all 5 PRO Devil Auditor redlines & Kill-Switches automatically
  - 100% physically isolated from Division 2 & Division 3 portfolios
"""
from __future__ import annotations

import json
import math
import sys
from datetime import datetime, timezone, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import research_loop as rl

LEDGER_PATH = ROOT / "forward_sandbox" / "ledger.json"
TWT = timezone(timedelta(hours=8))

# Independent Division 4 Virtual-Capital Paper Accounts ($0 real capital, 100% isolated from Div 2/3)
DEFAULT_PAPER_ACCOUNTS = {
    "TW_50_1D": ("TWD", 1000000.0),
    "US_50_1D": ("USD", 30000.0),
    "CRYPTO_50_1D": ("USD", 15000.0),
    "CRYPTO_50_4H": ("USD", 15000.0),
}


def ensure_paper_account(strat: dict) -> dict:
    cur, init_cap = DEFAULT_PAPER_ACCOUNTS.get(strat.get("market", ""), ("USD", 10000.0))
    acct = strat.get("paperAccount")
    if not isinstance(acct, dict):
        acct = {
            "currency": cur,
            "initialCapital": init_cap,
            "slotWeight": 0.20,
            "cash": init_cap,
            "marketValue": 0.0,
            "totalEquity": init_cap,
            "realizedPnl": 0.0,
            "unrealizedPnl": 0.0,
            "totalReturnPct": 0.0,
            "peakEquity": init_cap,
            "equityCurve": [],
        }
        strat["paperAccount"] = acct
    return acct


def paper_open_position(strat: dict, fill_px: float) -> tuple[float, float]:
    acct = ensure_paper_account(strat)
    weight = float(acct.get("slotWeight", 0.20))
    budget = min(float(acct["cash"]), float(acct["totalEquity"]) * weight)
    if fill_px <= 0 or budget <= 0:
        return 0.0, 0.0
    if acct["currency"] == "TWD":
        qty = float(math.floor(budget / fill_px))
    elif strat.get("market") == "US_50_1D":
        qty = round(budget / fill_px, 4)
    else:
        qty = round(budget / fill_px, 6)
    notional = round(qty * fill_px, 2)
    acct["cash"] = round(max(0.0, float(acct["cash"]) - notional), 2)
    return qty, notional


def paper_close_position(strat: dict, pos: dict, exit_px: float, norm_cost_pct: float) -> tuple[float, float, float, float]:
    acct = ensure_paper_account(strat)
    qty = float(pos.get("qty", 0.0))
    entry_notional = float(pos.get("entryNotional", 0.0))
    if qty <= 0 or entry_notional <= 0:
        return 0.0, 0.0, 0.0, 0.0
    gross_exit = qty * exit_px
    cost_amt = entry_notional * (norm_cost_pct / 100.0)
    net_proceeds = round(gross_exit - cost_amt, 2)
    pnl_amt = round(net_proceeds - entry_notional, 2)
    acct["cash"] = round(float(acct["cash"]) + net_proceeds, 2)
    acct["realizedPnl"] = round(float(acct.get("realizedPnl", 0.0)) + pnl_amt, 2)
    return qty, entry_notional, net_proceeds, pnl_amt


def sync_paper_account_mtm(strat: dict, universe: dict, bar_dt: str) -> dict:
    acct = ensure_paper_account(strat)
    open_pos = strat.get("liveProgress", {}).get("openPositions", [])
    mkt_val = 0.0
    cost_basis = 0.0
    for pos in open_pos:
        sym = pos["symbol"]
        qty = float(pos.get("qty", 0.0))
        entry_notional = float(pos.get("entryNotional", 0.0))
        last_px = float(pos.get("entryPrice", 0.0))
        sdata = universe["data"].get(sym)
        if sdata:
            if bar_dt in sdata["date_to_idx"]:
                last_px = sdata["bars"][sdata["date_to_idx"][bar_dt]].close
            elif sdata["bars"]:
                last_px = sdata["bars"][-1].close
        pos_val = round(qty * last_px, 2)
        pos["lastPrice"] = round(last_px, 6)
        pos["marketValue"] = pos_val
        pos["unrealizedPnl"] = round(pos_val - entry_notional, 2)
        mkt_val += pos_val
        cost_basis += entry_notional
    mkt_val = round(mkt_val, 2)
    unr_pnl = round(mkt_val - cost_basis, 2)
    total_eq = round(float(acct["cash"]) + mkt_val, 2)
    init_cap = float(acct["initialCapital"])
    ret_pct = round((total_eq / init_cap - 1.0) * 100.0, 2) if init_cap > 0 else 0.0
    acct["marketValue"] = mkt_val
    acct["unrealizedPnl"] = unr_pnl
    acct["totalEquity"] = total_eq
    acct["totalReturnPct"] = ret_pct
    acct["peakEquity"] = round(max(float(acct.get("peakEquity", init_cap)), total_eq), 2)
    curve = acct.setdefault("equityCurve", [])
    point = {
        "barDate": bar_dt,
        "equity": total_eq,
        "cash": float(acct["cash"]),
        "marketValue": mkt_val,
        "returnPct": ret_pct,
    }
    if curve and curve[-1].get("barDate") == bar_dt:
        curve[-1] = point
    else:
        curve.append(point)
    acct["equityCurve"] = curve[-180:]
    return acct


def _clamp_pct(v: float) -> int:
    return int(max(0, min(100, round(v))))


def _detect_gap_anomaly(bars: list, idx: int, threshold: float = 0.12) -> float | None:
    """Detect abnormal overnight price gaps (>12%) caused by ex-dividend/split/unadjusted corporate actions."""
    if idx < 1 or idx >= len(bars):
        return None
    prev_c = bars[idx - 1].close
    cur_o = bars[idx].open
    if prev_c <= 0 or cur_o <= 0:
        return None
    gap = (cur_o / prev_c) - 1.0
    if abs(gap) > threshold:
        return round(gap * 100.0, 2)
    return None


def _scan_equity_gap_anomalies(universe: dict, bar_date: str, threshold: float = 0.12) -> list[dict]:
    anomalies = []
    for sym, sdata in universe.get("data", {}).items():
        if bar_date not in sdata.get("date_to_idx", {}):
            continue
        idx = sdata["date_to_idx"][bar_date]
        gp = _detect_gap_anomaly(sdata["bars"], idx, threshold=threshold)
        if gp is not None:
            anomalies.append({
                "symbol": sym,
                "name": TW_STOCK_NAMES.get(sym, sym),
                "barDate": bar_date,
                "gapPct": gp,
                "note": f"開盤跳空 {gp:+.1f}%（疑除權息/分割/財報跳空，已自動攔截防假成交）",
            })
    anomalies.sort(key=lambda x: abs(x["gapPct"]), reverse=True)
    return anomalies[:8]


def compute_graduation_progress(strat: dict, default_criteria: dict) -> dict:
    crit = dict(default_criteria or {})
    ov = strat.get("graduationCriteriaOverride") or strat.get("graduationOverride") or {}
    crit.update(ov)
    prog = strat.get("liveProgress", {})
    st = prog.get("stats", {})

    days_el = int(prog.get("calendarDaysElapsed", 0))
    min_days = int(crit.get("minCalendarDays", 30))
    closed_n = int(st.get("closedCount", 0))
    min_trades = int(crit.get("minClosedForwardTrades", 15))
    uniq_d = int(st.get("uniqueEntryDays", 0))
    min_uniq_d = int(crit.get("minUniqueEntryDays", 10))
    wr = float(st.get("winRatePct", 0.0))
    min_wr = float(crit.get("minForwardWinRatePct", 65.0))
    pf = float(st.get("profitFactor", 0.0))
    min_pf = float(crit.get("minForwardProfitFactor", 1.35))
    mdd = float(st.get("intradayMtmMddPct", 0.0))
    max_mdd = float(crit.get("maxIntradayMtmDrawdownPct", 12.0))
    killed = bool(st.get("killSwitchTriggered", False))
    kill_reason = st.get("killSwitchReason")

    ready = (
        not killed
        and days_el >= min_days
        and closed_n >= min_trades
        and uniq_d >= min_uniq_d
        and wr >= min_wr
        and pf >= min_pf
        and mdd <= max_mdd
    )
    gp = {
        "daysElapsed": days_el,
        "minDays": min_days,
        "daysPct": _clamp_pct(days_el / max(1, min_days) * 100.0),
        "closedTrades": closed_n,
        "minTrades": min_trades,
        "tradesPct": _clamp_pct(closed_n / max(1, min_trades) * 100.0),
        "uniqueDays": uniq_d,
        "minUniqueDays": min_uniq_d,
        "winRatePct": wr,
        "minWinRatePct": min_wr,
        "profitFactor": pf,
        "minProfitFactor": min_pf,
        "intradayMtmMddPct": mdd,
        "maxMtmMddPct": max_mdd,
        "killSwitchTriggered": killed,
        "killSwitchReason": kill_reason,
        "readyForGraduation": ready,
    }
    prog["graduationProgress"] = gp
    return gp


def _build_crypto_1d_radar(universe: dict, last_date: str, p: dict) -> list[dict]:
    cands = []
    for sym, sdata in universe.get("data", {}).items():
        if last_date not in sdata.get("date_to_idx", {}):
            continue
        i = sdata["date_to_idx"][last_date]
        if i < 205:
            continue
        b = sdata["bars"][i]
        ind = sdata["ind"]
        s200, s50, r2, atr, r60 = ind["sma200"][i], ind["sma50"][i], ind["rsi2"][i], ind["atr14"][i], ind["ret60d"][i]
        br60 = sdata["bench"][i].get("ret60d")
        if None in (s200, s50, r2, atr) or atr <= 0:
            continue
        trend_ok = b.close > s200 and b.close > s50 * 0.95
        atr_pct = atr / b.close
        rs60 = round(r60 - br60, 1) if (r60 is not None and br60 is not None) else 0.0
        ready = trend_ok and r2 < p.get("rsi2_max", 22.0) and atr_pct <= p.get("max_atr_pct", 0.10) and rs60 >= p.get("min_rs60", -5.0)
        score = (0 if ready else (100 if trend_ok else 300)) + r2 + ind["ibs"][i] * 20.0
        cands.append((score, {
            "symbol": sym,
            "name": sym.replace("USDT", ""),
            "close": round(b.close, 4 if b.close < 10 else 2),
            "metricLabel": f"RSI2 {r2:.1f} · RS60 {rs60:+.1f}% · ATR {atr_pct*100:.1f}%",
            "trendOk": trend_ok,
            "readyNow": ready,
        }))
    cands.sort(key=lambda x: (x[0], x[1]["symbol"]))
    return [x[1] for x in cands[:5]]


def _build_us_1d_radar(universe: dict, last_date: str, p: dict) -> list[dict]:
    cands = []
    for sym, sdata in universe.get("data", {}).items():
        if last_date not in sdata.get("date_to_idx", {}):
            continue
        i = sdata["date_to_idx"][last_date]
        if i < 205:
            continue
        b = sdata["bars"][i]
        ind = sdata["ind"]
        s200, s50, r2, r60 = ind["sma200"][i], ind["sma50"][i], ind["rsi2"][i], ind["ret60d"][i]
        br60 = sdata["bench"][i].get("ret60d")
        if None in (s200, s50, r2, r60, br60):
            continue
        rs60 = round(r60 - br60, 1)
        trend_ok = b.close > s200 and s50 > s200
        ready = trend_ok and rs60 >= p.get("min_rs60", 5.0) and r2 < 35.0
        # Rank RS leaders on pullbacks highest
        score = (0 if ready else (100 if trend_ok else 300)) - rs60 * 0.6 + r2 * 0.4
        cands.append((score, {
            "symbol": sym,
            "name": sym,
            "close": round(b.close, 2),
            "metricLabel": f"RS60 {rs60:+.1f}% · RSI2 {r2:.1f}",
            "trendOk": trend_ok,
            "readyNow": ready,
        }))
    cands.sort(key=lambda x: (x[0], x[1]["symbol"]))
    return [x[1] for x in cands[:5]]


def _build_tw_1d_radar(universe: dict, last_date: str, p: dict) -> list[dict]:
    cands = []
    for sym, sdata in universe.get("data", {}).items():
        if last_date not in sdata.get("date_to_idx", {}):
            continue
        i = sdata["date_to_idx"][last_date]
        if i < 205:
            continue
        b = sdata["bars"][i]
        ind = sdata["ind"]
        s200, s50, r2, atr = ind["sma200"][i], ind["sma50"][i], ind["rsi2"][i], ind["atr14"][i]
        if None in (s200, s50, r2, atr) or atr <= 0:
            continue
        trend_ok = b.close > s200 and s50 > s200
        atr_pct = atr / b.close
        ready = trend_ok and r2 < 35.0 and atr_pct <= p.get("max_atr_pct", 0.05)
        score = (0 if ready else (100 if trend_ok else 300)) + r2 + ind["ibs"][i] * 25.0
        cands.append((score, {
            "symbol": sym,
            "name": TW_STOCK_NAMES.get(sym, sym.replace(".TW", "")),
            "close": round(b.close, 2),
            "metricLabel": f"RSI2 {r2:.1f} · IBS {ind['ibs'][i]:.2f} · ATR {atr_pct*100:.1f}%",
            "trendOk": trend_ok,
            "readyNow": ready,
        }))
    cands.sort(key=lambda x: (x[0], x[1]["symbol"]))
    return [x[1] for x in cands[:5]]


def _build_crypto_4h_radar(universe: dict, last_dt: str, p: dict) -> list[dict]:
    cands = []
    for sym, sdata in universe.get("data", {}).items():
        if last_dt not in sdata.get("date_to_idx", {}):
            continue
        i = sdata["date_to_idx"][last_dt]
        if i < 1205:
            continue
        b = sdata["bars"][i]
        ind = sdata["ind"]
        s1200, s300, datr, r60 = ind["sma1200"][i], ind["sma300"][i], ind["datr14"][i], ind["ret60d"][i]
        br60 = sdata["bench"][i].get("ret60d")
        if None in (s1200, s300, datr) or datr <= 0:
            continue
        dip_k = (sdata["bars"][i - 6].close - b.close) / datr
        datr_pct = datr / b.close
        rs60 = round(r60 - br60, 1) if (r60 is not None and br60 is not None) else 0.0
        trend_ok = b.close > s1200 and s300 > s1200
        ready = trend_ok and dip_k >= p.get("dip_datr", 1.25) and datr_pct >= p.get("min_datr_pct", 0.020)
        score = (0 if ready else (100 if trend_ok else 300)) - dip_k * 20.0 - rs60 * 0.25
        cands.append((score, {
            "symbol": sym,
            "name": sym.replace("USDT", ""),
            "close": round(b.close, 4 if b.close < 10 else 2),
            "metricLabel": f"24h急跌 {dip_k:+.2f}ATR · RS60 {rs60:+.1f}% · dATR {datr_pct*100:.1f}%",
            "trendOk": trend_ok,
            "readyNow": ready,
        }))
    cands.sort(key=lambda x: (x[0], x[1]["symbol"]))
    return [x[1] for x in cands[:5]]


def run_crypto_g6_daily_check(strat: dict, universe: dict) -> dict:
    ensure_paper_account(strat)
    p = strat["parametersFrozen"]
    prog = strat["liveProgress"]
    now_twt = datetime.now(TWT)
    enrolled_dt = datetime.strptime(strat["enrolledAt"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=TWT)
    prog["calendarDaysElapsed"] = max(0, (now_twt - enrolled_dt).days)
    prog["lastCheckedAt"] = now_twt.strftime("%Y-%m-%d %H:%M:%S")

    btc_data = universe["data"].get("BTCUSDT")
    if not btc_data or len(btc_data["bars"]) < 210:
        return prog

    btc_bars = btc_data["bars"]
    btc_ind = btc_data["ind"]
    last_i = len(btc_bars) - 1
    last_bar = btc_bars[last_i]
    last_date = last_bar.dt[:10]

    btc_close = last_bar.close
    btc_s200 = btc_ind["sma200"][last_i]
    btc_s50 = btc_ind["sma50"][last_i]
    b50_val = btc_ind["breadth50"][last_i]
    btc_gt_200 = bool(btc_s200 and btc_close > btc_s200)
    btc_strong = bool(btc_gt_200 and btc_s50 and btc_close > btc_s50 * 0.985)
    regime_active = bool(btc_strong and b50_val >= p["min_breadth50"])

    dist_200_pct = ((btc_close / btc_s200) - 1.0) * 100.0 if btc_s200 else 0.0
    dist_50_pct = ((btc_close / (btc_s50 * 0.985)) - 1.0) * 100.0 if btc_s50 else 0.0
    b50_pct = round(b50_val * 100.0, 1)
    min_b50_pct = round(p["min_breadth50"] * 100.0, 1)
    distance_items = [
        {
            "label": "BTC 站穩年線 (200MA)",
            "current": f"${btc_close:,.0f}",
            "target": f"> ${btc_s200:,.0f}" if btc_s200 else "—",
            "met": btc_gt_200,
            "gapText": f"已站上 {dist_200_pct:+.1f}%" if btc_gt_200 else f"尚差 {abs(dist_200_pct):.1f}%",
            "progressPct": 100 if btc_gt_200 else _clamp_pct(100.0 + dist_200_pct * 2.0),
        },
        {
            "label": "BTC 強多趨勢 (>0.985×50MA)",
            "current": f"${btc_close:,.0f}",
            "target": f"> ${btc_s50 * 0.985:,.0f}" if btc_s50 else "—",
            "met": bool(btc_s50 and btc_close > btc_s50 * 0.985),
            "gapText": f"已站上 {dist_50_pct:+.1f}%" if dist_50_pct > 0 else f"尚差 {abs(dist_50_pct):.1f}%",
            "progressPct": 100 if dist_50_pct > 0 else _clamp_pct(100.0 + dist_50_pct * 3.0),
        },
        {
            "label": f"50幣多頭廣度 (≥{min_b50_pct:.0f}%)",
            "current": f"{b50_pct:.1f}%",
            "target": f"≥ {min_b50_pct:.0f}%",
            "met": b50_val >= p["min_breadth50"],
            "gapText": "已達標" if b50_val >= p["min_breadth50"] else f"尚差 {min_b50_pct - b50_pct:.1f}%",
            "progressPct": _clamp_pct(b50_pct / max(1.0, min_b50_pct) * 100.0),
        },
    ]

    prog["latestRegime"] = {
        "asOfClosedBar": last_date,
        "btcClose": round(btc_close, 2),
        "btcSma200": round(btc_s200, 2) if btc_s200 else None,
        "btcSma50": round(btc_s50, 2) if btc_s50 else None,
        "breadth50Pct": b50_pct,
        "btcStrongBull": btc_strong,
        "regimeActiveForEntries": regime_active,
        "regimeNote": (
            "🟢 BTC強多且50幣廣度≥50%，允許產出隔日 Ex-Ante 限價掛單"
            if regime_active
            else "🛡️ 體制保護空手待命（BTC未站穩強多或50幣廣度<50%，0 曝險）"
        ),
        "distanceToTrigger": distance_items,
        "topCandidates": _build_crypto_1d_radar(universe, last_date, p),
    }

    # Avoid duplicating daily evaluation for the same closed bar date
    already_logged = any(row.get("barDate") == last_date for row in prog.get("dailyCheckLog", []))
    if already_logged:
        sync_paper_account_mtm(strat, universe, last_date)
        return prog

    # 1. Resolve yesterday's pending resting orders against `last_bar` (if barDate > orderSignalDate)
    stats = prog["stats"]
    open_pos = prog.get("openPositions", [])
    still_pending = []
    for ord_item in prog.get("pendingOrders", []):
        if last_date <= ord_item["signalDate"]:
            still_pending.append(ord_item)
            continue
        sym = ord_item["symbol"]
        sdata = universe["data"].get(sym)
        if not sdata or last_date not in sdata["date_to_idx"]:
            continue
        b = sdata["bars"][sdata["date_to_idx"][last_date]]
        lim = ord_item["limitPrice"]
        if b.low <= lim * rl.LIMIT_PENETRATION_MULT:
            fill_px = min(b.open, lim)
            qty, entry_notional = paper_open_position(strat, fill_px)
            stats["ordersFilled"] += 1
            open_pos.append({
                "symbol": sym,
                "isCore14": sym in rl.CRYPTO_CORE_14,
                "entryDate": last_date,
                "entryPrice": round(fill_px, 6),
                "qty": qty,
                "entryNotional": entry_notional,
                "stopPrice": round(fill_px * (1.0 - p["stop_loss_pct"] / 100.0), 6),
                "barsHeld": 1,
                "pendingExitNextOpen": False,
            })
    prog["pendingOrders"] = still_pending

    # 2. Check open positions for exits (strictly causal: stop -> signal -> time stop)
    remaining_open = []
    closed = prog.get("closedTrades", [])
    core14_closed = prog.get("core14ClosedTrades", [])
    for pos in open_pos:
        sym = pos["symbol"]
        sdata = universe["data"].get(sym)
        if not sdata or last_date not in sdata["date_to_idx"]:
            remaining_open.append(pos)
            continue
        idx = sdata["date_to_idx"][last_date]
        b = sdata["bars"][idx]
        s5 = sdata["ind"]["sma5"][idx]
        exit_px = exit_reason = None
        if pos.get("pendingExitNextOpen") and last_date > pos["entryDate"]:
            exit_px, exit_reason = b.open, "SIGNAL_EXIT"
        elif last_date > pos["entryDate"] and b.open <= pos["stopPrice"]:
            exit_px, exit_reason = b.open, "STOP_GAP"
        elif b.low <= pos["stopPrice"]:
            exit_px, exit_reason = pos["stopPrice"], "STOP_LOSS"
        elif pos["barsHeld"] >= p["max_hold"]:
            exit_px, exit_reason = b.open, "TIME_STOP"
        elif last_date > pos["entryDate"] and s5 is not None and b.close > s5:
            pos["pendingExitNextOpen"] = True

        if exit_px is not None:
            norm_cost, _ = rl.round_trip_costs_pct("CRYPTO_50_1D", sym)
            gross_ret = (exit_px - pos["entryPrice"]) / pos["entryPrice"] * 100.0
            net_ret = round(gross_ret - norm_cost, 3)
            qty, entry_notional, exit_notional, pnl_amt = paper_close_position(strat, pos, exit_px, norm_cost)
            rec = {
                "symbol": sym,
                "isCore14": pos["isCore14"],
                "entryDate": pos["entryDate"],
                "exitDate": last_date,
                "entryPrice": pos["entryPrice"],
                "exitPrice": round(exit_px, 6),
                "qty": qty,
                "entryNotional": entry_notional,
                "exitNotional": exit_notional,
                "pnlAmt": pnl_amt,
                "barsHeld": pos["barsHeld"],
                "netRetPct": net_ret,
                "exitReason": exit_reason,
            }
            closed.append(rec)
            if pos["isCore14"]:
                core14_closed.append(rec)
        else:
            pos["barsHeld"] = pos.get("barsHeld", 1) + (1 if last_date > pos["entryDate"] else 0)
            remaining_open.append(pos)

    prog["openPositions"] = remaining_open
    prog["closedTrades"] = closed
    prog["core14ClosedTrades"] = core14_closed
    sync_paper_account_mtm(strat, universe, last_date)

    # 3. Generate tomorrow's Ex-Ante resting orders (if regimeActive and free slots > 0)
    new_orders = []
    if regime_active and not stats.get("killSwitchTriggered"):
        free_slots = p["max_slots"] - len(remaining_open)
        order_cap = min(free_slots, p["max_entries_per_day"])
        if order_cap > 0:
            active_syms = {x["symbol"] for x in remaining_open}
            cands = []
            for sym, sdata in universe["data"].items():
                if sym in active_syms or last_date not in sdata["date_to_idx"]:
                    continue
                i = sdata["date_to_idx"][last_date]
                if i < 205:
                    continue
                if rl.entry_g5_institutional_flush(i, sdata["bars"], sdata["ind"], sdata["bench"], sdata["aux"], p):
                    atr_i = sdata["ind"]["atr14"][i]
                    if atr_i and atr_i > 0:
                        rank = (sdata["ind"]["rsi2"][i] or 50.0) + sdata["ind"]["ibs"][i] * 25.0
                        lim06 = round(sdata["bars"][i].close - p["limit_dip_atr"] * atr_i, 6)
                        lim05 = round(sdata["bars"][i].close - 0.5 * atr_i, 6)
                        cands.append((round(rank, 4), sym, lim06, lim05, round(sdata["bars"][i].close, 6)))
            cands.sort(key=lambda x: (x[0], x[1]))
            for rank, sym, lim06, lim05, close_px in cands[:order_cap]:
                stats["ordersPlaced"] += 1
                new_orders.append({
                    "signalDate": last_date,
                    "symbol": sym,
                    "isCore14": sym in rl.CRYPTO_CORE_14,
                    "rankScore": rank,
                    "signalClose": close_px,
                    "limitPrice": lim06,
                    "shadowLimit05Price": lim05,
                    "penetrationTrigger": round(lim06 * rl.LIMIT_PENETRATION_MULT, 6),
                })
    prog["pendingOrders"].extend(new_orders)

    # 4. Recompute live stats & enforce PRO Auditor Kill-Switches
    rets = [t["netRetPct"] for t in closed]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    gw, gl = sum(wins), abs(sum(losses))
    pf = round(gw / gl, 2) if gl > 0 else (99.0 if gw > 0 else 0.0)
    wr = round(len(wins) / len(rets) * 100.0, 2) if rets else 0.0
    consec = 0
    for r in reversed(rets):
        if r <= 0:
            consec += 1
        else:
            break
    eq = peak = 1.0
    mdd = 0.0
    for r in rets:
        eq *= (1.0 + 0.20 * (r / 100.0))
        peak = max(peak, eq)
        mdd = max(mdd, (peak - eq) / peak * 100.0)

    # Include unrealized open drawdown on latest bar low
    unr_low = 0.0
    for pos in remaining_open:
        sdata = universe["data"].get(pos["symbol"])
        if sdata and last_date in sdata["date_to_idx"]:
            low_px = sdata["bars"][sdata["date_to_idx"][last_date]].low
            unr_low += 0.20 * ((low_px - pos["entryPrice"]) / pos["entryPrice"])
    intra_eq = eq * max(0.05, 1.0 + unr_low)
    mdd = max(mdd, (peak - intra_eq) / peak * 100.0)

    stats["closedCount"] = len(closed)
    stats["uniqueEntryDays"] = len({t["entryDate"] for t in closed})
    stats["winRatePct"] = wr
    stats["profitFactor"] = pf
    stats["consecLosses"] = consec
    stats["intradayMtmMddPct"] = round(mdd, 2)
    stats["fillRatePct"] = round(stats["ordersFilled"] / stats["ordersPlaced"] * 100.0, 1) if stats["ordersPlaced"] else 0.0

    # Kill-Switch enforcement
    kill_reason = None
    if stats["intradayMtmMddPct"] > 12.0:
        kill_reason = f"Intraday MTM MDD {stats['intradayMtmMddPct']}% > 12.0%"
    elif consec >= 5:
        kill_reason = f"連續虧損 {consec} 筆 (≥5)"
    elif len(closed) >= 10 and (wr < 60.0 or pf < 1.25):
        kill_reason = f"滿10筆績效衰減 (WR {wr}% / PF {pf})"
    if kill_reason:
        stats["killSwitchTriggered"] = True
        stats["killSwitchReason"] = kill_reason
        strat["status"] = "KILLED_BY_DECAY_TRIGGER"

    prog["dailyCheckLog"].append({
        "barDate": last_date,
        "checkedAt": prog["lastCheckedAt"],
        "btcClose": round(btc_close, 2),
        "breadth50Pct": round(b50_val * 100.0, 1),
        "regimeActive": regime_active,
        "newOrdersCount": len(new_orders),
        "openPositionsCount": len(remaining_open),
        "closedCount": len(closed),
    })
    prog["dailyCheckLog"] = prog["dailyCheckLog"][-90:]
    return prog


def run_us_g7r_daily_check(strat: dict, universe: dict) -> dict:
    p = strat["parametersFrozen"]
    p_shadow = strat.get("shadowLeanParameters")
    trig = strat.get("decayTriggersOverride", {})
    prog = strat["liveProgress"]
    now_twt = datetime.now(TWT)
    enrolled_dt = datetime.strptime(strat["enrolledAt"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=TWT)
    prog["calendarDaysElapsed"] = max(0, (now_twt - enrolled_dt).days)
    prog["lastCheckedAt"] = now_twt.strftime("%Y-%m-%d %H:%M:%S")

    # Pick anchor symbol (AAPL or first valid US stock with >=210 bars) to read aligned ^GSPC & ^VIX
    anchor_sym = "AAPL" if "AAPL" in universe["data"] else next(iter(universe["data"]), None)
    if not anchor_sym or len(universe["data"][anchor_sym]["bars"]) < 210:
        return prog

    adata = universe["data"][anchor_sym]
    last_i = len(adata["bars"]) - 1
    last_date = adata["bars"][last_i].dt[:10]
    bi = adata["bench"][last_i]
    ai = adata["aux"][last_i]

    spx_close = bi.get("close")
    spx_s20 = bi.get("sma20")
    spx_s50 = bi.get("sma50")
    spx_s200 = bi.get("sma200")
    spx_rsi2 = adata["ind"]["bench_rsi2"][last_i]
    vix_close = ai.get("close")
    vix_s20 = ai.get("sma20")
    vix_ratio = round(vix_close / vix_s20, 3) if (vix_close and vix_s20 and vix_s20 > 0) else None

    bull_align = bool(
        spx_close and spx_s20 and spx_s50 and spx_s200
        and spx_close > spx_s200 and spx_s50 > spx_s200 and spx_s20 > spx_s50
    )
    vix_ok = bool(
        vix_close is not None and vix_close <= p["max_vix"]
        and (vix_ratio is None or vix_ratio <= p["max_vix_spike"])
    )
    dip_ok = bool(spx_rsi2 is not None and spx_rsi2 < p["bench_rsi2_max"])
    regime_active = bool(bull_align and vix_ok and dip_ok)

    if regime_active:
        regime_note = "🟢 SPX 多頭排列(20>50>200)＋短線急跌(RSI2<15)＋VIX受控，允許產出次日開盤單"
    elif not bull_align:
        regime_note = "🛡️ SPX 未達多頭排列(20>50>200MA)，體制空手保護（0 曝險）"
    elif not vix_ok:
        regime_note = "🛡️ VIX 偏高或突波超標（防恐慌擴散），暫停進場"
    else:
        regime_note = "⏳ SPX 多頭且 VIX 受控，等待大盤短線急跌(RSI2<15)觸發系統性回踩訊號"

    spx_dist_200 = ((spx_close / spx_s200) - 1.0) * 100.0 if (spx_close and spx_s200) else 0.0
    us_gap_anomalies = _scan_equity_gap_anomalies(universe, last_date, threshold=0.12)
    us_distance = [
        {
            "label": "SPX 多頭排列 (20>50>200MA)",
            "current": f"{spx_close:,.0f}" if spx_close else "—",
            "target": f">200MA ({spx_s200:,.0f})" if spx_s200 else "20>50>200",
            "met": bull_align,
            "gapText": f"多頭排列 ({spx_dist_200:+.1f}%)" if bull_align else f"均線未多排 (距年線 {spx_dist_200:+.1f}%)",
            "progressPct": 100 if bull_align else _clamp_pct(60.0 + spx_dist_200 * 3.0),
        },
        {
            "label": f"VIX 受控 (≤{p['max_vix']:.0f} & 突波≤{p['max_vix_spike']}x)",
            "current": f"{vix_close:.1f} ({vix_ratio:.2f}x)" if (vix_close and vix_ratio) else "—",
            "target": f"≤{p['max_vix']:.0f} / ≤{p['max_vix_spike']}x",
            "met": vix_ok,
            "gapText": "恐慌受控" if vix_ok else "VIX 偏高或突波超標",
            "progressPct": 100 if vix_ok else _clamp_pct(100.0 - max(0.0, (vix_close or 30.0) - p["max_vix"]) * 5.0),
        },
        {
            "label": f"SPX 短線急跌觸發 (RSI2 < {p['bench_rsi2_max']:.0f})",
            "current": f"{spx_rsi2:.1f}" if spx_rsi2 is not None else "—",
            "target": f"< {p['bench_rsi2_max']:.0f}",
            "met": dip_ok,
            "gapText": "已觸發急跌買點！" if dip_ok else (f"尚高出 {spx_rsi2 - p['bench_rsi2_max']:.1f} 點" if spx_rsi2 is not None else "—"),
            "progressPct": 100 if dip_ok else _clamp_pct((100.0 - (spx_rsi2 or 50.0)) / (100.0 - p["bench_rsi2_max"]) * 100.0),
        },
    ]

    prog["latestRegime"] = {
        "asOfClosedBar": last_date,
        "spxClose": round(spx_close, 2) if spx_close else None,
        "spxRsi2": round(spx_rsi2, 1) if spx_rsi2 is not None else None,
        "spxBullAlign2050200": bull_align,
        "vixClose": round(vix_close, 2) if vix_close else None,
        "vixSpikeRatio": vix_ratio,
        "regimeActiveForEntries": regime_active,
        "regimeNote": regime_note,
        "distanceToTrigger": us_distance,
        "topCandidates": _build_us_1d_radar(universe, last_date, p),
        "gapAnomalies": us_gap_anomalies,
    }

    already_logged = any(row.get("barDate") == last_date for row in prog.get("dailyCheckLog", []))
    if already_logged:
        sync_paper_account_mtm(strat, universe, last_date)
        return prog

    stats = prog["stats"]
    open_pos = prog.get("openPositions", [])
    still_pending = []
    # 1. Resolve yesterday's Next-Bar Open orders against `last_date` (100% fill at b.open, guarded against >12% corporate-action gap)
    for ord_item in prog.get("pendingOrders", []):
        if last_date <= ord_item["signalDate"]:
            still_pending.append(ord_item)
            continue
        sym = ord_item["symbol"]
        sdata = universe["data"].get(sym)
        if not sdata or last_date not in sdata["date_to_idx"]:
            continue
        idx = sdata["date_to_idx"][last_date]
        gap_anom = _detect_gap_anomaly(sdata["bars"], idx, threshold=0.12)
        if gap_anom is not None:
            prog.setdefault("gapAnomalyWarnings", []).append({
                "barDate": last_date,
                "symbol": sym,
                "gapPct": gap_anom,
                "action": "SKIPPED_FILL_EXDIV_OR_SPLIT_GUARD",
            })
            continue
        b = sdata["bars"][idx]
        fill_px = b.open
        qty, entry_notional = paper_open_position(strat, fill_px)
        stats["ordersFilled"] += 1
        open_pos.append({
            "symbol": sym,
            "entryDate": last_date,
            "entryPrice": round(fill_px, 4),
            "qty": qty,
            "entryNotional": entry_notional,
            "stopPrice": round(fill_px * (1.0 - p["stop_loss_pct"] / 100.0), 4),
            "barsHeld": 1,
            "pendingExitNextOpen": False,
        })
    prog["pendingOrders"] = still_pending

    # 2. Check open positions for exits (strictly causal: next-open signal -> stop gap -> stop -> time stop -> exit_high5 check)
    remaining_open = []
    closed = prog.get("closedTrades", [])
    for pos in open_pos:
        sym = pos["symbol"]
        sdata = universe["data"].get(sym)
        if not sdata or last_date not in sdata["date_to_idx"]:
            remaining_open.append(pos)
            continue
        idx = sdata["date_to_idx"][last_date]
        b = sdata["bars"][idx]
        exit_px = exit_reason = None
        if pos.get("pendingExitNextOpen") and last_date > pos["entryDate"]:
            exit_px, exit_reason = b.open, "SIGNAL_EXIT"
        elif last_date > pos["entryDate"] and b.open <= pos["stopPrice"]:
            exit_px, exit_reason = b.open, "STOP_GAP"
        elif b.low <= pos["stopPrice"]:
            exit_px, exit_reason = pos["stopPrice"], "STOP_LOSS"
        elif pos["barsHeld"] >= p["max_hold"]:
            exit_px, exit_reason = b.open, "TIME_STOP"
        elif rl.exit_high5(idx, sdata["bars"], sdata["ind"], p):
            pos["pendingExitNextOpen"] = True

        if exit_px is not None:
            norm_cost, _ = rl.round_trip_costs_pct("US_50_1D", sym)
            gross_ret = (exit_px - pos["entryPrice"]) / pos["entryPrice"] * 100.0
            net_ret = round(gross_ret - norm_cost, 3)
            qty, entry_notional, exit_notional, pnl_amt = paper_close_position(strat, pos, exit_px, norm_cost)
            closed.append({
                "symbol": sym,
                "entryDate": pos["entryDate"],
                "exitDate": last_date,
                "entryPrice": pos["entryPrice"],
                "exitPrice": round(exit_px, 4),
                "qty": qty,
                "entryNotional": entry_notional,
                "exitNotional": exit_notional,
                "pnlAmt": pnl_amt,
                "barsHeld": pos["barsHeld"],
                "netRetPct": net_ret,
                "exitReason": exit_reason,
            })
        else:
            pos["barsHeld"] = pos.get("barsHeld", 1) + (1 if last_date > pos["entryDate"] else 0)
            remaining_open.append(pos)

    prog["openPositions"] = remaining_open
    prog["closedTrades"] = closed
    sync_paper_account_mtm(strat, universe, last_date)

    # 3. Generate tomorrow's Next-Bar Open orders (rs_leader causal ranking)
    new_orders = []
    if regime_active and not stats.get("killSwitchTriggered"):
        free_slots = p["max_slots"] - len(remaining_open)
        order_cap = min(free_slots, p["max_entries_per_day"])
        if order_cap > 0:
            active_syms = {x["symbol"] for x in remaining_open}
            cands = []
            for sym, sdata in universe["data"].items():
                if sym in active_syms or last_date not in sdata["date_to_idx"]:
                    continue
                i = sdata["date_to_idx"][last_date]
                if i < 205:
                    continue
                if rl.entry_g5_institutional_flush(i, sdata["bars"], sdata["ind"], sdata["bench"], sdata["aux"], p):
                    rank = rl.compute_causal_rank_score(i, sdata["bars"], sdata["ind"], p)
                    cands.append((round(rank, 4), sym, round(sdata["bars"][i].close, 4)))
            cands.sort(key=lambda x: (x[0], x[1]))
            for rank, sym, close_px in cands[:order_cap]:
                stats["ordersPlaced"] += 1
                new_orders.append({
                    "signalDate": last_date,
                    "symbol": sym,
                    "rankScore": rank,
                    "signalClose": close_px,
                    "orderType": "NEXT_BAR_OPEN",
                })
    prog["pendingOrders"].extend(new_orders)

    # 3b. Shadow Lean Tracker (bench_rsi2_max=18.0, ex bench_50_gt_200 & ex max_vix)
    shadow_syms = []
    if p_shadow:
        scands = []
        for sym, sdata in universe["data"].items():
            if last_date not in sdata["date_to_idx"]:
                continue
            i = sdata["date_to_idx"][last_date]
            if i < 205:
                continue
            if rl.entry_g5_institutional_flush(i, sdata["bars"], sdata["ind"], sdata["bench"], sdata["aux"], p_shadow):
                rank = rl.compute_causal_rank_score(i, sdata["bars"], sdata["ind"], p_shadow)
                scands.append((round(rank, 4), sym))
        scands.sort(key=lambda x: (x[0], x[1]))
        shadow_syms = [x[1] for x in scands[: p_shadow.get("max_entries_per_day", 2)]]
        if shadow_syms:
            prog.setdefault("shadowLeanDailySignals", []).append({"barDate": last_date, "symbols": shadow_syms})
            prog["shadowLeanDailySignals"] = prog["shadowLeanDailySignals"][-90:]

    # 4. Recompute live stats & enforce PRO US Kill-Switches
    rets = [t["netRetPct"] for t in closed]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    gw, gl = sum(wins), abs(sum(losses))
    pf = round(gw / gl, 2) if gl > 0 else (99.0 if gw > 0 else 0.0)
    wr = round(len(wins) / len(rets) * 100.0, 2) if rets else 0.0
    consec = 0
    for r in reversed(rets):
        if r <= 0:
            consec += 1
        else:
            break
    monthly_stops: dict[str, int] = {}
    for t in closed:
        if t.get("exitReason") in ("STOP_LOSS", "STOP_GAP"):
            ym = t["exitDate"][:7]
            monthly_stops[ym] = monthly_stops.get(ym, 0) + 1
    max_mo_stops = max(monthly_stops.values(), default=0)

    eq = peak = 1.0
    mdd = 0.0
    for r in rets:
        eq *= (1.0 + 0.20 * (r / 100.0))
        peak = max(peak, eq)
        mdd = max(mdd, (peak - eq) / peak * 100.0)
    unr_low = 0.0
    for pos in remaining_open:
        sdata = universe["data"].get(pos["symbol"])
        if sdata and last_date in sdata["date_to_idx"]:
            low_px = sdata["bars"][sdata["date_to_idx"][last_date]].low
            unr_low += 0.20 * ((low_px - pos["entryPrice"]) / pos["entryPrice"])
    intra_eq = eq * max(0.05, 1.0 + unr_low)
    mdd = max(mdd, (peak - intra_eq) / peak * 100.0)

    stats["closedCount"] = len(closed)
    stats["uniqueEntryDays"] = len({t["entryDate"] for t in closed})
    stats["uniqueEntryMonths"] = len({t["entryDate"][:7] for t in closed})
    stats["winRatePct"] = wr
    stats["profitFactor"] = pf
    stats["consecLosses"] = consec
    stats["maxMonthlyHardStops"] = max_mo_stops
    stats["intradayMtmMddPct"] = round(mdd, 2)
    stats["fillRatePct"] = round(stats["ordersFilled"] / stats["ordersPlaced"] * 100.0, 1) if stats["ordersPlaced"] else 100.0

    max_mdd_lim = float(trig.get("killIfIntradayMtmMddGtPct", 10.0))
    max_cl_lim = int(trig.get("killIfConsecLossesGte", 4))
    max_ms_lim = int(trig.get("killIfMonthlyHardStopsGte", 3))
    kill_reason = None
    if stats["intradayMtmMddPct"] > max_mdd_lim:
        kill_reason = f"Intraday MTM MDD {stats['intradayMtmMddPct']}% > {max_mdd_lim}%"
    elif consec >= max_cl_lim:
        kill_reason = f"連續虧損 {consec} 筆 (≥{max_cl_lim})"
    elif max_mo_stops >= max_ms_lim:
        kill_reason = f"單月硬停損 {max_mo_stops} 筆 (≥{max_ms_lim}，防 2022/01 轉折重演)"
    elif len(closed) >= 10 and (wr < 60.0 or pf < 1.25):
        kill_reason = f"滿10筆績效衰減 (WR {wr}% / PF {pf})"
    if kill_reason:
        stats["killSwitchTriggered"] = True
        stats["killSwitchReason"] = kill_reason
        strat["status"] = "KILLED_BY_DECAY_TRIGGER"

    prog["dailyCheckLog"].append({
        "barDate": last_date,
        "checkedAt": prog["lastCheckedAt"],
        "spxClose": round(spx_close, 2) if spx_close else None,
        "spxRsi2": round(spx_rsi2, 1) if spx_rsi2 is not None else None,
        "vixClose": round(vix_close, 2) if vix_close else None,
        "regimeActive": regime_active,
        "newOrdersCount": len(new_orders),
        "shadowLeanSignalsCount": len(shadow_syms),
        "openPositionsCount": len(remaining_open),
        "closedCount": len(closed),
    })
    prog["dailyCheckLog"] = prog["dailyCheckLog"][-90:]
    return prog


TW_TECH_SET = {
    "2330.TW", "2317.TW", "2454.TW", "2308.TW", "2382.TW", "3711.TW", "2303.TW",
    "2357.TW", "3034.TW", "3231.TW", "2345.TW", "2301.TW", "2379.TW", "3008.TW",
    "2395.TW", "2327.TW", "2408.TW", "3037.TW", "3017.TW", "6669.TW", "0050.TW",
}


def run_tw_g9_daily_check(strat: dict, universe: dict) -> dict:
    p = strat["parametersFrozen"]
    trig = strat.get("decayTriggersOverride", {})
    prog = strat["liveProgress"]
    now_twt = datetime.now(TWT)
    enrolled_dt = datetime.strptime(strat["enrolledAt"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=TWT)
    prog["calendarDaysElapsed"] = max(0, (now_twt - enrolled_dt).days)
    prog["lastCheckedAt"] = now_twt.strftime("%Y-%m-%d %H:%M:%S")

    anchor_sym = "2330.TW" if "2330.TW" in universe["data"] else next(iter(universe["data"]), None)
    if not anchor_sym or len(universe["data"][anchor_sym]["bars"]) < 210:
        return prog

    adata = universe["data"][anchor_sym]
    last_i = len(adata["bars"]) - 1
    last_date = adata["bars"][last_i].dt[:10]
    bi = adata["bench"][last_i]
    ai = adata["aux"][last_i]

    twii_close = bi.get("close")
    twii_s50 = bi.get("sma50")
    twii_s200 = bi.get("sma200")
    twii_z3 = adata["ind"]["bench_z3"][last_i]
    sox_close = ai.get("close")
    sox_s200 = ai.get("sma200")
    sox_z3 = adata["ind"]["aux_z3"][last_i]
    z_spread = round(sox_z3 - twii_z3, 3) if (sox_z3 is not None and twii_z3 is not None) else None

    tw_bull = bool(twii_close and twii_s50 and twii_s200 and twii_close > twii_s200 and twii_s50 > twii_s200)
    sox_bull = bool(sox_close and sox_s200 and sox_close > sox_s200)
    dip_ok = bool(twii_z3 is not None and twii_z3 <= p["bench_z3_max"])
    spread_ok = bool(z_spread is not None and z_spread >= p["zspread_min"])
    regime_active = bool(tw_bull and sox_bull and dip_ok and spread_ok)

    if regime_active:
        regime_note = "🟢 台股+費半雙多頭且觸發無因次跨市場背離(TWII≤-0.8σ & SOX-TWII≥+1.0σ)，允許產出次日開盤單"
    elif not (tw_bull and sox_bull):
        regime_note = "🛡️ 台股或美費半未站穩 200MA 多頭體制，空手保護（0 曝險）"
    else:
        regime_note = "⏳ 台股與費半雙多頭待命，等待 TWII 急跌(≤-0.8σ)且費半相對抗跌(背離≥+1.0σ)之低頻狙擊訊號"

    tw_dist_200 = ((twii_close / twii_s200) - 1.0) * 100.0 if (twii_close and twii_s200) else 0.0
    sox_dist_200 = ((sox_close / sox_s200) - 1.0) * 100.0 if (sox_close and sox_s200) else 0.0
    tw_gap_anomalies = _scan_equity_gap_anomalies(universe, last_date, threshold=0.12)
    tw_distance = [
        {
            "label": "台股大盤多頭 (TWII>200MA & 50>200)",
            "current": f"{twii_close:,.0f}" if twii_close else "—",
            "target": f"> {twii_s200:,.0f}" if twii_s200 else "—",
            "met": tw_bull,
            "gapText": f"已站上 {tw_dist_200:+.1f}%" if tw_bull else f"距年線 {tw_dist_200:+.1f}%",
            "progressPct": 100 if tw_bull else _clamp_pct(60.0 + tw_dist_200 * 3.0),
        },
        {
            "label": "美費半多頭 (SOX > 200MA)",
            "current": f"{sox_close:,.0f}" if sox_close else "—",
            "target": f"> {sox_s200:,.0f}" if sox_s200 else "—",
            "met": sox_bull,
            "gapText": f"已站上 {sox_dist_200:+.1f}%" if sox_bull else f"距年線 {sox_dist_200:+.1f}%",
            "progressPct": 100 if sox_bull else _clamp_pct(60.0 + sox_dist_200 * 3.0),
        },
        {
            "label": f"TWII 3日急跌 (z3 ≤ {p['bench_z3_max']}σ)",
            "current": f"{twii_z3:+.2f}σ" if twii_z3 is not None else "—",
            "target": f"≤ {p['bench_z3_max']}σ",
            "met": dip_ok,
            "gapText": "已觸發急跌！" if dip_ok else (f"尚須回落 {twii_z3 - p['bench_z3_max']:.2f}σ" if twii_z3 is not None else "—"),
            "progressPct": 100 if dip_ok else _clamp_pct((1.5 - (twii_z3 or 0.0)) / (1.5 - p["bench_z3_max"]) * 100.0),
        },
        {
            "label": f"費半背離抗跌 (SOX-TWII ≥ +{p['zspread_min']}σ)",
            "current": f"{z_spread:+.2f}σ" if z_spread is not None else "—",
            "target": f"≥ +{p['zspread_min']}σ",
            "met": spread_ok,
            "gapText": "已達標背離！" if spread_ok else (f"尚差 {p['zspread_min'] - z_spread:.2f}σ" if z_spread is not None else "—"),
            "progressPct": 100 if spread_ok else _clamp_pct(((z_spread or -1.0) + 1.0) / (p["zspread_min"] + 1.0) * 100.0),
        },
    ]

    prog["latestRegime"] = {
        "asOfClosedBar": last_date,
        "twiiClose": round(twii_close, 2) if twii_close else None,
        "twiiZ3": round(twii_z3, 3) if twii_z3 is not None else None,
        "soxClose": round(sox_close, 2) if sox_close else None,
        "soxZ3": round(sox_z3, 3) if sox_z3 is not None else None,
        "zSpread": z_spread,
        "twBull50Gt200": tw_bull,
        "soxBullGt200": sox_bull,
        "regimeActiveForEntries": regime_active,
        "regimeNote": regime_note,
        "distanceToTrigger": tw_distance,
        "topCandidates": _build_tw_1d_radar(universe, last_date, p),
        "gapAnomalies": tw_gap_anomalies,
    }

    already_logged = any(row.get("barDate") == last_date for row in prog.get("dailyCheckLog", []))
    if already_logged:
        sync_paper_account_mtm(strat, universe, last_date)
        return prog

    stats = prog["stats"]
    open_pos = prog.get("openPositions", [])
    still_pending = []
    # 1. Resolve yesterday's Next-Bar Open orders (blocking +10% limit-up lockup AND >12% ex-div/corporate-action gap anomaly)
    for ord_item in prog.get("pendingOrders", []):
        if last_date <= ord_item["signalDate"]:
            still_pending.append(ord_item)
            continue
        sym = ord_item["symbol"]
        sdata = universe["data"].get(sym)
        if not sdata or last_date not in sdata["date_to_idx"]:
            continue
        idx = sdata["date_to_idx"][last_date]
        gap_anom = _detect_gap_anomaly(sdata["bars"], idx, threshold=0.12)
        if gap_anom is not None:
            prog.setdefault("gapAnomalyWarnings", []).append({
                "barDate": last_date,
                "symbol": sym,
                "gapPct": gap_anom,
                "action": "SKIPPED_FILL_EXDIV_OR_SPLIT_GUARD",
            })
            continue
        b = sdata["bars"][idx]
        prev_c = sdata["bars"][idx - 1].close if idx >= 1 else 0.0
        if prev_c > 0 and b.open >= prev_c * 1.095 and b.low >= prev_c * 1.090:
            # Locked +10% limit-up all day: cannot buy at open
            continue
        fill_px = b.open
        qty, entry_notional = paper_open_position(strat, fill_px)
        stats["ordersFilled"] += 1
        open_pos.append({
            "symbol": sym,
            "isTech": sym in TW_TECH_SET,
            "entryDate": last_date,
            "entryPrice": round(fill_px, 4),
            "qty": qty,
            "entryNotional": entry_notional,
            "stopPrice": round(fill_px * (1.0 - p["stop_loss_pct"] / 100.0), 4),
            "barsHeld": 1,
            "pendingExitNextOpen": False,
            "deferredLimitDownExit": False,
        })
    prog["pendingOrders"] = still_pending

    # 2. Check open positions for exits (strictly causal + TW -10% limit-down lockup deferral)
    remaining_open = []
    closed = prog.get("closedTrades", [])
    for pos in open_pos:
        sym = pos["symbol"]
        sdata = universe["data"].get(sym)
        if not sdata or last_date not in sdata["date_to_idx"]:
            remaining_open.append(pos)
            continue
        idx = sdata["date_to_idx"][last_date]
        b = sdata["bars"][idx]
        prev_c = sdata["bars"][idx - 1].close if idx >= 1 else 0.0
        locked_open = bool(prev_c > 0 and b.open <= prev_c * 0.905 and b.high <= prev_c * 0.910)
        locked_close = bool(prev_c > 0 and b.close <= prev_c * 0.905 and b.close <= b.low * 1.005)

        exit_px = exit_reason = None
        if pos.get("deferredLimitDownExit"):
            if not locked_open:
                exit_px, exit_reason = b.open, "STOP_LIMIT_LOCKED"
        elif pos.get("pendingExitNextOpen") and last_date > pos["entryDate"]:
            if not locked_open:
                exit_px, exit_reason = b.open, "SIGNAL_EXIT"
            else:
                pos["deferredLimitDownExit"] = True
        elif last_date > pos["entryDate"] and b.open <= pos["stopPrice"]:
            if locked_open:
                pos["deferredLimitDownExit"] = True
            else:
                exit_px, exit_reason = b.open, "STOP_GAP"
        elif b.low <= pos["stopPrice"]:
            if locked_close:
                pos["deferredLimitDownExit"] = True
            else:
                exit_px, exit_reason = pos["stopPrice"], "STOP_LOSS"
        elif pos["barsHeld"] >= p["max_hold"]:
            if locked_open:
                pos["deferredLimitDownExit"] = True
            else:
                exit_px, exit_reason = b.open, "TIME_STOP"
        elif rl.exit_high10(idx, sdata["bars"], sdata["ind"], p):
            pos["pendingExitNextOpen"] = True

        if exit_px is not None:
            norm_cost, _ = rl.round_trip_costs_pct("TW_50_1D", sym)
            gross_ret = (exit_px - pos["entryPrice"]) / pos["entryPrice"] * 100.0
            net_ret = round(gross_ret - norm_cost, 3)
            qty, entry_notional, exit_notional, pnl_amt = paper_close_position(strat, pos, exit_px, norm_cost)
            closed.append({
                "symbol": sym,
                "isTech": pos.get("isTech", sym in TW_TECH_SET),
                "entryDate": pos["entryDate"],
                "exitDate": last_date,
                "entryPrice": pos["entryPrice"],
                "exitPrice": round(exit_px, 4),
                "qty": qty,
                "entryNotional": entry_notional,
                "exitNotional": exit_notional,
                "pnlAmt": pnl_amt,
                "barsHeld": pos["barsHeld"],
                "netRetPct": net_ret,
                "exitReason": exit_reason,
            })
        else:
            pos["barsHeld"] = pos.get("barsHeld", 1) + (1 if last_date > pos["entryDate"] else 0)
            remaining_open.append(pos)

    prog["openPositions"] = remaining_open
    prog["closedTrades"] = closed
    sync_paper_account_mtm(strat, universe, last_date)

    # 3. Generate tomorrow's Next-Bar Open orders (oversold causal ranking, Native-z3)
    new_orders = []
    if regime_active and not stats.get("killSwitchTriggered"):
        free_slots = p["max_slots"] - len(remaining_open)
        order_cap = min(free_slots, p["max_entries_per_day"])
        if order_cap > 0:
            active_syms = {x["symbol"] for x in remaining_open}
            cands = []
            for sym, sdata in universe["data"].items():
                if sym in active_syms or last_date not in sdata["date_to_idx"]:
                    continue
                i = sdata["date_to_idx"][last_date]
                if i < 205:
                    continue
                if rl.entry_g9_volnorm_sox_lag(i, sdata["bars"], sdata["ind"], sdata["bench"], sdata["aux"], p):
                    rank = rl.compute_causal_rank_score(i, sdata["bars"], sdata["ind"], p)
                    cands.append((round(rank, 4), sym, round(sdata["bars"][i].close, 4)))
            cands.sort(key=lambda x: (x[0], x[1]))
            for rank, sym, close_px in cands[:order_cap]:
                stats["ordersPlaced"] += 1
                new_orders.append({
                    "signalDate": last_date,
                    "symbol": sym,
                    "isTech": sym in TW_TECH_SET,
                    "rankScore": rank,
                    "signalClose": close_px,
                    "orderType": "NEXT_BAR_OPEN",
                })
    prog["pendingOrders"].extend(new_orders)

    # 4. Recompute live stats & enforce PRO Audit #5 TW Kill-Switches
    rets = [t["netRetPct"] for t in closed]
    wins = [r for r in rets if r > 0]
    losses = [r for r in rets if r <= 0]
    gw, gl = sum(wins), abs(sum(losses))
    pf = round(gw / gl, 2) if gl > 0 else (99.0 if gw > 0 else 0.0)
    wr = round(len(wins) / len(rets) * 100.0, 2) if rets else 0.0
    worst_tr = round(min(rets), 2) if rets else 0.0
    consec = 0
    for r in reversed(rets):
        if r <= 0:
            consec += 1
        else:
            break

    eq = peak = 1.0
    mdd = 0.0
    for r in rets:
        eq *= (1.0 + 0.20 * (r / 100.0))
        peak = max(peak, eq)
        mdd = max(mdd, (peak - eq) / peak * 100.0)
    unr_low = 0.0
    for pos in remaining_open:
        sdata = universe["data"].get(pos["symbol"])
        if sdata and last_date in sdata["date_to_idx"]:
            low_px = sdata["bars"][sdata["date_to_idx"][last_date]].low
            unr_low += 0.20 * ((low_px - pos["entryPrice"]) / pos["entryPrice"])
    intra_eq = eq * max(0.05, 1.0 + unr_low)
    mdd = max(mdd, (peak - intra_eq) / peak * 100.0)

    stats["closedCount"] = len(closed)
    stats["uniqueEntryDays"] = len({t["entryDate"] for t in closed})
    stats["uniqueEntryMonths"] = len({t["entryDate"][:7] for t in closed})
    stats["winRatePct"] = wr
    stats["profitFactor"] = pf
    stats["consecLosses"] = consec
    stats["worstSingleTradePct"] = worst_tr
    stats["intradayMtmMddPct"] = round(mdd, 2)
    stats["fillRatePct"] = round(stats["ordersFilled"] / stats["ordersPlaced"] * 100.0, 1) if stats["ordersPlaced"] else 100.0

    max_mdd_lim = float(trig.get("killIfIntradayMtmMddGtPct", 15.0))
    min_single_lim = float(trig.get("killIfSingleTradeLossLtPct", -20.0))
    min_wr_10 = float(trig.get("killAfter10TradesIfWrLtPct", 60.0))
    min_pf_10 = float(trig.get("killAfter10TradesIfPfLt", 1.15))
    kill_reason = None
    if stats["intradayMtmMddPct"] > max_mdd_lim:
        kill_reason = f"Intraday MTM MDD {stats['intradayMtmMddPct']}% > {max_mdd_lim}%"
    elif rets and worst_tr < min_single_lim:
        kill_reason = f"單筆跌停鎖死黑天鵝虧損 {worst_tr}% < {min_single_lim}%"
    elif len(closed) >= 10 and (wr < min_wr_10 or pf < min_pf_10):
        kill_reason = f"滿10筆績效衰減 (WR {wr}% / PF {pf})"
    if kill_reason:
        stats["killSwitchTriggered"] = True
        stats["killSwitchReason"] = kill_reason
        strat["status"] = "KILLED_BY_DECAY_TRIGGER"

    tech_open_cnt = sum(1 for pos in remaining_open if pos.get("isTech"))
    prog["dailyCheckLog"].append({
        "barDate": last_date,
        "checkedAt": prog["lastCheckedAt"],
        "twiiClose": round(twii_close, 2) if twii_close else None,
        "twiiZ3": round(twii_z3, 3) if twii_z3 is not None else None,
        "soxZ3": round(sox_z3, 3) if sox_z3 is not None else None,
        "zSpread": z_spread,
        "regimeActive": regime_active,
        "newOrdersCount": len(new_orders),
        "openPositionsCount": len(remaining_open),
        "openTechCount": tech_open_cnt,
        "closedCount": len(closed),
    })
    prog["dailyCheckLog"] = prog["dailyCheckLog"][-90:]
    return prog


def load_crypto_4h_probation_universe(limit_bars: int = 1450) -> dict:
    """
    Lightweight native 4H live universe loader for $0 Forward Probation (~241 days > 1,205 warmup).
    Fetches only the trailing `limit_bars` 4H klines per symbol (~10-15s on CI) and computes the
    exact same strictly causal indicators as `research_loop.load_market_universe('CRYPTO_50_4H')`.
    """
    import concurrent.futures

    symbols = rl.CRYPTO_50_SYMBOLS
    bench_bars = rl.fetch_binance_klines("BTCUSDT", "4h", limit_bars)
    aux_bars = rl.fetch_binance_klines("ETHUSDT", "4h", limit_bars)

    def _fetch_one(sym: str):
        try:
            return sym, rl.fetch_binance_klines(sym, "4h", limit_bars)
        except Exception:
            return sym, []

    sym_data = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for sym, bars in ex.map(_fetch_one, symbols):
            if len(bars) >= 1250:
                d2i = {b.dt: idx for idx, b in enumerate(bars)}
                sym_data[sym] = {
                    "bars": bars,
                    "date_to_idx": d2i,
                    "ind": rl.precompute_indicators(bars),
                    "bench": rl.align_series(bars, bench_bars, vol_floor=0.3),
                    "aux": rl.align_series(bars, aux_bars, vol_floor=0.5),
                }

    # Strictly causal 4H 50-coin breadth50 (close > sma300)
    date_breadth = {}
    for sym, sdata in sym_data.items():
        bars, ind = sdata["bars"], sdata["ind"]
        s300_arr = ind["sma300"]
        for idx, b in enumerate(bars):
            st = date_breadth.setdefault(b.dt, [0, 0])
            if s300_arr[idx] is not None:
                st[1] += 1
                if b.close > s300_arr[idx]:
                    st[0] += 1
    b50_map = {d: (v[0] / v[1] if v[1] >= 10 else 0.5) for d, v in date_breadth.items()}

    for sym, sdata in sym_data.items():
        bars, ind, bench = sdata["bars"], sdata["ind"], sdata["bench"]
        n = len(bars)
        closes = [b.close for b in bars]
        highs = [b.high for b in bars]
        lows = [b.low for b in bars]
        ind["breadth50"] = [b50_map.get(b.dt, 0.5) for b in bars]
        ind["sma36"] = rl.calc_sma(closes, 36)
        ind["sma42"] = rl.calc_sma(closes, 42)
        ind["bench_z6"] = [x["z6"] for x in bench]
        tr6 = [None] * n
        datr14 = [None] * n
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

    return {"market": "CRYPTO_50_4H", "data": sym_data}


def run_crypto_4h_g11_check(strat: dict, universe: dict) -> dict:
    """
    Native 4H closed-bar probation processor for CRYPTO4H_G11_B40_K125_Z12_V20_RS_S36.
    Processes every newly closed 4H bar sequentially (zero missed 4H stop-losses or entries),
    tracks Shadow A (min_datr_pct=0.025) & Shadow B (Core-14), and enforces all PRO Audit #7 Kill-Switches.
    """
    p = strat["parametersFrozen"]
    p_shadow = strat.get("shadowCleanVolParameters")
    trig = strat.get("decayTriggersOverride", {})
    prog = strat["liveProgress"]
    now_twt = datetime.now(TWT)
    enrolled_dt = datetime.strptime(strat["enrolledAt"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=TWT)
    prog["calendarDaysElapsed"] = max(0, (now_twt - enrolled_dt).days)
    prog["lastCheckedAt"] = now_twt.strftime("%Y-%m-%d %H:%M:%S")

    btc_data = universe["data"].get("BTCUSDT")
    if not btc_data or len(btc_data["bars"]) < 1210:
        return prog

    btc_bars = btc_data["bars"]
    btc_ind = btc_data["ind"]
    btc_bench = btc_data["bench"]

    existing_logs = prog.get("dailyCheckLog", [])
    logged_dts = {row.get("barDate") for row in existing_logs}
    if existing_logs:
        last_logged_dt = max(row["barDate"] for row in existing_logs if row.get("barDate"))
        bars_to_process = [idx for idx, b in enumerate(btc_bars) if b.dt > last_logged_dt and idx >= 1205]
    else:
        bars_to_process = [len(btc_bars) - 1]

    # Always refresh latestRegime snapshot from the latest closed 4H bar
    last_i = len(btc_bars) - 1
    lb = btc_bars[last_i]
    btc_close = lb.close
    btc_s1200 = btc_ind["sma1200"][last_i]
    btc_s300 = btc_ind["sma300"][last_i]
    btc_z6 = btc_bench[last_i].get("z6")
    b50_val = btc_ind["breadth50"][last_i]
    btc_bull = bool(btc_s1200 and btc_s300 and btc_close > btc_s1200 and btc_close > btc_s300)
    z6_ok = bool(btc_z6 is not None and btc_z6 >= p["min_bench_z6"])
    regime_active_now = bool(btc_bull and z6_ok and b50_val >= p["min_breadth50"])

    c4_dist_200 = ((btc_close / btc_s1200) - 1.0) * 100.0 if btc_s1200 else 0.0
    c4_b50_pct = round(b50_val * 100.0, 1)
    c4_min_b50 = round(p["min_breadth50"] * 100.0, 1)
    c4_distance = [
        {
            "label": "BTC 4H 站穩 50/200日均線",
            "current": f"${btc_close:,.0f}",
            "target": f"> ${max(btc_s1200 or 0, btc_s300 or 0):,.0f}",
            "met": btc_bull,
            "gapText": f"已站上 ({c4_dist_200:+.1f}%)" if btc_bull else f"距200日線 {c4_dist_200:+.1f}%",
            "progressPct": 100 if btc_bull else _clamp_pct(100.0 + c4_dist_200 * 2.0),
        },
        {
            "label": f"BTC 24h 穩盤防崩 (z6 ≥ {p['min_bench_z6']}σ)",
            "current": f"{btc_z6:+.2f}σ" if btc_z6 is not None else "—",
            "target": f"≥ {p['min_bench_z6']}σ",
            "met": z6_ok,
            "gapText": "短線穩盤" if z6_ok else "BTC 24h 急殺保護中",
            "progressPct": 100 if z6_ok else _clamp_pct(100.0 + ((btc_z6 or -2.5) - p["min_bench_z6"]) * 40.0),
        },
        {
            "label": f"50幣 4H 廣度 (≥{c4_min_b50:.0f}%)",
            "current": f"{c4_b50_pct:.1f}%",
            "target": f"≥ {c4_min_b50:.0f}%",
            "met": b50_val >= p["min_breadth50"],
            "gapText": "已達標" if b50_val >= p["min_breadth50"] else f"尚差 {c4_min_b50 - c4_b50_pct:.1f}%",
            "progressPct": _clamp_pct(c4_b50_pct / max(1.0, c4_min_b50) * 100.0),
        },
    ]

    prog["latestRegime"] = {
        "asOfClosedBar": lb.dt,
        "btcClose": round(btc_close, 2),
        "btcSma1200": round(btc_s1200, 2) if btc_s1200 else None,
        "btcSma300": round(btc_s300, 2) if btc_s300 else None,
        "btcZ6": round(btc_z6, 3) if btc_z6 is not None else None,
        "breadth50Pct": c4_b50_pct,
        "btcBull": btc_bull,
        "regimeActiveForEntries": regime_active_now,
        "regimeNote": (
            "🟢 BTC 4H站穩50/200日均線、原生z6穩盤且廣度≥40%，允許產出下根4H開盤單"
            if regime_active_now
            else "🛡️ 體制保護空手待命（BTC 4H未站穩50/200日線、z6<-1.2σ或廣度<40%，0 曝險）"
        ),
        "distanceToTrigger": c4_distance,
        "topCandidates": _build_crypto_4h_radar(universe, lb.dt, p),
    }

    if not bars_to_process:
        sync_paper_account_mtm(strat, universe, lb.dt)
        return prog

    stats = prog["stats"]
    open_pos = prog.get("openPositions", [])
    closed = prog.get("closedTrades", [])
    core14_closed = prog.get("core14ClosedTrades", [])
    shadow_sigs = prog.get("shadowMinVol025Signals", [])

    for b_idx in bars_to_process:
        bar_dt = btc_bars[b_idx].dt
        if bar_dt in logged_dts:
            continue
        day_key = bar_dt[:10]
        b_close = btc_bars[b_idx].close
        b_s1200 = btc_ind["sma1200"][b_idx]
        b_s300 = btc_ind["sma300"][b_idx]
        b_z6 = btc_bench[b_idx].get("z6")
        b_b50 = btc_ind["breadth50"][b_idx]
        bar_regime_active = bool(
            b_s1200 and b_s300 and b_close > b_s1200 and b_close > b_s300
            and b_z6 is not None and b_z6 >= p["min_bench_z6"]
            and b_b50 >= p["min_breadth50"]
        )

        # 1. Fill pending Pure Next-4H-Bar Open orders at bar[i+1].open (100% fill)
        still_pending = []
        for ord_item in prog.get("pendingOrders", []):
            if bar_dt <= ord_item["signalBar"]:
                still_pending.append(ord_item)
                continue
            sym = ord_item["symbol"]
            sdata = universe["data"].get(sym)
            if not sdata or bar_dt not in sdata["date_to_idx"]:
                continue
            b = sdata["bars"][sdata["date_to_idx"][bar_dt]]
            fill_px = b.open
            qty, entry_notional = paper_open_position(strat, fill_px)
            stats["ordersFilled"] += 1
            open_pos.append({
                "symbol": sym,
                "isCore14": sym in rl.CRYPTO_CORE_14,
                "entryDate": bar_dt,
                "entryPrice": round(fill_px, 6),
                "qty": qty,
                "entryNotional": entry_notional,
                "stopPrice": round(fill_px * (1.0 - p["stop_loss_pct"] / 100.0), 6),
                "barsHeld": 1,
                "pendingExitNextOpen": False,
            })
        prog["pendingOrders"] = still_pending

        # 2. Check open positions on this closed 4H bar (stop -> time -> signal exit)
        remaining_open = []
        for pos in open_pos:
            sym = pos["symbol"]
            sdata = universe["data"].get(sym)
            if not sdata or bar_dt not in sdata["date_to_idx"]:
                remaining_open.append(pos)
                continue
            idx = sdata["date_to_idx"][bar_dt]
            b = sdata["bars"][idx]
            s36 = sdata["ind"]["sma36"][idx]
            exit_px = exit_reason = None
            if pos.get("pendingExitNextOpen") and bar_dt > pos["entryDate"]:
                exit_px, exit_reason = b.open, "SIGNAL_EXIT"
            elif bar_dt > pos["entryDate"] and b.open <= pos["stopPrice"]:
                exit_px, exit_reason = b.open, "STOP_GAP"
            elif b.low <= pos["stopPrice"]:
                exit_px, exit_reason = pos["stopPrice"], "STOP_LOSS"
            elif pos["barsHeld"] >= p["max_hold"]:
                exit_px, exit_reason = b.open, "TIME_STOP"
            elif s36 is not None and b.close > s36:
                pos["pendingExitNextOpen"] = True

            if exit_px is not None:
                norm_cost, _ = rl.round_trip_costs_pct("CRYPTO_50_4H", sym)
                gross_ret = (exit_px - pos["entryPrice"]) / pos["entryPrice"] * 100.0
                net_ret = round(gross_ret - norm_cost, 3)
                qty, entry_notional, exit_notional, pnl_amt = paper_close_position(strat, pos, exit_px, norm_cost)
                rec = {
                    "symbol": sym,
                    "isCore14": pos["isCore14"],
                    "entryDate": pos["entryDate"],
                    "exitDate": bar_dt,
                    "entryPrice": pos["entryPrice"],
                    "exitPrice": round(exit_px, 6),
                    "qty": qty,
                    "entryNotional": entry_notional,
                    "exitNotional": exit_notional,
                    "pnlAmt": pnl_amt,
                    "barsHeld": pos["barsHeld"],
                    "netRetPct": net_ret,
                    "exitReason": exit_reason,
                }
                closed.append(rec)
                if pos["isCore14"]:
                    core14_closed.append(rec)
            else:
                pos["barsHeld"] = pos.get("barsHeld", 1) + (1 if bar_dt > pos["entryDate"] else 0)
                remaining_open.append(pos)
        open_pos = remaining_open

        # 3. Generate Pure Next-4H-Bar Open orders (strictly Ex-Ante, daily cap=2, max_slots=5)
        new_orders = []
        if bar_regime_active and not stats.get("killSwitchTriggered"):
            entries_today = sum(1 for x in open_pos if x["entryDate"][:10] == day_key) + sum(
                1 for x in closed if x["entryDate"][:10] == day_key
            ) + sum(1 for x in prog["pendingOrders"] if x["signalBar"][:10] == day_key)
            free_slots = p["max_slots"] - len(open_pos) - len(prog["pendingOrders"])
            day_rem = max(0, p["max_entries_per_day"] - entries_today)
            order_cap = min(free_slots, day_rem)
            if order_cap > 0:
                active_syms = {x["symbol"] for x in open_pos} | {x["symbol"] for x in prog["pendingOrders"]}
                cands = []
                for sym, sdata in universe["data"].items():
                    if sym in active_syms or bar_dt not in sdata["date_to_idx"]:
                        continue
                    i = sdata["date_to_idx"][bar_dt]
                    if i < 1205:
                        continue
                    if rl.entry_g11_4h_lean_flush(i, sdata["bars"], sdata["ind"], sdata["bench"], sdata["aux"], p):
                        rank = rl.compute_causal_rank_score(i, sdata["bars"], sdata["ind"], p)
                        datr_pct = round(sdata["ind"]["datr14"][i] / sdata["bars"][i].close * 100.0, 2)
                        cands.append((round(rank, 4), sym, round(sdata["bars"][i].close, 6), datr_pct))
                cands.sort(key=lambda x: (x[0], x[1]))
                for rank, sym, close_px, datr_pct in cands[:order_cap]:
                    stats["ordersPlaced"] += 1
                    new_orders.append({
                        "signalBar": bar_dt,
                        "symbol": sym,
                        "isCore14": sym in rl.CRYPTO_CORE_14,
                        "rankScore": rank,
                        "signalClose": close_px,
                        "datrPct": datr_pct,
                        "passesShadowMinVol025": datr_pct >= 2.5,
                        "orderType": "PURE_NEXT_4H_BAR_OPEN",
                    })
                    if p_shadow and datr_pct >= 2.5:
                        shadow_sigs.append({"signalBar": bar_dt, "symbol": sym, "datrPct": datr_pct})
        prog["pendingOrders"].extend(new_orders)

        # 4. Recompute Close & Intraday-Low MTM MDD + PRO Audit #7 Kill-Switches
        rets = [t["netRetPct"] for t in closed]
        wins = [r for r in rets if r > 0]
        losses = [r for r in rets if r <= 0]
        gw, gl = sum(wins), abs(sum(losses))
        pf = round(gw / gl, 2) if gl > 0 else (99.0 if gw > 0 else 0.0)
        wr = round(len(wins) / len(rets) * 100.0, 2) if rets else 0.0
        consec = 0
        for r in reversed(rets):
            if r <= 0:
                consec += 1
            else:
                break
        eq = peak = 1.0
        close_mdd = 0.0
        intra_mdd = 0.0
        for r in rets:
            eq *= (1.0 + 0.20 * (r / 100.0))
            peak = max(peak, eq)
            dd = (peak - eq) / peak * 100.0
            close_mdd = max(close_mdd, dd)
            intra_mdd = max(intra_mdd, dd)

        unr_close = 0.0
        unr_low = 0.0
        for pos in open_pos:
            sdata = universe["data"].get(pos["symbol"])
            if sdata and bar_dt in sdata["date_to_idx"]:
                cb = sdata["bars"][sdata["date_to_idx"][bar_dt]]
                unr_close += 0.20 * ((cb.close - pos["entryPrice"]) / pos["entryPrice"])
                unr_low += 0.20 * ((cb.low - pos["entryPrice"]) / pos["entryPrice"])
        close_eq = eq * max(0.05, 1.0 + unr_close)
        intra_eq = eq * max(0.05, 1.0 + unr_low)
        close_mdd = max(close_mdd, stats.get("closeMtmMddPct", 0.0), (peak - close_eq) / peak * 100.0)
        intra_mdd = max(intra_mdd, stats.get("intradayMtmMddPct", 0.0), (peak - intra_eq) / peak * 100.0)

        # Rolling 14-day hard stops count
        bar_dt_obj = datetime.strptime(bar_dt[:10], "%Y-%m-%d")
        rolling_14d_stops = sum(
            1 for t in closed
            if t.get("exitReason") in ("STOP_LOSS", "STOP_GAP")
            and 0 <= (bar_dt_obj - datetime.strptime(t["exitDate"][:10], "%Y-%m-%d")).days <= 14
        )

        stats["closedCount"] = len(closed)
        stats["uniqueEntryDays"] = len({t["entryDate"][:10] for t in closed})
        stats["uniqueEntryMonths"] = len({t["entryDate"][:7] for t in closed})
        stats["winRatePct"] = wr
        stats["profitFactor"] = pf
        stats["consecLosses"] = consec
        stats["rolling14dHardStops"] = rolling_14d_stops
        stats["closeMtmMddPct"] = round(close_mdd, 2)
        stats["intradayMtmMddPct"] = round(intra_mdd, 2)
        stats["fillRatePct"] = round(stats["ordersFilled"] / stats["ordersPlaced"] * 100.0, 1) if stats["ordersPlaced"] else 100.0

        max_intra_lim = float(trig.get("killIfIntradayMtmMddGtPct", 15.0))
        max_close_lim = float(trig.get("killIfCloseMtmMddGtPct", 12.5))
        max_consec_lim = int(trig.get("killIfConsecLossesGte", 4))
        max_14d_stops = int(trig.get("killIfRolling14dHardStopsGte", 3))
        min_wr_10 = float(trig.get("killAfter10TradesIfWrLtPct", 65.0))
        min_pf_10 = float(trig.get("killAfter10TradesIfPfLt", 1.30))
        kill_reason = None
        if stats["intradayMtmMddPct"] > max_intra_lim:
            kill_reason = f"Intraday MTM MDD {stats['intradayMtmMddPct']}% > {max_intra_lim}%"
        elif stats["closeMtmMddPct"] > max_close_lim:
            kill_reason = f"Close MTM MDD {stats['closeMtmMddPct']}% > {max_close_lim}%"
        elif consec >= max_consec_lim:
            kill_reason = f"連續虧損 {consec} 筆 (≥{max_consec_lim})"
        elif rolling_14d_stops >= max_14d_stops:
            kill_reason = f"14日滾動硬停損叢集 {rolling_14d_stops} 筆 (≥{max_14d_stops})"
        elif len(closed) >= 10 and (wr < min_wr_10 or pf < min_pf_10):
            kill_reason = f"滿10筆績效衰減 (WR {wr}% / PF {pf})"
        if kill_reason:
            stats["killSwitchTriggered"] = True
            stats["killSwitchReason"] = kill_reason
            strat["status"] = "KILLED_BY_DECAY_TRIGGER"

        existing_logs.append({
            "barDate": bar_dt,
            "checkedAt": prog["lastCheckedAt"],
            "btcClose": round(b_close, 2),
            "btcZ6": round(b_z6, 3) if b_z6 is not None else None,
            "breadth50Pct": round(b_b50 * 100.0, 1),
            "regimeActive": bar_regime_active,
            "newOrdersCount": len(new_orders),
            "openPositionsCount": len(open_pos),
            "closedCount": len(closed),
        })
        logged_dts.add(bar_dt)

    prog["openPositions"] = open_pos
    prog["closedTrades"] = closed
    prog["core14ClosedTrades"] = core14_closed
    prog["shadowMinVol025Signals"] = shadow_sigs[-120:]
    prog["dailyCheckLog"] = existing_logs[-180:]
    sync_paper_account_mtm(strat, universe, lb.dt)
    return prog


def main() -> None:
    only_4h = "--only-4h" in sys.argv
    only_crypto = "--only-crypto" in sys.argv
    no_discord = "--no-discord" in sys.argv
    if not LEDGER_PATH.exists():
        print("[PROBATION] No ledger.json found; skipping.")
        return
    ledger = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
    active = ledger.get("activeProbationStrategies", [])
    if not active:
        print("[PROBATION] No active probation strategies; skipping.")
        return

    default_grad = ledger.get("graduationCriteria", {})
    universes = {}
    run_events = []
    for strat in active:
        ensure_paper_account(strat)
        if strat.get("status") != "ACTIVE_PROBATION_ZERO_CAPITAL":
            compute_graduation_progress(strat, default_grad)
            continue
        mkey = strat["market"]
        if only_4h and mkey != "CRYPTO_50_4H":
            compute_graduation_progress(strat, default_grad)
            continue
        if only_crypto and not mkey.startswith("CRYPTO_"):
            compute_graduation_progress(strat, default_grad)
            continue
        if mkey not in universes:
            if mkey == "CRYPTO_50_4H":
                universes[mkey] = load_crypto_4h_probation_universe(1450)
            else:
                universes[mkey] = rl.load_market_universe(mkey)

        prog = strat["liveProgress"]
        pre_pending = {(x.get("symbol"), x.get("signalDate") or x.get("signalBar")) for x in prog.get("pendingOrders", [])}
        pre_open = {(x.get("symbol"), x.get("entryDate")) for x in prog.get("openPositions", [])}
        pre_closed_n = len(prog.get("closedTrades", []))
        pre_killed = bool(prog.get("stats", {}).get("killSwitchTriggered"))

        if mkey == "CRYPTO_50_1D":
            run_crypto_g6_daily_check(strat, universes[mkey])
            reg = strat["liveProgress"]["latestRegime"]
            st = strat["liveProgress"]["stats"]
            acct = strat["paperAccount"]
            print(
                f"[PROBATION] {strat['id']} | Bar={reg['asOfClosedBar']} BTC={reg['btcClose']} "
                f"Breadth50={reg['breadth50Pct']}% Active={reg['regimeActiveForEntries']} | "
                f"Eq={acct['currency']} {acct['totalEquity']:,.2f} ({acct['totalReturnPct']:+.2f}%) | "
                f"Pending={len(prog['pendingOrders'])} Open={len(prog['openPositions'])} Closed={st['closedCount']} Kill={st['killSwitchTriggered']}"
            )
        elif mkey == "US_50_1D":
            run_us_g7r_daily_check(strat, universes[mkey])
            reg = strat["liveProgress"]["latestRegime"]
            st = strat["liveProgress"]["stats"]
            acct = strat["paperAccount"]
            print(
                f"[PROBATION] {strat['id']} | Bar={reg['asOfClosedBar']} SPX={reg['spxClose']} "
                f"SPX_RSI2={reg['spxRsi2']} VIX={reg['vixClose']} Active={reg['regimeActiveForEntries']} | "
                f"Eq={acct['currency']} {acct['totalEquity']:,.2f} ({acct['totalReturnPct']:+.2f}%) | "
                f"Pending={len(prog['pendingOrders'])} Open={len(prog['openPositions'])} Closed={st['closedCount']} Kill={st['killSwitchTriggered']}"
            )
        elif mkey == "TW_50_1D":
            run_tw_g9_daily_check(strat, universes[mkey])
            reg = strat["liveProgress"]["latestRegime"]
            st = strat["liveProgress"]["stats"]
            acct = strat["paperAccount"]
            print(
                f"[PROBATION] {strat['id']} | Bar={reg['asOfClosedBar']} TWII={reg['twiiClose']} "
                f"TW_z3={reg['twiiZ3']} SOX_z3={reg['soxZ3']} Spread={reg['zSpread']} Active={reg['regimeActiveForEntries']} | "
                f"Eq={acct['currency']} {acct['totalEquity']:,.2f} ({acct['totalReturnPct']:+.2f}%) | "
                f"Pending={len(prog['pendingOrders'])} Open={len(prog['openPositions'])} Closed={st['closedCount']} Kill={st['killSwitchTriggered']}"
            )
        elif mkey == "CRYPTO_50_4H":
            run_crypto_4h_g11_check(strat, universes[mkey])
            reg = strat["liveProgress"]["latestRegime"]
            st = strat["liveProgress"]["stats"]
            acct = strat["paperAccount"]
            print(
                f"[PROBATION] {strat['id']} | Bar4H={reg['asOfClosedBar']} BTC={reg['btcClose']} "
                f"BTC_z6={reg['btcZ6']} Breadth50={reg['breadth50Pct']}% Active={reg['regimeActiveForEntries']} | "
                f"Eq={acct['currency']} {acct['totalEquity']:,.2f} ({acct['totalReturnPct']:+.2f}%) | "
                f"Pending={len(prog['pendingOrders'])} Open={len(prog['openPositions'])} Closed={st['closedCount']} Kill={st['killSwitchTriggered']}"
            )

        compute_graduation_progress(strat, default_grad)

        # Diff events for instant Discord push
        channel = "crypto" if mkey.startswith("CRYPTO_") else "stock"
        for ord_item in prog.get("pendingOrders", []):
            key = (ord_item.get("symbol"), ord_item.get("signalDate") or ord_item.get("signalBar"))
            if key not in pre_pending:
                run_events.append({"channel": channel, "market": mkey, "strategyId": strat["id"], "type": "ORDER_PLACED", "data": ord_item, "account": strat["paperAccount"]})
        for pos in prog.get("openPositions", []):
            key = (pos.get("symbol"), pos.get("entryDate"))
            if key not in pre_open:
                run_events.append({"channel": channel, "market": mkey, "strategyId": strat["id"], "type": "FILL", "data": pos, "account": strat["paperAccount"]})
        for rec in prog.get("closedTrades", [])[pre_closed_n:]:
            run_events.append({"channel": channel, "market": mkey, "strategyId": strat["id"], "type": "EXIT", "data": rec, "account": strat["paperAccount"]})
        if (not pre_killed) and prog.get("stats", {}).get("killSwitchTriggered"):
            run_events.append({"channel": channel, "market": mkey, "strategyId": strat["id"], "type": "KILL_SWITCH", "data": {"reason": prog["stats"].get("killSwitchReason")}, "account": strat["paperAccount"]})

    # Dispatch isolated Division 4 Discord notifications (instant trade events + 1x daily morning digest + Sunday weekly digest)
    if not no_discord:
        try:
            import notify_div4_discord as n4
            n4.dispatch_after_probation_run(ledger, run_events, only_4h=(only_4h or only_crypto))
        except Exception as exc:
            print(f"[DISCORD-DIV4] Non-fatal notification error: {exc}")

    LEDGER_PATH.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("[PROBATION] Updated forward_sandbox/ledger.json ($0 real capital, 0% AI quota).")
    export_tracked_watchlist_snapshot(ledger, universes)

    if not only_4h and not only_crypto:
        try:
            import compute_portfolio_analytics as cpa
            cpa.ensure_fresh_portfolio_analytics(max_age_days=7)
        except Exception as exc:
            print(f"[ANALYTICS] Non-fatal portfolio analytics refresh error: {exc}")


TRACKED_WATCHLIST_PATH = ROOT / "results" / "tracked_watchlist.json"

TW_STOCK_NAMES = {
    "0050.TW": "元大台灣50", "2330.TW": "台積電", "2317.TW": "鴻海", "2454.TW": "聯發科", "2308.TW": "台達電",
    "2382.TW": "廣達", "2881.TW": "富邦金", "2882.TW": "國泰金", "2891.TW": "中信金", "3711.TW": "日月光投控",
    "2412.TW": "中華電", "2303.TW": "聯電", "2886.TW": "兆豐金", "2884.TW": "玉山金", "2885.TW": "元大金",
    "1216.TW": "統一", "2357.TW": "華碩", "3231.TW": "緯創", "2345.TW": "智邦", "2301.TW": "光寶科",
    "3034.TW": "聯詠", "2379.TW": "瑞昱", "2327.TW": "國巨", "3008.TW": "大立光", "2395.TW": "研華",
    "2892.TW": "第一金", "5880.TW": "合庫金", "2880.TW": "華南金", "2883.TW": "凱基金", "2887.TW": "台新金",
    "2890.TW": "永豐金", "5871.TW": "中租-KY", "1301.TW": "台塑", "1303.TW": "南亞", "1326.TW": "台化",
    "2002.TW": "中鋼", "1101.TW": "台泥", "2207.TW": "和泰車", "2912.TW": "統一超", "3045.TW": "台灣大",
    "4904.TW": "遠傳", "2603.TW": "長榮", "2609.TW": "陽明", "2615.TW": "萬海", "2618.TW": "長榮航",
    "2610.TW": "華航", "3037.TW": "欣興", "3017.TW": "奇鋐", "2360.TW": "致茂", "2408.TW": "南亞科",
    "2376.TW": "技嘉", "2356.TW": "英業達", "2324.TW": "仁寶", "2353.TW": "宏碁", "2383.TW": "台光電",
    "2377.TW": "微星", "2344.TW": "華邦電", "2337.TW": "旺宏", "3005.TW": "神基", "2449.TW": "京元電子",
    "6239.TW": "力成", "4938.TW": "和碩", "1504.TW": "東元", "1513.TW": "中興電", "1519.TW": "華城",
    "2049.TW": "上銀", "1590.TW": "亞德客-KY", "2371.TW": "大同", "1605.TW": "華新", "1402.TW": "遠東新",
    "1476.TW": "儒鴻", "9910.TW": "豐泰", "2105.TW": "正新", "2542.TW": "興富發", "1102.TW": "亞泥",
    "2801.TW": "彰銀", "2812.TW": "台中銀", "9904.TW": "寶成", "9921.TW": "巨大", "1795.TW": "美時",
}


def export_tracked_watchlist_snapshot(ledger: dict, universes: dict) -> None:
    """
    Export live per-asset tracked watchlist telemetry (results/tracked_watchlist.json) covering all
    230 monitored assets (US-100 / TW-80 / Crypto-50) with onboarding date, tier, live quote,
    trend regime, RSI2, RS60, and live position/order status. Preserves unloaded markets on partial runs.
    """
    from universes_50 import (
        TW_CORE_50_SYMBOLS, TW_80_SYMBOLS,
        US_CORE_50_SYMBOLS, US_100_SYMBOLS,
        CRYPTO_50_SYMBOLS, CRYPTO_CORE_15,
    )

    now_twt = datetime.now(TWT).strftime("%Y-%m-%d %H:%M:%S")
    existing_by_key = {}
    if TRACKED_WATCHLIST_PATH.exists():
        try:
            old = json.loads(TRACKED_WATCHLIST_PATH.read_text(encoding="utf-8"))
            for item in old.get("items", []):
                existing_by_key[(item.get("market"), item.get("symbol"))] = item
        except Exception:
            pass

    strats_by_mkt = {s["market"]: s for s in ledger.get("activeProbationStrategies", [])}
    tw_core_set = set(TW_CORE_50_SYMBOLS)
    us_core_set = set(US_CORE_50_SYMBOLS)
    c14_set = CRYPTO_CORE_15 - {"PAXGUSDT"}

    market_specs = [
        ("TW_50_1D", "🇹🇼 台股 80", TW_80_SYMBOLS),
        ("US_50_1D", "🇺🇸 美股 100", US_100_SYMBOLS),
        ("CRYPTO_50_1D", "🪙 加密 50", CRYPTO_50_SYMBOLS),
    ]

    items = []
    for mkey, mlabel, sym_list in market_specs:
        strat = strats_by_mkt.get(mkey, {})
        prog = strat.get("liveProgress", {})
        regime_active = bool(prog.get("latestRegime", {}).get("regimeActiveForEntries", False))
        open_map = {p["symbol"]: p for p in prog.get("openPositions", []) if p.get("symbol")}
        pend_map = {o["symbol"]: o for o in prog.get("pendingOrders", []) if o.get("symbol")}
        # For crypto, also surface 4H open/pending status on the same 50-coin watchlist
        if mkey == "CRYPTO_50_1D":
            s4 = strats_by_mkt.get("CRYPTO_50_4H", {})
            p4 = s4.get("liveProgress", {})
            regime_active = regime_active or bool(p4.get("latestRegime", {}).get("regimeActiveForEntries", False))
            for p in p4.get("openPositions", []):
                open_map.setdefault(p["symbol"], p)
            for o in p4.get("pendingOrders", []):
                pend_map.setdefault(o["symbol"], o)

        u = universes.get(mkey)
        # If only CRYPTO_50_4H ran, fall back to 4H universe bars for fresh crypto quotes
        if u is None and mkey == "CRYPTO_50_1D" and "CRYPTO_50_4H" in universes:
            u = universes["CRYPTO_50_4H"]

        for sym in sym_list:
            if mkey == "TW_50_1D":
                is_core = sym in tw_core_set
                added_at = "2026-12-15" if is_core else "2026-12-23"
                tier = "台灣50核心" if is_core else "中型30擴編"
                name = TW_STOCK_NAMES.get(sym, sym.replace(".TW", ""))
            elif mkey == "US_50_1D":
                is_core = sym in us_core_set
                added_at = "2026-12-15" if is_core else "2026-12-23"
                tier = "美股核心50" if is_core else "S&P100擴編"
                name = sym
            else:
                added_at = "2026-12-15"
                tier = "Core-14老幣" if sym in c14_set else ("黃金穩定幣" if sym == "PAXGUSDT" else "前50主流幣")
                name = sym.replace("USDT", "")

            prev = existing_by_key.get((mkey, sym), {})
            sdata = (u.get("data") or {}).get(sym) if u else None
            if sdata and sdata.get("bars"):
                bars = sdata["bars"]
                ind = sdata["ind"]
                idx = len(bars) - 1
                b = bars[idx]
                prev_c = bars[idx - 1].close if idx >= 1 else b.close
                day_chg = round((b.close / prev_c - 1.0) * 100.0, 2) if prev_c > 0 else 0.0
                s50 = ind.get("sma300", [None])[idx] if u.get("market") == "CRYPTO_50_4H" else ind.get("sma50", [None])[idx]
                s200 = ind.get("sma1200", [None])[idx] if u.get("market") == "CRYPTO_50_4H" else ind.get("sma200", [None])[idx]
                if s50 is not None and s200 is not None:
                    if b.close > s50 and s50 > s200:
                        trend_code, trend_state = "BULL_ALIGN", "🟢 多頭排列 (收>50>200MA)"
                    elif b.close > s200:
                        trend_code, trend_state = "ABOVE_200", "🟡 年線之上 (收>200MA)"
                    else:
                        trend_code, trend_state = "BEAR_BELOW_200", "🔴 空頭弱勢 (收<200MA)"
                else:
                    trend_code, trend_state = "WARMUP", "⚪ 指標計算中"
                rsi2 = ind.get("rsi2", [None])[idx]
                r60 = ind.get("ret60d", [None])[idx]
                b_r60 = (sdata.get("bench", [{}])[idx] or {}).get("ret60d")
                rs60 = round(r60 - b_r60, 1) if (r60 is not None and b_r60 is not None) else None
                last_close = round(b.close, 4 if b.close < 10 else 2)
                last_bar = b.dt
                last_checked = now_twt
            else:
                last_close = prev.get("lastClose")
                day_chg = prev.get("dayChgPct")
                last_bar = prev.get("lastBarDate")
                trend_code = prev.get("trendCode", "NO_DATA")
                trend_state = prev.get("trendState", "⚪ 待下輪掃描")
                rsi2 = prev.get("rsi2")
                rs60 = prev.get("rs60")
                last_checked = prev.get("lastCheckedAt")

            if sym in open_map:
                pos = open_map[sym]
                track_code = "OPEN"
                track_status = f"🟢 持有中（進場 {pos.get('entryPrice')}）"
            elif sym in pend_map:
                ord_i = pend_map[sym]
                track_code = "PENDING"
                track_status = f"🟡 待成交掛單（{ord_i.get('orderType', 'OPEN')}）"
            elif regime_active:
                track_code = "WATCH_READY"
                track_status = "👀 瞄準監控（大盤綠燈）"
            else:
                track_code = "WATCH_DEFEND"
                track_status = "🛡️ 正常監控（空手保護）"

            items.append({
                "market": mkey,
                "marketLabel": mlabel,
                "symbol": sym,
                "name": name,
                "tier": tier,
                "addedAt": added_at,
                "lastBarDate": last_bar,
                "lastClose": last_close,
                "dayChgPct": day_chg,
                "trendCode": trend_code,
                "trendState": trend_state,
                "rsi2": round(rsi2, 1) if rsi2 is not None else None,
                "rs60": rs60,
                "trackCode": track_code,
                "trackStatus": track_status,
                "lastCheckedAt": last_checked,
            })

    counts = {
        "total": len(items),
        "TW_50_1D": sum(1 for x in items if x["market"] == "TW_50_1D"),
        "US_50_1D": sum(1 for x in items if x["market"] == "US_50_1D"),
        "CRYPTO_50_1D": sum(1 for x in items if x["market"] == "CRYPTO_50_1D"),
        "bullAlign": sum(1 for x in items if x["trendCode"] == "BULL_ALIGN"),
        "openOrPending": sum(1 for x in items if x["trackCode"] in ("OPEN", "PENDING")),
    }
    payload = {
        "updatedAt": now_twt,
        "timezone": "Asia/Taipei",
        "counts": counts,
        "items": items,
    }
    TRACKED_WATCHLIST_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[WATCHLIST] Exported {counts['total']} tracked assets -> results/tracked_watchlist.json (BullAlign={counts['bullAlign']}, Open/Pending={counts['openOrPending']}).")


if __name__ == "__main__":
    main()
