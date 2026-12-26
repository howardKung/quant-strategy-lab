# 🩳 第四事業部｜加密 1x 永續空單獨立研究回測總表（Gen-S1 & Gen-S2 · 真實資金費率）

- **最新輪詢時間**：`2026-12-26 15:51:27 (Asia/Taipei)`（第 **4** 輪 · 已測 `16 / 20`）
- **狀態**：`POLLING_ACTIVE_SEARCHING (1x空單獨立研究 · 剩餘假說 4)`｜**額度閘門**：`QUOTA_HEALTHY`
- **誠實風控假設**：嚴格鎖死 **1x 永續空單**；一般模式扣 `0.25%` 滑價＋**Binance Vision Core-14 真實歷史 USD-M 資金費率**（負資費全額照扣、**絕不計入正資費紅利**，缺日 fallback `0.02%/8h`）；2x 壓力扣 `0.60%`＋`max(2x真實負資費, 0.05%/8h)`；全面採 **盤中最高價 Intraday-HIGH 軋空停損與 MTM 回撤**；強制檢驗 **21/23/24 牛市軋空 MDD ≤ 12%**。

| 策略代號 | 週期 | 21-25盲測 WR/PF (n) | **Ex5 WR/PF/HighMTM** | **牛市軋空MDD** | **3×3高原** | **Core14 2xPF** | **2026 OOS (筆/日/月)** | 判定 |
| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| `CSHORT4H_S1_BEAR_B35_K125_Z12_WL_S24` | CRYPTO_50_4H_SHORT | **55.6%**/0.91 (347) | **60.0%**/1.10/36.0% (255) | 26.7% (83) | 0/9 | 0.93 | 55.8% (104/68d/10m) | `REJECT_CONTINUE_SEARCH` |
| `CSHORT4H_S1_BEAR_B35_K125_Z12_WL_S36` | CRYPTO_50_4H_SHORT | **53.9%**/0.86 (338) | **59.1%**/1.05/40.4% (247) | 33.2% (81) | 0/9 | 1.03 | 54.9% (102/66d/10m) | `REJECT_CONTINUE_SEARCH` |
| `CSHORT4H_S1_EARLY_B25_K130_Z10_S24` | CRYPTO_50_4H_SHORT | **55.6%**/0.98 (284) | **56.9%**/1.03/33.1% (218) | 22.1% (79) | 0/9 | 1.28 | 53.1% (64/43d/7m) | `REJECT_CONTINUE_SEARCH` |
| `CSHORT4H_S1_LOW30_B35_K125_Z12_WL` | CRYPTO_50_4H_SHORT | **43.7%**/0.86 (357) | **47.5%**/1.01/55.5% (238) | 45.7% (79) | 0/9 | 0.85 | 45.6% (92/61d/10m) | `REJECT_CONTINUE_SEARCH` |
| `CSHORT1D_S1_BEAR_B35_Z3_14_WL_S5` | CRYPTO_50_1D_SHORT | **59.3%**/0.98 (324) | **58.7%**/0.97/48.2% (206) | 28.3% (60) | 0/9 | 0.95 | 67.4% (89/61d/10m) | `REJECT_CONTINUE_SEARCH` |
| `CSHORT4H_S1_BEAR_B30_R2_85_S24` | CRYPTO_50_4H_SHORT | **68.3%**/0.81 (2256) | **70.2%**/0.97/45.0% (651) | 36.2% (187) | 0/9 | 0.51 | 70.4% (233/134d/10m) | `REJECT_CONTINUE_SEARCH` |
| `CSHORT4H_S1_RFOOT_B35_K120_IBS45_S36` | CRYPTO_50_4H_SHORT | **61.7%**/1.00 (342) | **60.7%**/0.93/44.5% (247) | 35.5% (80) | 0/9 | 0.96 | 68.1% (91/62d/10m) | `REJECT_CONTINUE_SEARCH` |
| `CSHORT1D_S1_DISP_VS_BTC_Z13_B35_S5` | CRYPTO_50_1D_SHORT | **56.8%**/0.93 (310) | **57.1%**/0.93/57.0% (238) | 32.2% (70) | 0/9 | 0.80 | 66.0% (106/68d/10m) | `REJECT_CONTINUE_SEARCH` |
| `CSHORT1D_S1_EARLY_B25_Z3_15_S7` | CRYPTO_50_1D_SHORT | **59.1%**/1.09 (220) | **55.8%**/0.90/44.1% (165) | 19.8% (60) | 0/9 | 1.31 | 57.1% (56/40d/8m) | `REJECT_CONTINUE_SEARCH` |
| `CSHORT1D_S2_C14_RETEST_B30_IBS40_R2_15` | CRYPTO_50_1D_SHORT | **59.1%**/0.68 (198) | **62.5%**/0.90/31.1% (104) | 15.7% (26) | 0/9 | 0.48 | 50.0% (32/32d/9m) | `REJECT_CONTINUE_SEARCH` |
| `CSHORT1D_S1_BEAR_B30_R2_80_WL_S5` | CRYPTO_50_1D_SHORT | **63.6%**/0.97 (616) | **61.0%**/0.87/50.6% (254) | 32.2% (75) | 0/9 | 0.83 | 70.7% (92/61d/10m) | `REJECT_CONTINUE_SEARCH` |
| `CSHORT1D_S2_C14_RETEST_B35_IBS45_BB15` | CRYPTO_50_1D_SHORT | **51.2%**/0.81 (303) | **55.2%**/0.86/41.6% (154) | 20.2% (34) | 0/9 | 0.59 | 48.3% (60/60d/9m) | `REJECT_CONTINUE_SEARCH` |
| `CSHORT1D_S1_BEAR_B35_R2_85_OB_S7` | CRYPTO_50_1D_SHORT | **61.5%**/1.00 (828) | **56.5%**/0.85/56.9% (313) | 45.4% (94) | 0/9 | 0.91 | 62.4% (125/81d/10m) | `REJECT_CONTINUE_SEARCH` |
| `CSHORT1D_S1_RFOOT_B35_Z3_13_IBS45_S5` | CRYPTO_50_1D_SHORT | **56.6%**/0.76 (196) | **55.6%**/0.81/26.1% (135) | 15.3% (35) | 0/9 | 0.53 | 72.9% (59/40d/10m) | `REJECT_CONTINUE_SEARCH` |
| `CSHORT4H_S2_C14_RETEST_B35_IBS45_BB16` | CRYPTO_50_4H_SHORT | **65.0%**/0.78 (489) | **67.9%**/0.73/36.1% (271) | 28.4% (74) | 0/9 | 0.56 | 69.3% (114/114d/9m) | `REJECT_CONTINUE_SEARCH` |
| `CSHORT4H_S2_C14_RETEST_B30_IBS40_R2_15` | CRYPTO_50_4H_SHORT | **64.7%**/0.68 (433) | **63.0%**/0.70/21.3% (219) | 16.5% (54) | 0/9 | 0.43 | 64.2% (81/81d/8m) | `REJECT_CONTINUE_SEARCH` |
