#!/usr/bin/env python3
"""
Antigravity Division 4: Quant Strategy Lab — Isolated Discord Notifier (0% AI Quota)
100% isolated inside `quant-strategy-lab` (zero shared files or secrets with Div 2 / Div 3).

Channels (via environment variables / GitHub Actions Secrets):
  - DISCORD_WEBHOOK_DIV4_STOCK  -> #四部-股市模擬 (TW 1D + US 1D)
  - DISCORD_WEBHOOK_DIV4_CRYPTO -> #四部-加密模擬 (Crypto 1D + Crypto 4H)

Cadence:
  1. Instant Push: ORDER_PLACED / FILL / EXIT / STOP_LOSS / KILL_SWITCH
  2. Daily 1x Morning Digest (first check after 06:00 TWT each day, deduplicated in ledger.json)
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

TWT = timezone(timedelta(hours=8))
DASHBOARD_URL = "https://howardkung.github.io/quant-strategy-lab/"
LEDGER_PATH = Path(__file__).resolve().parent.parent / "forward_sandbox" / "ledger.json"

CHANNEL_META = {
    "stock": {
        "env": "DISCORD_WEBHOOK_DIV4_STOCK",
        "username": "量化四部・股市模擬官",
        "title_prefix": "📈 量化四部｜台美股獨立虛擬本金模擬",
        "markets": {"TW_50_1D", "US_50_1D"},
        "color": 0x38BDF8,
    },
    "crypto": {
        "env": "DISCORD_WEBHOOK_DIV4_CRYPTO",
        "username": "量化四部・加密模擬官",
        "title_prefix": "🪙 量化四部｜加密 1D/4H 獨立虛擬本金模擬",
        "markets": {"CRYPTO_50_1D", "CRYPTO_50_4H"},
        "color": 0x10B981,
    },
}


def _fmt_money(cur: str, amt: float) -> str:
    prefix = "NT$" if cur == "TWD" else "US$"
    if cur == "TWD":
        return f"{prefix}{amt:,.0f}"
    return f"{prefix}{amt:,.2f}"


def _fmt_pnl(cur: str, amt: float) -> str:
    sign = "+" if amt >= 0 else "-"
    return f"{sign}{_fmt_money(cur, abs(amt))}"


def _post_webhook(url: str, username: str, embeds: list[dict]) -> bool:
    if not url:
        return False
    payload = {
        "username": username,
        "embeds": embeds[:10],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "User-Agent": "Antigravity-Div4-QuantLab/3.3",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        return 200 <= resp.status < 300


def _build_event_embed(ev: dict, now_str: str) -> dict:
    etype = ev["type"]
    mkey = ev["market"]
    sid = ev["strategyId"]
    d = ev["data"]
    acct = ev.get("account") or {}
    cur = acct.get("currency", "USD")
    eq_str = _fmt_money(cur, float(acct.get("totalEquity", 0.0)))
    ret_str = f"{float(acct.get('totalReturnPct', 0.0)):+.2f}%"

    if etype == "ORDER_PLACED":
        color = 0xF59E0B
        title = f"📌 [{mkey}] 新掛單訊號 — {d.get('symbol')}"
        px_info = f"限價 `{d.get('limitPrice')}`（貫穿觸發 `{d.get('penetrationTrigger')}`）" if d.get("limitPrice") else f"純下根開盤單（參考收盤 `{d.get('signalClose')}`）"
        desc = f"策略 `{sid}`\n訊號棒：`{d.get('signalDate') or d.get('signalBar')}`\n執行方式：{px_info}"
    elif etype == "FILL":
        color = 0x2563EB
        title = f"🟢 [{mkey}] 模擬進場成交 — {d.get('symbol')}"
        desc = (
            f"策略 `{sid}`\n"
            f"進場價：`{d.get('entryPrice')}` ｜ 數量：`{d.get('qty')}` ｜ 投入：`{_fmt_money(cur, float(d.get('entryNotional', 0.0)))}`\n"
            f"硬停損價：`{d.get('stopPrice')}` ｜ 進場棒：`{d.get('entryDate')}`"
        )
    elif etype == "EXIT":
        pnl_pct = float(d.get("netRetPct", 0.0))
        pnl_amt = float(d.get("pnlAmt", 0.0))
        color = 0x10B981 if pnl_pct > 0 else 0xEF4444
        icon = "💰" if pnl_pct > 0 else "🛑"
        title = f"{icon} [{mkey}] 模擬平倉結算 — {d.get('symbol')} ({pnl_pct:+.2f}%)"
        desc = (
            f"策略 `{sid}` ｜ 出場原因：`{d.get('exitReason')}`（持倉 `{d.get('barsHeld')}` 棒）\n"
            f"進/出場價：`{d.get('entryPrice')}` ➔ `{d.get('exitPrice')}`\n"
            f"淨損益：**`{_fmt_pnl(cur, pnl_amt)} ({pnl_pct:+.2f}%)`**"
        )
    else:
        color = 0xDC2626
        title = f"🚨 [{mkey}] PRO 熔斷觸發停機 — {sid}"
        desc = f"觸發原因：**{d.get('reason')}**\n系統已自動將該策略切換為 `KILLED_BY_DECAY_TRIGGER` 並停止開倉。"

    return {
        "title": title,
        "url": DASHBOARD_URL,
        "description": desc,
        "color": color,
        "fields": [
            {"name": "帳戶總淨值（$0 模擬）", "value": f"`{eq_str}` ({ret_str})", "inline": True},
            {"name": "可用現金", "value": f"`{_fmt_money(cur, float(acct.get('cash', 0.0)))}`", "inline": True},
        ],
        "footer": {"text": f"Antigravity 第四事業部｜100% 獨立隔離模擬帳本 · {now_str} TWT"},
    }


def _build_digest_embed(channel: str, ledger: dict, now_str: str, is_activation: bool = False) -> dict:
    meta = CHANNEL_META[channel]
    strats = [
        s for s in ledger.get("activeProbationStrategies", [])
        if s.get("market") in meta["markets"]
    ]
    fields = []
    for s in strats:
        acct = s.get("paperAccount") or {}
        cur = acct.get("currency", "USD")
        reg = s.get("liveProgress", {}).get("latestRegime", {})
        st = s.get("liveProgress", {}).get("stats", {})
        op = s.get("liveProgress", {}).get("openPositions", [])
        po = s.get("liveProgress", {}).get("pendingOrders", [])
        g_ov = s.get("graduationCriteriaOverride") or s.get("graduationOverride") or {}
        min_tr = g_ov.get("minClosedForwardTrades", 15)
        eq_str = _fmt_money(cur, float(acct.get("totalEquity", 0.0)))
        init_str = _fmt_money(cur, float(acct.get("initialCapital", 0.0)))
        cash_str = _fmt_money(cur, float(acct.get("cash", 0.0)))
        pnl_str = _fmt_pnl(cur, float(acct.get("realizedPnl", 0.0)) + float(acct.get("unrealizedPnl", 0.0)))
        ret_str = f"{float(acct.get('totalReturnPct', 0.0)):+.2f}%"
        mkey = s["market"]

        if mkey == "TW_50_1D":
            reg_txt = f"TWII `{reg.get('twiiClose')}` (`z3={reg.get('twiiZ3')}σ`) · SOX `z3={reg.get('soxZ3')}σ` · 背離 `{reg.get('zSpread')}σ`"
        elif mkey == "US_50_1D":
            reg_txt = f"SPX `{reg.get('spxClose')}` (`RSI2={reg.get('spxRsi2')}`) · VIX `{reg.get('vixClose')}`"
        elif mkey == "CRYPTO_50_4H":
            reg_txt = f"BTC `${reg.get('btcClose')}` (`z6={reg.get('btcZ6')}σ`) · 廣度 `{reg.get('breadth50Pct')}%` · 棒 `{reg.get('asOfClosedBar')}`"
        else:
            reg_txt = f"BTC `${reg.get('btcClose')}` · 廣度 `{reg.get('breadth50Pct')}%` · 棒 `{reg.get('asOfClosedBar')}`"

        pos_txt = "空手" if not op else ", ".join(f"{x['symbol']}({x.get('unrealizedPnl', 0):+.1f})" for x in op)
        dist_list = reg.get("distanceToTrigger") or []
        dist_txt = " ｜ ".join(
            f"{'✅' if d.get('met') else '⏳'}{d.get('label', '').split(' ')[0]}:{d.get('gapText', '')}"
            for d in dist_list[:3]
        )
        radar_list = reg.get("topCandidates") or []
        radar_txt = ", ".join(f"{c.get('name', c.get('symbol'))}({c.get('close')})" for c in radar_list[:3]) if radar_list else "掃描中"
        gp = s.get("liveProgress", {}).get("graduationProgress") or {}
        days_el = gp.get("daysElapsed", s.get("liveProgress", {}).get("calendarDaysElapsed", 0))
        min_days = gp.get("minDays", 30)
        val = (
            f"策略：`{s['id']}`\n"
            f"本金 `{init_str}` ➔ **總淨值 `{eq_str}` ({ret_str} / `{pnl_str}`)**\n"
            f"現金：`{cash_str}` ｜ 持倉：`{pos_txt}` ｜ 掛單：`{len(po)}`\n"
            f"體制：{reg_txt}\n"
            f"解禁距離：{dist_txt or reg.get('regimeNote', '待命')}\n"
            f"Top3雷達：`{radar_txt}`\n"
            f"畢業進度：`{days_el}/{min_days}` 天 · 平倉 `{st.get('closedCount', 0)}/{min_tr}` 筆 · 勝率 `{st.get('winRatePct', 0)}%` · MTM MDD `{st.get('intradayMtmMddPct', 0)}%`"
        )
        fields.append({"name": f"🔹 {mkey}", "value": val, "inline": False})

    header = (
        f"🚀 {meta['title_prefix']}（獨立模擬帳本正式啟用！）"
        if is_activation
        else f"{meta['title_prefix']}｜每日晨間淨值與體制戰報"
    )
    desc = (
        "✅ 已接通 GitHub Actions 0% AI 額度全自動排程（與二/三部 100% 物理隔離）。\n"
        "• **即時推播**：掛單、進場、平倉、停損、熔斷即刻發報\n"
        "• **每日日報**：每日台灣時間 06:30 後發送 1 次淨值與體制總覽（空手不洗版）\n"
        "• **每週週報**：每週日 06:00 後發送 1 次畢業考與研發進度總覽"
        if is_activation
        else "以下為最新收棒後之第四事業部獨立虛擬本金模擬帳戶快照（`$0` 實金 · 純現貨 0x 槓桿）："
    )
    return {
        "title": header,
        "url": DASHBOARD_URL,
        "description": desc,
        "color": meta["color"],
        "fields": fields,
        "footer": {"text": f"Antigravity 第四事業部｜Quant Strategy Lab · {now_str} TWT"},
    }


def _read_json_safe(path: Path) -> dict:
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def _build_weekly_digest_embed(channel: str, ledger: dict, now_str: str) -> dict:
    meta = CHANNEL_META[channel]
    root = LEDGER_PATH.parent.parent
    wl = _read_json_safe(root / "results" / "tracked_watchlist.json")
    long_sum = _read_json_safe(root / "results" / "backtest_summary.json")
    short_sum = _read_json_safe(root / "results" / "short_backtest_summary.json")

    strats = [
        s for s in ledger.get("activeProbationStrategies", [])
        if s.get("market") in meta["markets"]
    ]
    fields = []
    for s in strats:
        acct = s.get("paperAccount") or {}
        cur = acct.get("currency", "USD")
        prog = s.get("liveProgress", {})
        reg = prog.get("latestRegime", {})
        gp = prog.get("graduationProgress") or {}
        st = prog.get("stats", {})
        days_el = gp.get("daysElapsed", prog.get("calendarDaysElapsed", 0))
        min_days = gp.get("minDays", 30)
        min_tr = gp.get("minTrades", 15)
        kill_txt = "🔴 已觸發熔斷" if st.get("killSwitchTriggered") else "🟢 熔斷安全（0 違規）"
        dist_list = reg.get("distanceToTrigger") or []
        dist_txt = " / ".join(f"{'✅' if d.get('met') else '⏳'}{d.get('gapText', '')}" for d in dist_list[:3])
        fields.append({
            "name": f"🎓 {s['market']} 畢業考週報",
            "value": (
                f"淨值：`{_fmt_money(cur, float(acct.get('totalEquity', 0.0)))}` ({float(acct.get('totalReturnPct', 0.0)):+.2f}%)\n"
                f"天數：`{days_el}/{min_days}` 天 ({gp.get('daysPct', 0)}%) ｜ 交易：`{st.get('closedCount', 0)}/{min_tr}` 筆\n"
                f"體制解禁：{dist_txt or reg.get('regimeNote', '待命')}\n"
                f"風控狀態：{kill_txt}"
            ),
            "inline": False,
        })

    w_cnt = wl.get("counts") or {}
    lp = long_sum.get("polling") or {}
    sp = short_sum.get("polling") or {}
    fields.append({
        "name": "🔬 230 檔追蹤池 & 研發佇列週覽",
        "value": (
            f"追蹤池：共 `{w_cnt.get('total', 230)}` 檔（多頭排列 `{w_cnt.get('bullAlign', 0)}` 檔 · 持倉/掛單 `{w_cnt.get('openOrPending', 0)}` 檔）\n"
            f"多頭純現貨研發：`{lp.get('queueCompleted', 0)}/{lp.get('queueTotal', 0)}`（第 `{lp.get('runCount', 0)}` 輪）\n"
            f"加密 1x 空單研發：`{sp.get('queueCompleted', 0)}/{sp.get('queueTotal', 0)}`（第 `{sp.get('runCount', 0)}` 輪 · 真實資金費率）"
        ),
        "inline": False,
    })

    return {
        "title": f"🗓️ {meta['title_prefix']}｜每週週日總結與畢業考週報",
        "url": DASHBOARD_URL,
        "description": "每週日固定發送 1 次：彙整 30 天試營運畢業進度、距離開倉解禁條件、以及四部最新策略研發進度（`$0` 實金 · `0%` AI 額度）。",
        "color": 0x8B5CF6,
        "fields": fields,
        "footer": {"text": f"Antigravity 第四事業部｜Weekly Digest · {now_str} TWT"},
    }


def dispatch_after_probation_run(ledger: dict, run_events: list[dict], only_4h: bool = False) -> None:
    now_twt = datetime.now(TWT)
    now_str = now_twt.strftime("%Y-%m-%d %H:%M")
    today_twt = now_twt.strftime("%Y-%m-%d")
    iso_yr, iso_wk, _ = now_twt.isocalendar()
    week_key = f"{iso_yr}-W{iso_wk:02d}"

    dstate = ledger.setdefault("discordState", {"lastDailyDigestDate": {}, "lastWeeklyDigestWeek": {}})
    last_digest = dstate.setdefault("lastDailyDigestDate", {})
    last_weekly = dstate.setdefault("lastWeeklyDigestWeek", {})

    # 1. Instant push for any trade/order/kill-switch events
    for ch in ("stock", "crypto"):
        if only_4h and ch != "crypto":
            continue
        url = os.environ.get(CHANNEL_META[ch]["env"], "").strip()
        ch_events = [e for e in run_events if e["channel"] == ch]
        if url and ch_events:
            embeds = [_build_event_embed(e, now_str) for e in ch_events]
            ok = _post_webhook(url, CHANNEL_META[ch]["username"], embeds)
            print(f"[DISCORD-DIV4] Sent {len(embeds)} instant event(s) to #{ch} -> ok={ok}")

    # 2. Daily 1x Morning Digest (first run on/after 06:00 TWT each day)
    if now_twt.hour >= 6:
        for ch in ("stock", "crypto"):
            if only_4h and ch != "crypto":
                continue
            url = os.environ.get(CHANNEL_META[ch]["env"], "").strip()
            if not url:
                continue
            if last_digest.get(ch) == today_twt:
                continue
            embed = _build_digest_embed(ch, ledger, now_str, is_activation=False)
            ok = _post_webhook(url, CHANNEL_META[ch]["username"], [embed])
            if ok:
                last_digest[ch] = today_twt
            print(f"[DISCORD-DIV4] Sent daily digest to #{ch} ({today_twt}) -> ok={ok}")

    # 3. Sunday 1x Weekly Digest (Sunday = weekday 6, after 06:00 TWT, idempotent per ISO week)
    if now_twt.weekday() == 6 and now_twt.hour >= 6:
        for ch in ("stock", "crypto"):
            if only_4h and ch != "crypto":
                continue
            url = os.environ.get(CHANNEL_META[ch]["env"], "").strip()
            if not url:
                continue
            if last_weekly.get(ch) == week_key:
                continue
            embed = _build_weekly_digest_embed(ch, ledger, now_str)
            ok = _post_webhook(url, CHANNEL_META[ch]["username"], [embed])
            if ok:
                last_weekly[ch] = week_key
            print(f"[DISCORD-DIV4] Sent Sunday weekly digest to #{ch} ({week_key}) -> ok={ok}")


def send_activation_test() -> None:
    ledger = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
    now_twt = datetime.now(TWT)
    now_str = now_twt.strftime("%Y-%m-%d %H:%M")
    today_twt = now_twt.strftime("%Y-%m-%d")
    dstate = ledger.setdefault("discordState", {"lastDailyDigestDate": {}, "lastWeeklyDigestWeek": {}})
    last_digest = dstate.setdefault("lastDailyDigestDate", {})
    for ch in ("stock", "crypto"):
        url = os.environ.get(CHANNEL_META[ch]["env"], "").strip()
        if not url:
            print(f"[DISCORD-DIV4] Missing env {CHANNEL_META[ch]['env']}; skipping #{ch}")
            continue
        embed = _build_digest_embed(ch, ledger, now_str, is_activation=True)
        ok = _post_webhook(url, CHANNEL_META[ch]["username"], [embed])
        if ok:
            last_digest[ch] = today_twt
        print(f"[DISCORD-DIV4] Activation card sent to #{ch} -> ok={ok}")
    LEDGER_PATH.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    if "--test-activation" in sys.argv:
        send_activation_test()
    elif "--dry-run-weekly" in sys.argv:
        ledger = json.loads(LEDGER_PATH.read_text(encoding="utf-8"))
        now_str = datetime.now(TWT).strftime("%Y-%m-%d %H:%M")
        for ch in ("stock", "crypto"):
            print(f"=== WEEKLY DRY RUN ({ch}) ===")
            print(json.dumps(_build_weekly_digest_embed(ch, ledger, now_str), ensure_ascii=False, indent=2))
