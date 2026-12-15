# ⚛️ Antigravity 第四事業部：跨市場量化策略研究院（Quant Strategy Lab · v3.3）

> **獨立隔離聲明**：本研究院與第二事業部（`alpha-stock-warroom`）及第三事業部（`crypto-alpha-warroom`）**100% 物理與邏輯隔離**。所有策略研發與 `$0` 無實金前向試營運沙盒均不共用資金、不共用腳本、絕不干擾既有操盤室運作。

- **即時戰情儀表板（GitHub Pages）**：https://howardkung.github.io/quant-strategy-lab/
- **最新完整回測總表**：[`results/BASELINE_REPORT.md`](results/BASELINE_REPORT.md)
- **PRO 毒舌稽核終審報告**：[`results/PRO_AUDIT_REPORT.md`](results/PRO_AUDIT_REPORT.md)
- **\$0 前向試營運沙盒帳本**：[`forward_sandbox/ledger.json`](forward_sandbox/ledger.json)

---

## 🏆 首檔通過 PRO 毒舌終審進入 `$0` 前向試營運沙盒之策略

| 策略代號 | 市場 | PRO 終審判決 | 7年 Ex-Ante 5檔 (WR/PF/LowMTM) | Core-14 主流老幣 (WR/2xPF) | 盲測 2026 OOS | 畢業雙重鎖 |
| :--- | :---: | :---: | :---: | :---: | :---: | :--- |
| **`CRYPTO50_G6_B50_R22_A10_LIM06_S5`** | 加密現貨 1D | **✅ `APPROVE_FOR_PROBATION`**（僅限 `$0` 無實金沙盒） | **73.96% / 2.66 / 8.65%** (n=96, 75獨立日/32月, 7年0虧損年) | **79.4% / 2.44** (n=63, LowMTM 7.7%) | **100.0% (10/10)** (`p=0.00098`) | 執行 ≥ 30 天 **且** 累積 ≥ 15 筆（≥10 獨立日） |

---

## 🛡️ Engine v3.3 終極 14 關反作弊鐵律（純現貨 0x 槓桿 · $0 免費公開資料）

1. **寬池覆蓋**：台股 50 檔 / 美股 50 檔 / 加密現貨 50 檔（1D & 4H），有效載入須 ≥ 35 檔。
2. **不連續 3 年主驗證 (`2021 / 2023 / 2025`)**：Raw `n ≥ 60`、`WR ≥ 70.0%`、`PF ≥ 1.60`、`Exp > 0`。
3. **防凹單盈虧比鐵律**：`Payoff Ratio ≥ 0.55`，永久廢除 `min_signal_exit_gain_pct`。
4. **真 Ex-Ante 5 檔掛單組合 + 單日上限 2 筆 + 盤中最低價 Intraday-Low MTM MDD**：盤前固定排序、未成交不遞補、無同日資金重複使用；3 年 `n ≥ 40`、`WR ≥ 68.0%`、`PF ≥ 1.60`、`Intraday MTM MDD ≤ 15.0%`。
5. **2x 嚴苛滑價壓力測試**：台股 1.0% / 美股 0.4% / 加密 0.6%，須 `PF ≥ 1.25` 且 `Exp > 0`。
6. **2022 純升息大熊市壓測**：Ex-Ante Intraday-Low MTM MDD `≤ 12.0%`。
7. **隨機進場基準（Monkey Baseline）**：訊號超額勝率須 `≥ +5.0%`。
8. **逐年零漏洞檢核**：`2021 / 2023 / 2025` **每一年皆須 `n ≥ 8`、`WR ≥ 60%`、`PF ≥ 1.15`、`Exp > 0`**（≥2 年 ≥68%）。
9. **2024 防跳年橋接切片**：`n ≥ 8`、`WR ≥ 58.0%`、`PF ≥ 1.15`、`Exp > 0`。
10. **全歷史長週期（2017–2026 / 2020–2026）**：`n ≥ 100`、`WR ≥ 67.0%`、`PF ≥ 1.50`、Intraday MTM MDD `≤ 18.0%`。
11. **Ex-Ante 2026 OOS 反群聚樣本鎖**：實盤 5 檔須 `≥ 20 筆`、`≥ 10 獨立日`、`≥ 3 個月`（否則鎖定 `PENDING_OOS_SAMPLE` 或交 PRO 獨立審計）。
12. **真 Ex-Ante 3×3 活躍雙參數 2D 九宮格高原**：禁止死參數空轉，須 `≥ 7/9` 格達 `WR ≥ 68%` 且 `PF ≥ 1.60`。
13. **Crypto Core-14 主流老幣反倖存者閘門**：剔除 PAXG 後 14 檔主流幣於 3yr 與 Full 皆須 2x 滑價 `PF ≥ 1.30`。
14. **確定性 SHA-256 交易集合去重** ＋ **額度安全閘門**（5h 保留 ≥ 5%、週保留 ≥ 10%；Python 回測與每日沙盒追蹤皆消耗 0% AI 額度）。

---

## 👥 第四事業部專職編制（5 人獨立團隊）
- `quant_alpha_architect`（FLASH）— 跨市場策略架構師
- `cross_market_data_engineer`（0-額度 Python + FLASH）— 免費公開資料與防前視工程師
- `regime_microstructure_analyst`（FLASH）— 市場體制與交易微結構分析師
- `quant_devil_auditor`（PRO）— 毒舌獨立驗證官（唯一守門員，具一票否決權）
- `forward_paper_verifier`（0-額度 Python）— 30 天無實金前向沙盒追蹤官
