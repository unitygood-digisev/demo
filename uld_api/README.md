# uld_api：優樂地 API 額度執行專案（2026-12）

對應「優樂地 API 額度執行提示詞包」步驟 1–2，以及後續步驟要用的提示詞檔。

## 目錄
| 路徑 | 用途 |
|---|---|
| `common.py` | `call_claude()`：system 開啟 prompt caching，每次呼叫寫入 `logs/cost_log.csv` |
| `cost_report.py` | 依任務與模型彙總 token 與花費，顯示距離預算還剩多少（`--recompute` 依新單價重算） |
| `fetch_pcc_gap.py` | 步驟 2：PCC 補缺口抓取（區塊 A/B/C/D），可中斷續抓 |
| `pcc_rules.py` | 5.1 對照表比對、從備註抽採購欄位（不呼叫模型） |
| `batch_util.py` | Batch API 送出／等待／取回，可續接不重送，用量記入 cost_log |
| `classify_batch.py` | 步驟 3-1：pilot → full → retry → build（四張表、摘要、抽檢名單） |
| `reclassify_batch01.py` | 步驟 3-2：批次01 重分類，輸出 batch01_updates.csv |
| `prompts/schema_v2.1.json` | 四張表欄位順序（暫定，請依主指示第 4 節核對） |
| `prompts/pricing.json` | 每百萬 token 單價，**請到 Console 填入**（目前為 0） |
| `prompts/keywords.txt` | 八個類別的抓取關鍵字 |
| `prompts/system_pcc_v2.1.txt` | 主提示詞（分類用 system） |
| `prompts/system_review.txt` | 步驟 4 複核（已附主提示詞全文） |
| `prompts/system_extract.txt` | 步驟 6 報告書抽取（已附第 5、7、8 節） |
| `prompts/system_b9.txt` | 步驟 8 投標評估 |
| `data/`、`logs/` | 資料與紀錄，不進 git |

## 執行
```bash
pip install anthropic requests
ant auth login   # 或 export ANTHROPIC_API_KEY=...
python common.py                 # 10 token 測試呼叫，確認 cost_log.csv 有寫入
python cost_report.py
python fetch_pcc_gap.py --test   # 先確認抓得到「旅行業永續發展輔導」
python fetch_pcc_gap.py --blocks A B C
```
