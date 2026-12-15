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


def main() -> None:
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
        if mkey not in universes:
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

    LEDGER_PATH.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("[PROBATION] Updated forward_sandbox/ledger.json ($0 real capital, 0% AI quota).")


if __name__ == "__main__":
    main()
