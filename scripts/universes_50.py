#!/usr/bin/env python3
"""
Objective, broad-sector 50-asset universes for Division 4 Quant Strategy Lab.
Anti-Cherry-Picking Charter:
  - Fixed broad-market blue-chip / high-liquidity lists spanning multiple sectors.
  - NEVER cherry-pick only recent winners to inflate win rate.
  - 100% legal, free public market data sources (Yahoo Finance / Binance Vision).
"""

# 50 Taiwan blue-chip / TW50 representative stocks across tech, finance, telecom, shipping, industrials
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

# 50 US S&P 500 leaders spanning Tech, Comms, Financials, Healthcare, Consumer, Industrials, Energy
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

# 50 liquid non-stablecoin Binance Vision spot USDT pairs (long-history majors + L1/L2/DeFi/Infra/Gold)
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

# Non-contiguous 3-year regime slices (strictly separated market regimes) + latest live OOS year
NON_CONTIGUOUS_SLICES = [
    {"id": "Y2021", "label": "2021 (寬鬆多頭/輪動)", "start": "2021-01-01", "end": "2021-12-31"},
    {"id": "Y2023", "label": "2023 (高利率震盪復甦)", "start": "2023-01-01", "end": "2023-12-31"},
    {"id": "Y2025", "label": "2025 (關稅衝擊/分化市)", "start": "2025-01-01", "end": "2025-12-31"},
]

LATEST_OOS_SLICE = {
    "id": "Y2026_OOS",
    "label": "2026 (最新前向樣本外)",
    "start": "2026-01-01",
    "end": "2026-12-31",
}
