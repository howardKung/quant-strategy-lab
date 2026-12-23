#!/usr/bin/env python3
"""
Objective, broad-sector tiered universes for Division 4 Quant Strategy Lab (v3.4):
  - US Equities: 100 symbols (S&P 100 broad cross-sector blue-chip veterans, 100% 2017-2026)
  - TW Equities: 80 symbols  (TW-50 + Top-30 high-liquidity Mid-Cap 100 cross-sector leaders)
  - Crypto Spot: 50 symbols  (locked at 50 liquid majors; intentionally avoids rank 51-100 altcoin survivorship/delisting tail)

Anti-Cherry-Picking & Anti-Survivorship-Bias Charter:
  - Fixed broad-market lists spanning every major sector (explicitly including weaker traditional/cyclical sectors).
  - Non-contiguous 3-year regime slices (2021, 2023, 2025) + 2022 Bear Stress + 2024 Bridge + 2026 Live OOS.
  - 100% legal, free public market data sources (Yahoo Finance / Binance Vision).
"""

TW_CORE_50_SYMBOLS = [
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

TW_MIDCAP_30_ADDITIONS = [
    # Semis, Electronics & AI Supply Chain (12)
    "2376.TW", "2356.TW", "2324.TW", "2353.TW", "2383.TW", "2377.TW",
    "2344.TW", "2337.TW", "3005.TW", "2449.TW", "6239.TW", "4938.TW",
    # Industrial, Heavy Electric, Machinery & Wire (7)
    "1504.TW", "1513.TW", "1519.TW", "2049.TW", "1590.TW", "2371.TW", "1605.TW",
    # Textiles, Materials, Construction & Cement (6)
    "1402.TW", "1476.TW", "9910.TW", "2105.TW", "2542.TW", "1102.TW",
    # Finance, Consumer, Bike & Biotech (5)
    "2801.TW", "2812.TW", "9904.TW", "9921.TW", "1795.TW",
]

# Backward-compatible symbol name exported to research_loop & forward_probation_runner (now 80 symbols)
TW_50_SYMBOLS = TW_CORE_50_SYMBOLS + TW_MIDCAP_30_ADDITIONS
TW_80_SYMBOLS = TW_50_SYMBOLS

US_CORE_50_SYMBOLS = [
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

US_SP100_50_ADDITIONS = [
    # Tech & Semis (9)
    "ACN", "INTU", "NOW", "ADI", "LRCX", "KLAC", "MU", "PANW", "SNPS",
    # Financials (8)
    "C", "SCHW", "AXP", "SPGI", "CB", "CME", "PGR", "USB",
    # Healthcare (9)
    "ISRG", "DHR", "BMY", "GILD", "AMGN", "MDT", "SYK", "CVS", "CI",
    # Industrials & Defense (9)
    "RTX", "HON", "UNP", "UPS", "DE", "LMT", "BA", "ETN", "MMM",
    # Consumer & Retail (8)
    "MCD", "NKE", "SBUX", "LOW", "TJX", "TGT", "MDLZ", "CL",
    # Energy, Utilities & Materials (7)
    "COP", "SLB", "EOG", "NEE", "DUK", "SO", "LIN",
]

# Backward-compatible symbol name exported to research_loop & forward_probation_runner (now 100 symbols)
US_50_SYMBOLS = US_CORE_50_SYMBOLS + US_SP100_50_ADDITIONS
US_100_SYMBOLS = US_50_SYMBOLS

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

UNIVERSE_TIER_CONFIG = {
    "TW_50_1D": {"label": "台股 80 檔日線 (TW 80 · 1D)", "count": len(TW_80_SYMBOLS), "tierNote": "台灣 50 + 高流動性跨產業中型 30 檔"},
    "US_50_1D": {"label": "美股 100 檔日線 (US 100 · 1D)", "count": len(US_100_SYMBOLS), "tierNote": "S&P 100 全產業大型權值股"},
    "CRYPTO_50_1D": {"label": "加密現貨 50 檔日線 (Crypto 50 · 1D)", "count": len(CRYPTO_50_SYMBOLS), "tierNote": "鎖定前 50 高流動性主流幣（避開短命山寨尾端）"},
    "CRYPTO_50_4H": {"label": "加密現貨 50 檔 4H (Crypto 50 · 4H)", "count": len(CRYPTO_50_SYMBOLS), "tierNote": "鎖定前 50 高流動性主流幣（避開短命山寨尾端）"},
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
