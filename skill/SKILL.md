---
name: sourcedraft
description: 溯稿 SourceDraft — 永續報告書（ESG／GRI）章節初稿、次稿、全書合併與客戶補件清單的產線。使用者要求「起草／產出永續報告書章節初稿或次稿」「依往年完稿與資料蒐集表（自收表）寫章節」「產出客戶補件清單」「合併全書」「建立專案索引」，或提到溯稿、SourceDraft 時使用。由 Claude 擔任模型完成抽取與起草，計算、檢核、命名與 Word／Excel 輸出一律交給本技能的程式執行。
---

# 溯稿 SourceDraft（對話版）

顧問的永續報告書初稿產線：**AI 負責整理和起草，人只負責審校和補件。**
本技能與公司伺服器上的溯稿是同一套程式碼。差別只在模型步驟：伺服器版呼叫 API，對話版由你（Claude）依同一份提示詞作答，
其餘全部由程式執行，所以算出的數字、檢核結果、檔名與 Word／Excel 格式都一樣。

## 不可違反的規則

1. **數字只能來自輸入檔。** 不推測、不補齊、不用常識或外部資料填數字；缺的就標缺口。
2. **你不自己算數字。** 加總、平均、比例、年增率一律在 Step 1 JSON 中寫成算式，由程式以 ROUND_HALF_UP 計算；
   起草時只能使用事實表裡的數值與計算結果。
3. **不改寫提示詞、不刪減規則。** Step 1、Step 2、補件清單的規則全在程式產生的 `*_system.md` 中，要完整讀完再作答。
4. **檢核有錯誤就不能交付。** `manual check` 回報錯誤時修改初稿再檢核；不得為了通過檢核而改動數字或刪除缺口標記，
   程式判斷有誤時要向使用者說明，不可自行略過。
5. **檔名由程式決定**（客戶_年度_文件類型_版本_日期，版本只增不減），不要自己改名。
6. **客戶資料只在這次對話中使用**，不放到其他地方，也不寫進任何公開位置。

## 開始之前

```bash
python /path/to/sourcedraft/scripts/check_env.py      # 檢查 python-docx、openpyxl、pdfplumber
```

以下以 `SD` 代表 `python <技能資料夾>/scripts/sd.py`。技能資料夾通常在 `/mnt/skills/user/sourcedraft`；
若使用者是把 zip 直接上傳到對話，先解壓（例如 `/home/claude/sourcedraft`）再使用。
用 `SD demo --out /tmp/demo` 可離線跑內建範例，確認環境正常（應顯示錯誤 0）。

輸入檔放在對話上傳區（通常是 `/mnt/user-data/uploads`）。輸出完成後複製到 `/mnt/user-data/outputs` 讓使用者下載；
若對話有 Google Drive 連接器且可上傳檔案，可依使用者指示上傳到指定資料夾。

## 流程 A：章節初稿／次稿（每章跑一次）

需要：往年完稿的該章節（docx/pdf/md/txt）、當年資料蒐集表（docx/xlsx/pdf/md/txt）、補充要求（選填）、
寫作範本（選填，他院報告書，只學架構與語氣，**不得引用其數字、目標、名稱**）。

1. **讀入與準備**
   ```bash
   SD manual prepare --past 往年CH5.docx --survey 資蒐表CH5.docx [--reference 範本.docx] \
      [--instructions "補充要求" | --instructions-file 要求.md] \
      --client 東華醫院 --year 2025 --chapter CH5永續職場次稿 --mode internal --work work/CH5
   ```
   `--mode`：internal（顧問版，含查證備忘附錄）、client（客戶版）、both。預設先做 internal。
2. **Step 1 抽取（由你作答）**：完整讀 `work/CH5/step1_system.md`（規則）與 `work/CH5/step1_user.md`（輸入），
   輸出一個符合 `step1_schema.json` 的 JSON，存成 `work/CH5/step1.json`。
   - 所有欄位都要有；沒有內容的字串填 `""`；`value` 必須是數字，不可帶千分位或單位。
   - 用 Python `json.dump(..., ensure_ascii=False)` 寫檔，避免跳脫錯誤。檔案很長時可分段組好再一次寫出。
3. **程式驗算**：`SD manual facts work/CH5`。格式不符會列出錯誤位置，修正 `step1.json` 後重跑。
   成功後會產生 `fact_sheet.md`（已驗算事實表）與 `step2_system_<mode>.md`。看一下「無法計算」與檢核旗標，
   若是你在 Step 1 寫錯算式或欄位，回去修 `step1.json` 再跑一次。
4. **Step 2 起草（由你作答）**：以 `step2_system_<mode>.md` 為系統指示、`step2_user_<mode>.md` 為使用者訊息，
   寫出完整章節初稿（Markdown），存成 `work/CH5/draft_<mode>.md`。直接輸出初稿本文，不加前言或說明。
5. **Step 3 檢核**：`SD manual check work/CH5`。有 ❌ 錯誤就修改 `draft_<mode>.md` 後重跑，直到錯誤為 0；
   警示要逐項看過，能修就修，不能修的在回報中說明。
6. **輸出**：`SD manual finish work/CH5 --out output`
   產出（與伺服器版 `draft` 指令相同）：`客戶_年度_初稿<章>_<mode>_V<n>_<日期>.docx／.md`、`_自動檢核報告.md`、`_事實表.md／.json`。

多章時每章用不同的 `--work` 資料夾，依序跑完。

## 流程 B：全書合併

```bash
SD book output/…CH1….md output/…CH2….md … --cover 審閱說明.md --client 東華醫院 --year 2025 --stage 次稿 --out final
```
依章節順序列出各章的 internal md。`--cover` 選填，是放在最前面的審閱說明
（一般包含：版本說明、各章檢核統計、需顧問優先處理的事項）。

## 流程 C：客戶補件清單

由各章 **internal** 初稿的附錄產出客戶版清單（Word）與內部追蹤表（Excel）。

1. `SD manual checklist-prepare --chapter CH3=…CH3….md CH4=…CH4….md --dept "CH3=總務室" "CH4=醫療部、護理部" --client 東華醫院 --year 2025 --work work/checklist`
2. 完整讀 `checklist_system.md` 與 `checklist_user.md`，輸出符合 `checklist_schema.json` 的 JSON，存成 `work/checklist/checklist_answer.json`。
   每一列附錄 ID 都必須恰好出現一次：在某個補件項目的 `source_ids` 裡，或在 `consultant_only` 中說明理由。
3. `SD manual checklist-finish work/checklist --stage 次稿 --due 2027/1/5 --out output`
   有 ❌（漏列、重複、客戶版出現內部用語）就修正 `checklist_answer.json` 後重跑。

## 流程 D：專案索引與找輸入檔

`SD catalog build 檔案清單.json --roots 根資料夾.json --out catalog.csv`、
`SD catalog suggest catalog.csv --client 東華醫院 --year 2026`。
檔案清單 JSON 可用 Drive 連接器的搜尋結果（files 陣列：id、title、mimeType、parentId、modifiedTime、url）。

## 其他指令

- `SD verify 初稿.md --sources 輸入檔… [--facts 事實表.json] [--mode internal]`：對任何既有稿件單獨跑 Step 3。
- `SD prompt …`：只輸出提示詞（給其他平台使用）。
- `SD draft …`、`SD checklist …`：伺服器版（需 API 金鑰），對話中不要使用。

細節見 `references/workflow.md`（每步驟會遇到的狀況與處理方式）。

## 回報給使用者

每章回報：Step 1 筆數（數值／計算／缺口／旗標）、Step 3 錯誤與警示數、輸出檔名。
說明哪些是你作答的部分（抽取與起草）、哪些由程式計算與檢核；有未解決的警示要列出。
