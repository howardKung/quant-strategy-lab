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


def run_crypto_g6_daily_check(strat: dict, universe: dict) -> dict:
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

    prog["latestRegime"] = {
        "asOfClosedBar": last_date,
        "btcClose": round(btc_close, 2),
        "btcSma200": round(btc_s200, 2) if btc_s200 else None,
        "btcSma50": round(btc_s50, 2) if btc_s50 else None,
        "breadth50Pct": round(b50_val * 100.0, 1),
        "btcStrongBull": btc_strong,
        "regimeActiveForEntries": regime_active,
        "regimeNote": (
            "🟢 BTC強多且50幣廣度≥50%，允許產出隔日 Ex-Ante 限價掛單"
            if regime_active
            else "🛡️ 體制保護空手待命（BTC未站穩強多或50幣廣度<50%，0 曝險）"
        ),
    }

    # Avoid duplicating daily evaluation for the same closed bar date
    already_logged = any(row.get("barDate") == last_date for row in prog.get("dailyCheckLog", []))
    if already_logged:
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
            stats["ordersFilled"] += 1
            open_pos.append({
                "symbol": sym,
                "isCore14": sym in rl.CRYPTO_CORE_14,
                "entryDate": last_date,
                "entryPrice": round(fill_px, 6),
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
            rec = {
                "symbol": sym,
                "isCore14": pos["isCore14"],
                "entryDate": pos["entryDate"],
                "exitDate": last_date,
                "entryPrice": pos["entryPrice"],
                "exitPrice": round(exit_px, 6),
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

    prog["latestRegime"] = {
        "asOfClosedBar": last_date,
        "spxClose": round(spx_close, 2) if spx_close else None,
        "spxRsi2": round(spx_rsi2, 1) if spx_rsi2 is not None else None,
        "spxBullAlign2050200": bull_align,
        "vixClose": round(vix_close, 2) if vix_close else None,
        "vixSpikeRatio": vix_ratio,
        "regimeActiveForEntries": regime_active,
        "regimeNote": regime_note,
    }

    already_logged = any(row.get("barDate") == last_date for row in prog.get("dailyCheckLog", []))
    if already_logged:
        return prog

    stats = prog["stats"]
    open_pos = prog.get("openPositions", [])
    still_pending = []
    # 1. Resolve yesterday's Next-Bar Open orders against `last_date` (100% fill at b.open)
    for ord_item in prog.get("pendingOrders", []):
        if last_date <= ord_item["signalDate"]:
            still_pending.append(ord_item)
            continue
        sym = ord_item["symbol"]
        sdata = universe["data"].get(sym)
        if not sdata or last_date not in sdata["date_to_idx"]:
            continue
        b = sdata["bars"][sdata["date_to_idx"][last_date]]
        fill_px = b.open
        stats["ordersFilled"] += 1
        open_pos.append({
            "symbol": sym,
            "entryDate": last_date,
            "entryPrice": round(fill_px, 4),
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
            closed.append({
                "symbol": sym,
                "entryDate": pos["entryDate"],
                "exitDate": last_date,
                "entryPrice": pos["entryPrice"],
                "exitPrice": round(exit_px, 4),
                "barsHeld": pos["barsHeld"],
                "netRetPct": net_ret,
                "exitReason": exit_reason,
            })
        else:
            pos["barsHeld"] = pos.get("barsHeld", 1) + (1 if last_date > pos["entryDate"] else 0)
            remaining_open.append(pos)

    prog["openPositions"] = remaining_open
    prog["closedTrades"] = closed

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
    }

    already_logged = any(row.get("barDate") == last_date for row in prog.get("dailyCheckLog", []))
    if already_logged:
        return prog

    stats = prog["stats"]
    open_pos = prog.get("openPositions", [])
    still_pending = []
    # 1. Resolve yesterday's Next-Bar Open orders (blocking +10% limit-up lockup)
    for ord_item in prog.get("pendingOrders", []):
        if last_date <= ord_item["signalDate"]:
            still_pending.append(ord_item)
            continue
        sym = ord_item["symbol"]
        sdata = universe["data"].get(sym)
        if not sdata or last_date not in sdata["date_to_idx"]:
            continue
        idx = sdata["date_to_idx"][last_date]
        b = sdata["bars"][idx]
        prev_c = sdata["bars"][idx - 1].close if idx >= 1 else 0.0
        if prev_c > 0 and b.open >= prev_c * 1.095 and b.low >= prev_c * 1.090:
            # Locked +10% limit-up all day: cannot buy at open
            continue
        fill_px = b.open
        stats["ordersFilled"] += 1
        open_pos.append({
            "symbol": sym,
            "isTech": sym in TW_TECH_SET,
            "entryDate": last_date,
            "entryPrice": round(fill_px, 4),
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
            closed.append({
                "symbol": sym,
                "isTech": pos.get("isTech", sym in TW_TECH_SET),
                "entryDate": pos["entryDate"],
                "exitDate": last_date,
                "entryPrice": pos["entryPrice"],
                "exitPrice": round(exit_px, 4),
                "barsHeld": pos["barsHeld"],
                "netRetPct": net_ret,
                "exitReason": exit_reason,
            })
        else:
            pos["barsHeld"] = pos.get("barsHeld", 1) + (1 if last_date > pos["entryDate"] else 0)
            remaining_open.append(pos)

    prog["openPositions"] = remaining_open
    prog["closedTrades"] = closed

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

    prog["latestRegime"] = {
        "asOfClosedBar": lb.dt,
        "btcClose": round(btc_close, 2),
        "btcSma1200": round(btc_s1200, 2) if btc_s1200 else None,
        "btcSma300": round(btc_s300, 2) if btc_s300 else None,
        "btcZ6": round(btc_z6, 3) if btc_z6 is not None else None,
        "breadth50Pct": round(b50_val * 100.0, 1),
        "btcBull": btc_bull,
        "regimeActiveForEntries": regime_active_now,
        "regimeNote": (
            "🟢 BTC 4H站穩50/200日均線、原生z6穩盤且廣度≥40%，允許產出下根4H開盤單"
            if regime_active_now
            else "🛡️ 體制保護空手待命（BTC 4H未站穩50/200日線、z6<-1.2σ或廣度<40%，0 曝險）"
        ),
    }

    if not bars_to_process:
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
            stats["ordersFilled"] += 1
            open_pos.append({
                "symbol": sym,
                "isCore14": sym in rl.CRYPTO_CORE_14,
                "entryDate": bar_dt,
                "entryPrice": round(fill_px, 6),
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
                rec = {
                    "symbol": sym,
                    "isCore14": pos["isCore14"],
                    "entryDate": pos["entryDate"],
                    "exitDate": bar_dt,
                    "entryPrice": pos["entryPrice"],
                    "exitPrice": round(exit_px, 6),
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
    return prog


def main() -> None:
    only_4h = "--only-4h" in sys.argv
    if not LEDGER_PATH.exists():
        print("[PROBATION] No ledger.json found; skipping.")
        return
    ledger = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
    active = ledger.get("activeProbationStrategies", [])
    if not active:
        print("[PROBATION] No active probation strategies; skipping.")
        return

    universes = {}
    for strat in active:
        if strat.get("status") != "ACTIVE_PROBATION_ZERO_CAPITAL":
            continue
        mkey = strat["market"]
        if only_4h and mkey != "CRYPTO_50_4H":
            continue
        if mkey not in universes:
            if mkey == "CRYPTO_50_4H":
                universes[mkey] = load_crypto_4h_probation_universe(1450)
            else:
                universes[mkey] = rl.load_market_universe(mkey)
        if mkey == "CRYPTO_50_1D":
            run_crypto_g6_daily_check(strat, universes[mkey])
            reg = strat["liveProgress"]["latestRegime"]
            st = strat["liveProgress"]["stats"]
            print(
                f"[PROBATION] {strat['id']} | Bar={reg['asOfClosedBar']} BTC={reg['btcClose']} "
                f"Breadth50={reg['breadth50Pct']}% Active={reg['regimeActiveForEntries']} | "
                f"Pending={len(strat['liveProgress']['pendingOrders'])} Open={len(strat['liveProgress']['openPositions'])} "
                f"Closed={st['closedCount']} Kill={st['killSwitchTriggered']}"
            )
        elif mkey == "US_50_1D":
            run_us_g7r_daily_check(strat, universes[mkey])
            reg = strat["liveProgress"]["latestRegime"]
            st = strat["liveProgress"]["stats"]
            print(
                f"[PROBATION] {strat['id']} | Bar={reg['asOfClosedBar']} SPX={reg['spxClose']} "
                f"SPX_RSI2={reg['spxRsi2']} VIX={reg['vixClose']} Active={reg['regimeActiveForEntries']} | "
                f"Pending={len(strat['liveProgress']['pendingOrders'])} Open={len(strat['liveProgress']['openPositions'])} "
                f"Closed={st['closedCount']} Kill={st['killSwitchTriggered']}"
            )
        elif mkey == "TW_50_1D":
            run_tw_g9_daily_check(strat, universes[mkey])
            reg = strat["liveProgress"]["latestRegime"]
            st = strat["liveProgress"]["stats"]
            print(
                f"[PROBATION] {strat['id']} | Bar={reg['asOfClosedBar']} TWII={reg['twiiClose']} "
                f"TW_z3={reg['twiiZ3']} SOX_z3={reg['soxZ3']} Spread={reg['zSpread']} Active={reg['regimeActiveForEntries']} | "
                f"Pending={len(strat['liveProgress']['pendingOrders'])} Open={len(strat['liveProgress']['openPositions'])} "
                f"Closed={st['closedCount']} Kill={st['killSwitchTriggered']}"
            )
        elif mkey == "CRYPTO_50_4H":
            run_crypto_4h_g11_check(strat, universes[mkey])
            reg = strat["liveProgress"]["latestRegime"]
            st = strat["liveProgress"]["stats"]
            print(
                f"[PROBATION] {strat['id']} | Bar4H={reg['asOfClosedBar']} BTC={reg['btcClose']} "
                f"BTC_z6={reg['btcZ6']} Breadth50={reg['breadth50Pct']}% Active={reg['regimeActiveForEntries']} | "
                f"Pending={len(strat['liveProgress']['pendingOrders'])} Open={len(strat['liveProgress']['openPositions'])} "
                f"Closed={st['closedCount']} Kill={st['killSwitchTriggered']}"
            )

    LEDGER_PATH.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("[PROBATION] Updated forward_sandbox/ledger.json ($0 real capital, 0% AI quota).")


if __name__ == "__main__":
    main()
