#!/usr/bin/env python3
"""
Objective, broad-sector 50-asset universes for Division 4 Quant Strategy Lab (v3.0).
Anti-Cherry-Picking & Anti-Survivorship-Bias Charter:
  - Fixed broad-market blue-chip / high-liquidity lists spanning multiple sectors
    (explicitly including weaker traditional/cyclical sectors, NEVER only AI winners).
  - Non-contiguous 3-year regime slices (2021, 2023, 2025)
    + Dedicated 2022 Bear Market Stress Test (2022)
    + Latest 2026 Live OOS slice.
  - 100% legal, free public market data sources (Yahoo Finance / Binance Vision).
"""

TW_50_SYMBOLS = [
    "0050.TW", "2330.TW", "2317.TW", "2454.TW", "2308.TW",
    "2382.TW", "2881.TW", "2882.TW", "2891.TW", "3711.TW",
    "2412.TW", "2303.TW", "2886.TW", "2884.TW", "2885.TW",
    "1216.TW", "2357.TW", "3231.TW", "2345.TW", "2301.TW",
    "3034.TW", "2379.TW", "2327.TW", "3008.TW", "2395.TW",
    "2892.TW", "5880.TW", "2880.TW", "2883.TW", "2887.TW",
    "2890.TW", "5871.TW", "1301.TW", "1303.TW", "1326.TW",
    "2002.TW", "1101.TW", "2207.TW", "2912.TW", "3045.TW",
    "4904.TW", "2603.TW", "2609.TW", "2615.TW", "2618.TW",
    "2610.TW", "3037.TW", "3017.TW", "2360.TW", "2408.TW",
]

US_50_SYMBOLS = [
    # Tech & Semis (15)
    "AAPL", "MSFT", "NVDA", "AVGO", "ORCL",
    "CRM", "ADBE", "AMD", "QCOM", "TXN",
    "INTC", "IBM", "CSCO", "AMAT", "TSM",
    # Comms & Media (6)
    "GOOGL", "META", "NFLX", "DIS", "TMUS", "VZ",
    # Financials (9)
    "JPM", "BAC", "WFC", "GS", "MS",
    "V", "MA", "BRK-B", "BLK",
    # Healthcare (8)
    "LLY", "UNH", "JNJ", "ABBV", "MRK",
    "PFE", "TMO", "ABT",
    # Consumer, Industrials & Energy (12)
    "AMZN", "TSLA", "WMT", "COST", "HD",
    "PG", "KO", "PEP", "CAT", "GE",
    "XOM", "CVX",
]

CRYPTO_50_SYMBOLS = [
    "BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT",
    "ADAUSDT", "DOGEUSDT", "TRXUSDT", "LINKUSDT", "AVAXUSDT",
    "DOTUSDT", "LTCUSDT", "BCHUSDT", "UNIUSDT", "ATOMUSDT",
    "ETCUSDT", "XLMUSDT", "FILUSDT", "ICPUSDT", "NEARUSDT",
    "AAVEUSDT", "VETUSDT", "ALGOUSDT", "HBARUSDT", "QNTUSDT",
    "GRTUSDT", "MKRUSDT", "SNXUSDT", "COMPUSDT", "CRVUSDT",
    "LDOUSDT", "OPUSDT", "ARBUSDT", "APTUSDT", "SUIUSDT",
    "INJUSDT", "RUNEUSDT", "STXUSDT", "IMXUSDT", "FETUSDT",
    "RENDERUSDT", "THETAUSDT", "SANDUSDT", "MANAUSDT", "AXSUSDT",
    "CHZUSDT", "EGLDUSDT", "XTZUSDT", "ZECUSDT", "PAXGUSDT",
]

# Core 15 long-history liquid crypto majors (tracked separately to monitor altcoin survivorship drift)
CRYPTO_CORE_15 = {
    "BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT",
    "ADAUSDT", "DOGEUSDT", "TRXUSDT", "LINKUSDT", "AVAXUSDT",
    "DOTUSDT", "LTCUSDT", "BCHUSDT", "UNIUSDT", "PAXGUSDT",
}

NON_CONTIGUOUS_SLICES = [
    {"id": "Y2021", "label": "2021 (寬鬆多頭/輪動)", "start": "2021-01-01", "end": "2021-12-31"},
    {"id": "Y2023", "label": "2023 (高利率震盪復甦)", "start": "2023-01-01", "end": "2023-12-31"},
    {"id": "Y2025", "label": "2025 (關稅衝擊/分化市)", "start": "2025-01-01", "end": "2025-12-31"},
]

BEAR_STRESS_SLICE = {
    "id": "BEAR_2022",
    "label": "2022 (純正升息大熊市壓力測試)",
    "start": "2022-01-01",
    "end": "2022-12-31",
}

LATEST_OOS_SLICE = {
    "id": "Y2026_OOS",
    "label": "2026 (最新前向樣本外)",
    "start": "2026-01-01",
    "end": "2026-12-31",
}

BRIDGE_2024_SLICE = {
    "id": "CAL_2024",
    "label": "2024 (跳年防禦反作弊橋接切片)",
    "start": "2024-01-01",
    "end": "2024-12-31",
}

HIST_PRE2021_SLICE = {
    "id": "HIST_PRE2021",
    "label": "2017-2020 (長週期多空結構壓測)",
    "start": "2017-01-01",
    "end": "2020-12-31",
}

