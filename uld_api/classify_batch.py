"""步驟 3-1：用 Message Batches API 分類 data/raw/pcc_batch02_*.csv。

用法：
  python classify_batch.py pilot            # 先送 30 筆，結果存 data/out/pilot.jsonl 並印出統計
  python classify_batch.py full             # 確認後送全量（不含 pilot 已分類的筆數）
  python classify_batch.py retry            # 解析失敗者重送一次
  python classify_batch.py build            # 合併結果、產出四張表、摘要與抽檢名單

需要的輸入（build 時）：
  data/raw/max_ids.csv              各序列目前最大 ID，一欄 id，例如 P-PCC-2025-0123、O-000456、F-000789
  data/raw/organizations_existing.csv  既有組織表（至少含 組織ID、統一編號、機關代碼）
  data/raw/moi_town_codes.csv       內政部鄉鎮代碼表（含 縣市名稱、鄉鎮市區名稱、代碼）
  data/raw/batch01_projects.csv     批次01 專案列（契約變更併入原案時比對案名）
欄位順序設定在 prompts/schema_v2.1.json，請依主指示第 4 節核對。
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import re
import sys
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

import batch_util as bu
from common import ROOT, parse_json_output
from pcc_rules import decide_mode

RAW = ROOT / "data" / "raw"
OUT = ROOT / "data" / "out"
SYSTEM = (ROOT / "prompts" / "system_pcc_v2.1.txt").read_text(encoding="utf-8")
SCHEMA = json.loads((ROOT / "prompts" / "schema_v2.1.json").read_text(encoding="utf-8"))
MODEL = "claude-sonnet-5-5"
MAX_TOKENS = 1200
EFFORT = "low"     # 規則明確的分類任務；pilot 若出現 max_tokens 截斷或品質不足再調高
TASK = "step3_classify"
RESULTS = OUT / "classify_results.jsonl"   # 所有已取回的結果（pilot、full、retry 累積）


# ---------- 輸入 ----------

def load_records() -> dict[str, dict]:
    """讀 pcc_batch02_*.csv，同一 record_key 的多家得標廠商合成一筆。"""
    recs: dict[str, dict] = {}
    for p in sorted(RAW.glob("pcc_batch02_[ABCD].csv")):
        with open(p, encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                k = r["record_key"]
                if k not in recs:
                    recs[k] = {key: r[key] for key in r if key not in ("得標廠商名稱", "得標廠商統一編號")}
                    recs[k]["得標廠商"] = []
                recs[k]["得標廠商"].append({"名稱": r["得標廠商名稱"], "統一編號": r["得標廠商統一編號"]})
    return recs


def custom_id(i: int) -> str:
    return f"r{i:06d}"   # custom_id 只能用英數，record_key 含中文時不能直接用


def user_content(rec: dict) -> str:
    return json.dumps(rec, ensure_ascii=False)


def already_done() -> set[str]:
    return {r["record_key"] for r in bu.read_jsonl(RESULTS) if r.get("parsed") is not None}


def send(tag: str, keys: list[str], recs: dict[str, dict]):
    id_map = {custom_id(i): k for i, k in enumerate(keys)}
    reqs = [bu.build_request(cid, MODEL, SYSTEM, user_content(recs[k]), MAX_TOKENS, EFFORT)
            for cid, k in id_map.items()]
    bu.submit(tag, reqs, meta={"id_map": id_map})
    results = bu.collect(tag, TASK)
    rows = []
    for cid, k in id_map.items():
        res = results.get(cid, {"ok": False, "text": "", "stop_reason": "missing", "error": "無結果"})
        parsed, err = None, res["error"]
        if res["text"]:
            try:
                parsed = parse_json_output(res["text"])
                if parsed.get("record_key") != k:
                    parsed["record_key"] = k   # 以送出時的 key 為準
            except (ValueError, AttributeError) as e:
                err = f"JSON 解析失敗：{e}"
        if res["stop_reason"] == "max_tokens":
            parsed, err = None, "輸出被 max_tokens 截斷"
        rows.append({"record_key": k, "batch": tag, "parsed": parsed, "error": err,
                     "stop_reason": res["stop_reason"]})
    # 累積寫入：同 key 以最新的成功結果為準
    old = {r["record_key"]: r for r in bu.read_jsonl(RESULTS)}
    for r in rows:
        if r["parsed"] is not None or r["record_key"] not in old or old[r["record_key"]]["parsed"] is None:
            old[r["record_key"]] = r
    bu.write_jsonl(RESULTS, old.values())
    return rows


def print_stats(rows: list[dict]):
    ok = [r["parsed"] for r in rows if r["parsed"]]
    print(f"\n共 {len(rows)} 筆；JSON 解析失敗或截斷 {len(rows) - len(ok)} 筆")
    inc = [p for p in ok if p.get("include")]
    exc = [p for p in ok if not p.get("include")]
    print("信心等級：", dict(Counter(p.get("confidence") for p in inc)))
    print("模式：", dict(Counter(p.get("mode") for p in inc)))
    print("排除原因：", dict(Counter((p.get("exclude_reason") or "")[:30] for p in exc)))
    print("契約變更：", sum(1 for p in ok if p.get("is_contract_change")))
    # 模型判定的模式與程式依對照表判定的差異
    diff = [p for p in inc if (d := decide_mode(p.get("project_name", ""))) and d["mode"] and d["mode"] != p.get("mode")]
    print(f"模型模式與對照表不一致：{len(diff)} 筆")
    for p in diff[:10]:
        print("  ", p["record_key"], p.get("project_name"), p.get("mode"), "≠ 對照表", decide_mode(p["project_name"])["mode"])


def cmd_pilot(args):
    recs = load_records()
    keys = sorted(recs)
    random.Random(20261204).shuffle(keys)
    keys = keys[:args.n]
    rows = send("step3_pilot", keys, recs)
    bu.write_jsonl(OUT / "pilot.jsonl", rows)
    print_stats(rows)
    print("\n→ data/out/pilot.jsonl。確認後執行：python classify_batch.py full")


def cmd_full(args):
    recs = load_records()
    done = already_done()
    keys = [k for k in sorted(recs) if k not in done]
    print(f"待分類 {len(keys)} 筆（已完成 {len(done)} 筆不重送）")
    if not keys:
        return
    rows = send(f"step3_full_{date.today():%Y%m%d}", keys, recs)
    print_stats(rows)


def cmd_retry(args):
    recs = load_records()
    failed = [r["record_key"] for r in bu.read_jsonl(RESULTS) if r["parsed"] is None]
    print(f"重送 {len(failed)} 筆")
    if failed:
        print_stats(send(f"step3_retry_{date.today():%Y%m%d}", failed, recs))


# ---------- 產出四張表 ----------

class IdGen:
    """接續 max_ids.csv 的流水號。序列 = ID 去掉最後一段數字。"""
    def __init__(self, path: Path):
        self.max: dict[str, tuple[int, int]] = {}
        if path.exists():
            with open(path, encoding="utf-8-sig") as f:
                for r in csv.DictReader(f):
                    v = (r.get("id") or next(iter(r.values()))).strip()
                    if m := re.match(r"(.*?)(\d+)$", v):
                        prefix, num = m.group(1), m.group(2)
                        cur = self.max.get(prefix, (0, len(num)))
                        self.max[prefix] = (max(cur[0], int(num)), len(num))
        else:
            print(f"⚠ 找不到 {path}，流水號從 1 開始，請確認", file=sys.stderr)

    def next(self, prefix: str, width: int = 4) -> str:
        n, w = self.max.get(prefix, (0, width))
        self.max[prefix] = (n + 1, w)
        return f"{prefix}{n + 1:0{w}d}"


def norm_place(s: str) -> str:
    return (s or "").replace("台", "臺").strip()


def load_town_codes() -> dict[str, str]:
    p = RAW / "moi_town_codes.csv"
    codes: dict[str, str] = {}
    if not p.exists():
        print(f"⚠ 找不到 {p}，地點代碼全部列入 unmatched", file=sys.stderr)
        return codes
    with open(p, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            county = norm_place(r.get("縣市名稱", ""))
            town = norm_place(r.get("鄉鎮市區名稱", ""))
            code = (r.get("代碼") or r.get("鄉鎮市區代碼") or "").strip()
            if town:
                codes[county + town] = code
                codes.setdefault(town, code)          # 只寫鄉鎮名時
                if town in codes and codes[town] != code:
                    codes[town] = "?"                 # 同名鄉鎮（例：東區）不能只靠鄉鎮名
            elif county:
                codes[county] = code
    return codes


def load_existing_orgs() -> dict[str, str]:
    p = RAW / "organizations_existing.csv"
    idx: dict[str, str] = {}
    if not p.exists():
        print(f"⚠ 找不到 {p}，組織一律新建", file=sys.stderr)
        return idx
    with open(p, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            for col in ("統一編號", "機關代碼"):
                v = (r.get(col) or "").strip()
                if v:
                    idx[v] = r["組織ID"]
    return idx


def cmd_build(args):
    recs = load_records()
    results = {r["record_key"]: r for r in bu.read_jsonl(RESULTS)}
    parsed = {k: r["parsed"] for k, r in results.items() if r["parsed"]}
    missing = [k for k in recs if k not in parsed]
    if missing:
        print(f"⚠ 還有 {len(missing)} 筆沒有成功分類，先執行 retry；本次先略過")

    ids = IdGen(RAW / "max_ids.csv")
    towns = load_town_codes()
    org_idx = load_existing_orgs()
    batch01_names = {}
    if (RAW / "batch01_projects.csv").exists():
        with open(RAW / "batch01_projects.csv", encoding="utf-8-sig") as f:
            for r in csv.DictReader(f):
                batch01_names[r["專案名稱"].strip()] = r["專案ID"]   # 契約變更比對用

    projects, orgs, funding, porg, unmatched, changes_to_batch01 = [], {}, [], [], [], []
    by_name: dict[tuple, dict] = {}     # (機關代碼, 案名) → 專案列
    gaps = []

    def org_id(name, tax_id, agency_code, org_type, subtype, note, url=""):
        key = tax_id or agency_code or f"NAME:{name}"
        if name == "個人":
            key = "個人"
        if key in org_idx:          # 已在既有組織表或本批已建立 → 沿用，不重複輸出
            return org_idx[key]
        oid = ids.next("O-", 4)
        org_idx[key] = oid
        if oid not in orgs:
            orgs[oid] = {"組織ID": oid, "組織名稱": name, "統一編號": tax_id, "機關代碼": agency_code,
                         "組織類型": org_type, "組織子類": subtype, "規模": "未知", "所在鄉鎮代碼": "",
                         "來源網址或檔名（含頁碼）": url, "備註": note}
        return oid

    # 先處理一般公告，再處理契約變更（才能找到原案）
    ordered = sorted(parsed.items(), key=lambda kv: bool(kv[1].get("is_contract_change")))
    for k, p in ordered:
        rec = recs.get(k, {})
        if p.get("rule_gap"):
            gaps.append({"record_key": k, "案名": p.get("project_name", ""), "rule_gap": p["rule_gap"]})
        if not p.get("include"):
            continue
        agency = (p.get("buyer") or {}).get("agency_code") or rec.get("機關代碼", "")
        name = (p.get("project_name") or rec.get("標案名稱", "")).strip()
        amount = p.get("amount_twd") or rec.get("總決標金額") or ""

        if p.get("is_contract_change"):
            base = by_name.get((agency, name)) or next(
                (v for (a, n), v in by_name.items() if a == agency and rec.get("案號") and v["來源編號"].startswith(rec["案號"] + "|")), None)
            if base:
                base["備註"] = (base["備註"] + f"；併入契約變更公告 {k}，變更後金額 {amount}").strip("；")
                continue
            if name in batch01_names:
                changes_to_batch01.append({"批次01專案ID": batch01_names[name], "record_key": k,
                                           "案名": name, "變更後金額": amount, "公告網址": rec.get("公告網址", "")})
                continue
            p["note"] = ((p.get("note") or "") + "；契約變更公告，原案不在本批").strip("；")

        year = p.get("year") or int(rec.get("決標日期", "0000")[:4] or 0)
        pid = ids.next(f"P-PCC-{year}-", 4)
        codes = []
        for loc in p.get("location_names") or []:
            n = norm_place(loc)
            if n == "全國":
                codes.append("全國"); continue
            c = towns.get(n, "")
            if not c or c == "?":
                unmatched.append({"專案ID": pid, "地點名稱": loc, "原因": "同名鄉鎮，需加縣市" if c == "?" else "對不到代碼"})
            codes.append(c if c != "?" else "")
        row = {
            "專案ID": pid, "專案名稱": name, "年度": year,
            "執行鄉鎮代碼": ";".join(codes), "執行鄉鎮名稱": ";".join(p.get("location_names") or []),
            "專案模式": p.get("mode", ""), "模式子類": p.get("mode_subtype", ""),
            "議題代碼": ";".join(p.get("issues") or []),
            "產出指標": p.get("output_indicator", ""), "成果指標": p.get("outcome_indicator", ""),
            "總金額（新台幣）": amount, "資金類型": "公部門主導", "決標方式": p.get("award_method") or rec.get("決標方式", ""),
            "招標方式": p.get("tender_method") or rec.get("招標方式", ""),
            "投標家數": p.get("bidder_count") if p.get("bidder_count") is not None else rec.get("投標廠商家數", ""),
            "來源": "PCC", "來源編號": k, "來源網址或檔名": rec.get("公告網址", ""),
            "信心等級": p.get("confidence", ""),
            "備註": "；".join(x for x in [p.get("note", ""), "資料經 pcc-api.openfun.app 擷取，可依官方公告網址回查"] if x),
            "命中列": ",".join(map(str, p.get("mode_rows_hit") or [])),
        }
        projects.append(row)
        by_name[(agency, name)] = row

        b = p.get("buyer") or {}
        url = rec.get("公告網址", "")
        buyer_id = org_id(b.get("name") or rec.get("機關名稱", ""), "", agency, b.get("org_type", "政府"), "",
                          b.get("note", "") or (f"機關代碼 {agency}" if agency else ""), url)
        porg.append({"專案ID": pid, "組織ID": buyer_id, "角色": "出資", "是否在地": "", "來源": "PCC",
                     "來源網址或檔名（含頁碼）": url})
        funding.append({"事件ID": ids.next("F-", 4), "專案ID": pid, "出資組織ID": buyer_id,
                        "金額（新台幣）": amount, "來源類型": "公部門", "工具": "採購", "報酬預期": "無",
                        "年度": year, "信心等級": p.get("confidence", ""), "來源": "PCC",
                        "來源網址或檔名（含頁碼）": url, "備註": "總決標金額"})
        for w in p.get("winners") or []:
            wname = w.get("name") or ""
            tid = w.get("tax_id") or ""
            if not re.fullmatch(r"\d{8}", tid):
                wname, tid = ("個人", "") if wname in ("", "個人") or not tid else (wname, "")
            wid = org_id(wname, tid, "", w.get("org_type", ""), w.get("org_subtype", ""), w.get("note", ""), url)
            porg.append({"專案ID": pid, "組織ID": wid, "角色": "執行", "是否在地": "", "來源": "PCC",
                         "來源網址或檔名（含頁碼）": url})

    def dump(name, rows, fields=None):
        fields = fields or SCHEMA.get(name) or (list(rows[0].keys()) if rows else [])
        with open(OUT / f"{name}.csv", "w", newline="", encoding="utf-8-sig") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            w.writeheader(); w.writerows(rows)
        print(f"→ data/out/{name}.csv：{len(rows)} 列")

    OUT.mkdir(parents=True, exist_ok=True)
    dump("projects", projects)
    dump("organizations", list(orgs.values()))
    dump("funding_events", funding)
    dump("project_org", porg)
    dump("unmatched_locations", unmatched, ["專案ID", "地點名稱", "原因"])
    dump("contract_changes_for_batch01", changes_to_batch01,
         ["批次01專案ID", "record_key", "案名", "變更後金額", "公告網址"])
    write_summary(parsed, projects, gaps)


def write_summary(parsed: dict, projects: list[dict], gaps: list[dict]):
    """主指示 11.1：摘要、規則缺口、抽檢名單（≥10%，優先信心 C 與命中多列）。"""
    inc = [p for p in parsed.values() if p.get("include")]
    exc = [p for p in parsed.values() if not p.get("include")]
    conf = Counter(p.get("confidence") for p in inc)
    modes = Counter(p.get("mode") for p in inc)
    excl = Counter((p.get("exclude_reason") or "")[:40] for p in exc)

    need = max(1, -(-len(projects) // 10))
    pri = [r for r in projects if r["信心等級"] == "C"] + \
          [r for r in projects if r["信心等級"] != "C" and "," in r["命中列"]]
    rest = [r for r in projects if r not in pri]
    random.Random(20261204).shuffle(rest)
    sample = pri + rest[:max(0, need - len(pri))]
    with open(OUT / "review_sample.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["專案ID", "來源編號", "專案名稱", "專案模式", "信心等級", "命中列", "抽樣理由"])
        w.writeheader()
        for r in sample:
            reason = "信心C" if r["信心等級"] == "C" else ("命中多列" if "," in r["命中列"] else "隨機")
            w.writerow({k: r[k] for k in ["專案ID", "來源編號", "專案名稱", "專案模式", "信心等級", "命中列"]} | {"抽樣理由": reason})

    lines = [f"# 批次 02 分類摘要（{date.today()}）", "",
             f"- 分類筆數：{len(parsed)}；收錄 {len(inc)}、排除 {len(exc)}；建立專案 {len(projects)}",
             f"- 信心等級：{dict(conf)}", f"- 模式分布：{dict(modes)}",
             f"- 排除原因：{dict(excl)}", f"- 抽檢名單：{len(sample)} 筆（data/out/review_sample.csv）", "",
             "## 規則缺口", ""]
    lines += [f"- {g['record_key']}｜{g['案名']}：{g['rule_gap']}" for g in gaps] or ["- 無"]
    (OUT / "step3_summary.md").write_text("\n".join(lines), encoding="utf-8")
    print("→ data/out/step3_summary.md、review_sample.csv")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pilot"); p.add_argument("--n", type=int, default=30); p.set_defaults(f=cmd_pilot)
    sub.add_parser("full").set_defaults(f=cmd_full)
    sub.add_parser("retry").set_defaults(f=cmd_retry)
    sub.add_parser("build").set_defaults(f=cmd_build)
    args = ap.parse_args()
    args.f(args)


if __name__ == "__main__":
    main()
