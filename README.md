# 🧪 Antigravity 第四事業部：跨市場量化策略研究院（Quant Strategy Lab）

> **創部日期**：2026-12-14（Asia/Taipei）  
> **隸屬**：Antigravity 四事業部集團總部（直屬大 Boss 與 AI 總管 Antigravity）  
> **隔離紅線**：**100% 獨立研發隔離區** — 與「第二事業部（`alpha-stock-warroom`）」及「第三事業部（`crypto-alpha-warroom`）」完全分帳、分倉、分排程，絕不混用！

---

## 一、 創部憲章（Boss Approved Charter）

1. **研究標的範圍**：台股（日線短波段 3~15 天）、美股（日線短波段 3~15 天）、加密貨幣（日線 ＋ 4H 結構）。
2. **交易方向與風險紅線**：**純現貨做多為主、零槓桿（0x Leverage）**，嚴守 `$0` 零付費資料源與集團本金安全最高鐵律。
3. **「真 70% 高勝率」六大驗收關卡（缺一不可）**：
   - ✅ **勝率門檻**：樣本外（Out-of-Sample, OOS）勝率目標 `≥ 70%`。
   - ✅ **正期望值與獲利因子**：`Profit Factor ≥ 1.6` 且單筆扣費後 `Expectancy > 0`（嚴禁靠凹單、不設停損刷出假勝率）。
   - ✅ **強制硬停損 ＋ 時間停損**：每一筆交易都有明確失效價與最長持有週期。
   - ✅ **零未來函數（Zero Look-Ahead Bias）**：訊號嚴格使用已收完之 K 棒，一律於次根 K 棒開盤價（`t+1 open`）進場；同根 K 棒若同時觸及停損與停利，一律保守判停損。
   - ✅ **真實摩擦成本全扣**：台股個股 `0.635%`（ETF `0.435%`）、美股 `0.15%`、加密現貨 `0.25%`。
   - ✅ **反過擬合審查**：必過 Walk-Forward（IS 65% vs OOS 35%）、參數高原（±15% 擾動不崩盤）與足夠統計樣本數檢定。
4. **單向智庫隔離機制**：任何策略未通過 `quant_devil_auditor` 終審與獨立前向紙上驗證沙盒（`forward_sandbox/ledger.json`）畢業前，嚴禁影響二部與三部現有操盤規則。

---

## 二、 第四事業部 5 人編制

| 代號 | 職稱 | 腦力分級 | 核心職責 |
| :--- | :--- | :--- | :--- |
| `quant_alpha_architect` | **量化策略架構師** | ⚡ `FLASH` | 設計純現貨做多、無模糊空間的可編碼高勝率策略假說 |
| `cross_market_data_engineer` | **跨市場數據與回測工程師** | 🤖 `0-額度 Python` ＋ ⚡ `FLASH` | 維護免費公開歷史資料管線與無未來函數回測引擎 |
| `regime_microstructure_analyst` | **市場體制與濾網分析師** | ⚡ `FLASH` | 建立大盤／VIX／BTC 體制濾網，砍掉低勝率爛盤雜訊 |
| `quant_devil_auditor` | **量化毒舌驗證官（過擬合處刑官）** | 🧠 `PRO` 頂配 | 四部唯一 PRO 守門員：獵殺未來函數、過擬合與凹單陷阱 |
| `forward_paper_verifier` | **前向紙上驗證官** | 🤖 `0-額度自動` | 維護獨立前向紙上驗證沙盒，比對回測 vs 實戰勝率落差 |

---

## 三、 0-額度一鍵執行回測

```bash
python3 scripts/backtest_engine.py
```

- 純 Python 標準庫（零外部套件依賴），自動從 Yahoo Finance 與 Binance Vision 抓取真實歷史行情並產出：
  - `results/backtest_summary.json`
  - `results/BASELINE_REPORT.md`
