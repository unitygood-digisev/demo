"""PCC 補缺口抓取（步驟 2）：從 g0v 採購網鏡像 API 抓批次 01 沒涵蓋的決標公告。

用法：
  python fetch_pcc_gap.py --test              # 只跑區塊 A「旅行業＋輔導」，確認抓得到觀光署案
  python fetch_pcc_gap.py --blocks A B C      # 依序全量跑（可中斷，重跑會從快取續抓）
  python fetch_pcc_gap.py --blocks D          # 往前延伸 2020–2022（確認額度後再跑）
  python fetch_pcc_gap.py --blocks A --dry    # 只看搜尋命中數，不抓詳細公告

API 金鑰（選用）：若有歐噴資料庫帳號，設定環境變數 PCC_API_KEY；
預設以 `Authorization: Bearer <key>` 送出，可用 PCC_API_KEY_HEADER 改標頭名稱。

輸出：data/raw/pcc_batch02_{A,B,C,D}.csv、data/raw/fetch_log.md
快取：data/raw/cache/（已去除聯絡人、電話、Email、地址等欄位與自然人名稱）
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
import urllib.parse
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent
RAW = ROOT / "data" / "raw"
CACHE = RAW / "cache"
KEYWORDS = ROOT / "prompts" / "keywords.txt"
BATCH01 = RAW / "batch01_case_ids.csv"
API = "https://pcc-api.openfun.app/api"

MIN_INTERVAL = 0.5          # 每秒最多 2 次請求
MIN_AMOUNT = 400_000
TODAY = date.today()

BLOCKS = {
    # 區塊: (類別, 只取 A＋B?, 起日, 迄日)
    "A": ({1, 2, 3, 4, 5}, True, date(2023, 1, 1), TODAY),
    "B": ({6, 7, 8}, False, date(2023, 1, 1), TODAY),
    "C": ({1, 2, 3, 4, 5}, False, date(2026, 11, 18), TODAY),
    "D": ({1, 2, 3, 4, 5, 6, 7, 8}, False, date(2020, 1, 1), date(2022, 12, 31)),
}

OUT_FIELDS = [
    "區塊", "類別編號", "命中關鍵字", "機關名稱", "機關代碼", "案號", "標案名稱", "決標日期",
    "總決標金額", "決標方式", "招標方式", "投標廠商家數", "得標廠商名稱", "得標廠商統一編號",
    "標的分類", "公告類型", "是否契約變更", "是否後續擴充", "公告網址", "record_key",
]

# 快取前要刪掉的欄位（自然人與聯絡資料）
PII_KEY = re.compile(r"聯絡人|電話|傳真|電子郵件|E-?mail|地址|郵遞區號|負責人|手機", re.I)


# ---------------- 關鍵字 ----------------

def load_keywords() -> list[dict]:
    """解析 keywords.txt → [{cat, a, b, label, ab}]"""
    out, cat = [], None
    for line in KEYWORDS.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        m = re.match(r"#\s*類別\s*(\d+)", line)
        if m:
            cat = int(m.group(1)); continue
        if line.startswith("#"):
            continue
        ab = line.startswith("[A＋B]")
        body = line.replace("[A＋B]", "").strip()
        parts = [p.strip() for p in body.split("＋")]
        out.append({"cat": cat, "a": parts[0], "b": parts[1] if len(parts) > 1 else None,
                    "label": body, "ab": ab})
    return out


# ---------------- HTTP ----------------

class Api:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = "uld-pcc-fetch/1.0"
        key = os.environ.get("PCC_API_KEY")
        if key:
            hdr = os.environ.get("PCC_API_KEY_HEADER", "Authorization")
            self.s.headers[hdr] = f"Bearer {key}" if hdr.lower() == "authorization" else key
        self.last = 0.0
        self.calls = 0

    def get(self, path: str, params: dict) -> dict:
        for attempt in range(8):
            wait = MIN_INTERVAL - (time.time() - self.last)
            if wait > 0:
                time.sleep(wait)
            self.last = time.time()
            self.calls += 1
            try:
                r = self.s.get(f"{API}/{path}", params=params, timeout=60)
            except requests.RequestException as e:
                print(f"  連線錯誤 {e}，重試", file=sys.stderr)
                time.sleep(2 ** attempt); continue
            try:
                data = r.json()
            except ValueError:
                data = {}
            if r.status_code == 429 or data.get("error_code") == 429:
                backoff = min(300, 10 * 2 ** attempt)
                print(f"  429 請求太頻繁，{backoff} 秒後重試（第 {attempt + 1} 次）", file=sys.stderr)
                time.sleep(backoff); continue
            if r.status_code >= 500:
                time.sleep(2 ** attempt); continue
            r.raise_for_status()
            return data
        raise SystemExit("PCC API 持續回應 429／錯誤，已停止。重跑會從快取續抓。"
                         "若需穩定存取，請申請歐噴資料庫帳號並設定 PCC_API_KEY。")


def cache_path(kind: str, *parts: str) -> Path:
    name = "_".join(urllib.parse.quote(p, safe="") for p in parts)
    return CACHE / kind / f"{name}.json"


def cached(kind: str, parts: tuple, fetch):
    p = cache_path(kind, *parts)
    if p.exists():
        return json.loads(p.read_text(encoding="utf-8"))
    data = fetch()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return data


# ---------------- 搜尋 ----------------

def search_all(api: Api, query: str) -> list[dict]:
    """依標題搜尋，取所有頁。"""
    records, page = [], 1
    while True:
        data = cached("search", (query, str(page)),
                      lambda: api.get("searchbytitle", {"query": query, "page": page}))
        records.extend(data.get("records", []))
        total_pages = int(data.get("total_pages") or 1)
        if page >= total_pages:
            break
        page += 1
    return records


def rec_date(rec: dict) -> date | None:
    d = str(rec.get("date") or "")
    if re.fullmatch(r"\d{8}", d):
        return date(int(d[:4]), int(d[4:6]), int(d[6:]))
    return None


def rec_type(rec: dict) -> str:
    return (rec.get("brief") or {}).get("type", "") or ""


def rec_title(rec: dict) -> str:
    return (rec.get("brief") or {}).get("title", "") or ""


def is_award(rec: dict) -> bool:
    t = rec_type(rec)
    return "決標" in t and "無法決標" not in t


# ---------------- 詳細公告 ----------------

def sanitize(detail: dict) -> dict:
    """刪除聯絡資料欄位；自然人得標／投標廠商名稱改為「個人」。"""
    out = {k: v for k, v in detail.items() if not PII_KEY.search(k)}
    # 依廠商代碼判斷自然人（非 8 碼數字統編）
    for k, v in list(out.items()):
        m = re.match(r"(.*廠商\d*):(廠商代碼|得標廠商統編|統一編號)$", k)
        if m and not is_tax_id(v):
            prefix = m.group(1)
            for k2 in list(out):
                if k2.startswith(prefix + ":") and re.search(r"名稱|得標廠商$", k2):
                    out[k2] = "個人"
            out[k] = ""
    return out


def is_tax_id(v) -> bool:
    return bool(re.fullmatch(r"\d{8}", str(v or "").strip()))


def fetch_tender(api: Api, unit_id: str, job_number: str) -> dict:
    def go():
        data = api.get("tender", {"unit_id": unit_id, "job_number": job_number})
        for r in data.get("records", []):
            if isinstance(r.get("detail"), dict):
                r["detail"] = sanitize(r["detail"])
        return data
    return cached("tender", (unit_id, job_number), go)


def field(detail: dict, *suffixes: str) -> str:
    """依欄位名稱結尾找值（g0v 欄位名稱形如「決標資料:總決標金額」）。"""
    for suf in suffixes:
        for k, v in detail.items():
            if k == suf or k.endswith(":" + suf):
                if v not in (None, ""):
                    return str(v).strip()
    return ""


def to_int(s: str) -> int | None:
    digits = re.sub(r"[^\d]", "", s.split("元")[0]) if s else ""
    return int(digits) if digits else None


def roc_to_iso(s: str) -> str:
    m = re.search(r"(\d{2,3})/(\d{1,2})/(\d{1,2})", s or "")
    if not m:
        return ""
    return f"{int(m.group(1)) + 1911:04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"


def winners(detail: dict) -> list[tuple[str, str]]:
    """回傳 [(名稱, 統編)]；先找投標廠商區塊中「是否得標=是」，再退回決標品項的得標廠商。"""
    found: dict[str, tuple[str, str]] = {}
    groups = defaultdict(dict)
    for k, v in detail.items():
        m = re.match(r"(投標廠商:投標廠商\d+):(.+)$", k)
        if m:
            groups[m.group(1)][m.group(2)] = v
    for g in groups.values():
        if str(g.get("是否得標", "")).strip() == "是":
            name, tid = g.get("廠商名稱", ""), g.get("廠商代碼", "")
            name = name if is_tax_id(tid) else "個人"
            found[tid or name] = (name, tid if is_tax_id(tid) else "")
    if not found:
        for k, v in detail.items():
            m = re.match(r"(決標品項:.*得標廠商\d+):得標廠商$", k)
            if m:
                tid = detail.get(m.group(1) + ":得標廠商統編", "") or detail.get(m.group(1) + ":廠商代碼", "")
                name = v if is_tax_id(tid) else "個人"
                found[tid or f"{name}{len(found)}"] = (name, tid if is_tax_id(tid) else "")
    return list(found.values()) or [("", "")]


def official_url(rec: dict) -> str:
    for k in ("url", "pcc_url", "tender_url"):
        v = rec.get(k) or ""
        if "pcc.gov.tw" in v:
            return v
    d = rec.get("detail") or {}
    for v in d.values():
        if isinstance(v, str) and "pcc.gov.tw" in v and v.startswith("http"):
            return v
    return ""


# ---------------- 去重 ----------------

def serial(filename: str) -> str:
    """公告檔名 BDM-1-70206279 → 公告序號 70206279。"""
    m = re.search(r"(\d+)$", (filename or "").replace(".xml", ""))
    return m.group(1) if m else ""


def load_batch01() -> set[str]:
    """回傳批次01 已收錄的鍵：公告序號（主資料表官方網址中的 fn 或 pk），以及 案號|決標日期（若有）。"""
    if not BATCH01.exists():
        print(f"⚠ 找不到 {BATCH01}，不做批次01 去重", file=sys.stderr)
        return set()
    keys = set()
    with open(BATCH01, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            if s := (r.get("公告序號") or serial(r.get("公告檔名", ""))).strip():
                keys.add(f"SN:{s}")
            case = (r.get("案號") or "").strip()
            if case:
                d = (r.get("決標日期") or "").strip()
                d = roc_to_iso(d) if "/" in d and len(d.split("/")[0]) <= 3 else d.replace("/", "-")
                keys.add(f"{case}|{d}")
    return keys


# ---------------- 主流程 ----------------

def run_block(api: Api, block: str, kws: list[dict], batch01: set[str], seen: set[str],
              log: dict, only: str | None = None, dry: bool = False) -> list[dict]:
    cats, ab_only, d0, d1 = BLOCKS[block]
    targets = [k for k in kws if k["cat"] in cats and (k["ab"] or not ab_only)]
    if only:
        targets = [k for k in targets if k["label"] == only]
    rows: list[dict] = []
    stats = log.setdefault(block, {"kw": {}, "pre": 0, "dup01": 0, "dup_run": 0, "filtered": Counter()})

    for kw in targets:
        print(f"[{block}] 類別{kw['cat']} {kw['label']}", flush=True)
        recs = search_all(api, kw["a"])
        # 標題含 B、日期在區間、是決標公告
        hits = [r for r in recs if is_award(r)
                and (kw["b"] is None or kw["b"] in rec_title(r))
                and (d := rec_date(r)) and d0 <= d <= d1]
        # 同一案多則公告 → 只留最新一則
        latest: dict[tuple, dict] = {}
        for r in hits:
            key = (r.get("unit_id"), r.get("job_number"))
            if key not in latest or (r.get("date"), r.get("filename", "")) > (latest[key].get("date"), latest[key].get("filename", "")):
                latest[key] = r
        stats["kw"][kw["label"]] = len(latest)
        print(f"   搜尋 {len(recs)} 筆 → 區間內決標公告 {len(latest)} 案", flush=True)
        if dry:
            continue

        for (unit_id, job), r in latest.items():
            stats["pre"] += 1
            tender = fetch_tender(api, unit_id, job)
            # 在詳細資料中取同一則公告（filename 相同），否則取最新的決標公告
            cands = [t for t in tender.get("records", []) if is_award(t)]
            t = next((c for c in cands if c.get("filename") == r.get("filename")), None) \
                or max(cands, key=lambda c: (c.get("date"), c.get("filename", "")), default=r)
            det = t.get("detail") or {}

            category = field(det, "標的分類")
            amount = to_int(field(det, "總決標金額"))
            if category and "勞務" not in category:
                stats["filtered"]["非勞務"] += 1; continue
            if amount is not None and amount < MIN_AMOUNT:
                stats["filtered"]["金額未達40萬"] += 1; continue
            award_date = roc_to_iso(field(det, "決標日期")) or (rec_date(t) or rec_date(r)).isoformat()
            rkey = f"{job}|{award_date}"
            ttype0 = rec_type(t)
            is_change = "更正" in ttype0 or "變更" in ttype0
            same_tender = {f"SN:{serial(c.get('filename', ''))}" for c in cands}
            # 同一則公告已收錄 → 剔除；同案其他決標公告已收錄、這則又不是更正或變更 → 也剔除
            if rkey in batch01 or f"SN:{serial(t.get('filename', ''))}" in batch01 \
                    or (not is_change and same_tender & batch01):
                stats["dup01"] += 1; continue
            if rkey in seen:
                stats["dup_run"] += 1; continue
            seen.add(rkey)

            ttype = rec_type(t)
            title = field(det, "標案名稱") or rec_title(t)
            change = ("更正" in ttype or "變更" in ttype or "契約變更" in title
                      or "變更" in field(det, "是否為變更", "契約變更"))
            extension = "後續擴充" in title or "是" == field(det, "是否屬後續擴充")
            for name, tid in winners(det):
                rows.append({
                    "區塊": block, "類別編號": kw["cat"], "命中關鍵字": kw["label"],
                    "機關名稱": field(det, "機關名稱") or t.get("unit_name", ""),
                    "機關代碼": field(det, "機關代碼") or unit_id,
                    "案號": job, "標案名稱": title, "決標日期": award_date,
                    "總決標金額": amount if amount is not None else "",
                    "決標方式": field(det, "決標方式"), "招標方式": field(det, "招標方式"),
                    "投標廠商家數": field(det, "投標廠商家數"),
                    "得標廠商名稱": name, "得標廠商統一編號": tid,
                    "標的分類": category, "公告類型": ttype,
                    "是否契約變更": int(bool(change)), "是否後續擴充": int(bool(extension)),
                    "公告網址": official_url(t) or official_url(r), "record_key": rkey,
                })
    return rows


def write_csv(path: Path, rows: list[dict]):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=OUT_FIELDS)
        w.writeheader(); w.writerows(rows)


def write_log(log: dict, api: Api, blocks: list[str], counts: dict):
    lines = ["# PCC 補缺口抓取紀錄（批次 02）", "",
             f"- 執行日期：{TODAY.isoformat()}",
             "- 來源：政府電子採購網決標公告，經 g0v 採購網鏡像 API（https://pcc-api.openfun.app）擷取",
             "- 篩選：標的分類含「勞務」；總決標金額 ≥ 400,000 元；同一案多則公告只留最新一則；"
             "公告序號（或案號＋決標日期）已在 batch01_case_ids.csv 者剔除",
             "- 自然人得標者名稱記「個人」、統編留空；聯絡人、電話、Email、地址欄位不保存",
             f"- API 請求次數（不含快取）：{api.calls}", ""]
    for b in blocks:
        s = log.get(b)
        if not s:
            continue
        cats, ab, d0, d1 = BLOCKS[b]
        lines += [f"## 區塊 {b}（類別 {min(cats)}–{max(cats)}{'，僅 A＋B' if ab else ''}；{d0}～{d1}）", "",
                  "| 關鍵字 | 區間內決標案數 |", "|---|---|"]
        lines += [f"| {k} | {n} |" for k, n in s["kw"].items()]
        lines += ["", f"- 進入篩選的案數（各關鍵字合計，含重複）：{s['pre']}",
                  f"- 篩除：{dict(s['filtered']) or '無'}",
                  f"- 與批次01 重複剔除：{s['dup01']}",
                  f"- 本次各關鍵字／區塊間重複剔除：{s['dup_run']}",
                  f"- 輸出列數（多家得標每家一列）：{counts.get(b, 0)}", ""]
    (RAW / "fetch_log.md").write_text("\n".join(lines), encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--blocks", nargs="+", default=["A", "B", "C"], choices=list(BLOCKS))
    ap.add_argument("--test", action="store_true", help="只跑區塊 A 的「旅行業＋輔導」")
    ap.add_argument("--dry", action="store_true", help="只統計搜尋命中數")
    args = ap.parse_args()

    kws = load_keywords()
    api = Api()
    batch01 = load_batch01()
    seen: set[str] = set()
    log: dict = {}
    counts = {}

    if args.test:
        rows = run_block(api, "A", kws, batch01, seen, log, only="旅行業＋輔導")
        target = [r for r in rows if "旅行業永續發展輔導" in r["標案名稱"]]
        for r in rows:
            print(f"  {r['決標日期']} {r['機關名稱']}｜{r['標案名稱']}｜{r['總決標金額']}｜{r['得標廠商名稱']}")
        print("\n✔ 抓到「旅行業永續發展輔導」" if target else
              "\n✘ 沒抓到「旅行業永續發展輔導」，請檢查（可能已在批次01 去重，見 fetch_log.md）")
        write_csv(RAW / "pcc_batch02_test.csv", rows)
        write_log(log, api, ["A"], {"A": len(rows)})
        return

    for b in args.blocks:  # 依 A→B→C 順序，前面區塊收錄過的案不重複
        rows = run_block(api, b, kws, batch01, seen, log, dry=args.dry)
        counts[b] = len(rows)
        if not args.dry:
            write_csv(RAW / f"pcc_batch02_{b}.csv", rows)
            print(f"→ pcc_batch02_{b}.csv：{len(rows)} 列")
    write_log(log, api, args.blocks, counts)
    print("→ fetch_log.md")


if __name__ == "__main__":
    main()
