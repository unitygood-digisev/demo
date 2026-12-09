"""步驟 3-2：既有 442 筆（批次01）依 5.1 節第二版對照表重分類。

用法：
  python reclassify_batch01.py rules     # 只跑程式判斷，不呼叫模型；印出需送模型的筆數
  python reclassify_batch01.py run       # 程式判斷 + 送模型（Batch API）+ 輸出 batch01_updates.csv

輸入：data/raw/batch01_projects.csv（列號、專案ID、專案名稱、專案模式、模式子類、議題代碼、信心等級、備註）
輸出：data/out/batch01_updates.csv（列號、專案ID、欄位、原值、新值、理由）——不直接寫回主資料表
"""
from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter
from datetime import date

import batch_util as bu
from common import ROOT, parse_json_output
from pcc_rules import decide_mode, extract_procurement

RAW = ROOT / "data" / "raw"
OUT = ROOT / "data" / "out"
SYSTEM = (ROOT / "prompts" / "system_pcc_v2.1.txt").read_text(encoding="utf-8")
MODEL, MAX_TOKENS, EFFORT, TASK = "claude-sonnet-5-5", 1200, "low", "step3_reclassify"

SEND_PROCUREMENT = False
PROC_FIELDS = (("決標方式", "award_method"), ("招標方式", "tender_method"), ("投標家數", "bidder_count"))

# 備註中出現這些情形，代表有欄位是推估，不升為 A（主指示：只知縣市標 B；推估欄位標 B）
ESTIMATED = [
    r"推定", r"推估", r"疑似", r"機關所在地", r"待確認",
    r"只載縣市",                                   # 地點只知縣市
    r"(北部|中部|南部|東部|離島)地區－全區", r"其他－其他",  # 區域或不明地點以全國記
    r"延續次數依",                                 # 延續次數由相似案名推得
]

USER_TMPL = """這是試點批次01 已寫入主資料表的一筆專案。當時對照表尚未核定，模式一律標 B。
請依目前規則檢查，只回傳需要修改的欄位與理由。原始公告欄位已不在手邊，只能依案名與備註判斷；無法判斷的欄位不要改。

現有分類：
{current}

程式依 5.1 節對照表的判定：
{rule}

需要你處理的原因：{why}

只輸出 JSON：{{"專案ID":"","changes":[{{"field":"專案模式|模式子類|議題代碼|決標方式|招標方式|投標家數","new":"","reason":""}}],"rule_gap":""}}
不需修改時 changes 為空陣列。"""


def load():
    with open(RAW / "batch01_projects.csv", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def analyse(rows):
    """回傳每列的程式判斷結果與是否需送模型。"""
    out = []
    for r in rows:
        d = decide_mode(r["專案名稱"])
        proc = extract_procurement(r.get("備註", ""))
        # 主資料表已有的採購欄位優先，空白時才用備註抽出的值
        for field, key in PROC_FIELDS:
            if (r.get(field) or "").strip():
                proc[key] = r[field].strip()
        why = []
        if d["status"] == "none":
            why.append("對照表都沒命中")
        elif d["status"] == "multi":
            why.append(f"命中多列 {d['rows']}")
        if d["mode"] and d["mode"] != r["專案模式"].strip():
            why.append(f"對照表判定 {d['mode']} 與現有 {r['專案模式']} 不同")
        missing = [k for k, v in proc.items() if not v]
        # 只缺採購欄位時，模型手上也只有案名與備註，抽不出來；預設不為此送模型（--send-procurement 可改回）
        if missing and (why or SEND_PROCUREMENT):
            why.append("採購欄位抽不到：" + "、".join(missing))
        out.append({"row": r, "rule": d, "proc": proc, "why": why})
    return out


def updates_from_rules(a) -> list[dict]:
    r, d, proc = a["row"], a["rule"], a["proc"]
    ups = []
    def add(field, old, new, reason):
        if str(new) != str(old) and new != "":
            ups.append({"列號": r.get("列號", ""), "專案ID": r["專案ID"], "欄位": field,
                        "原值": old, "新值": new, "理由": reason})
    if d["status"] in ("single", "multi"):
        add("專案模式", r["專案模式"], d["mode"], f"5.1 對照表第 {d['rows'][0]} 列（命中列 {d['rows']}）")
        if d["subtype"] or d["mode"] == "M5":
            add("模式子類", r.get("模式子類", ""), d["subtype"], f"5.1 對照表第 {d['rows'][0]} 列")
        elif (r.get("模式子類") or "").strip():
            ups.append({"列號": r.get("列號", ""), "專案ID": r["專案ID"], "欄位": "模式子類",
                        "原值": r["模式子類"], "新值": "", "理由": f"模式改為 {d['mode']}，子類僅 M5 使用，清空"})
    for field, key in PROC_FIELDS:
        add(field, r.get(field, ""), proc[key], "由備註抽出")
    # 信心等級：只命中一列且備註沒有推估字樣 → A；原為 C 保留交人工
    conf = r["信心等級"].strip()
    if conf == "B" and d["status"] == "single" and not any(re.search(w, r.get("備註", "")) for w in ESTIMATED):
        add("信心等級", conf, "A", f"對照表只命中第 {d['rows'][0]} 列，備註無推估欄位")
    return ups


def cmd_rules(args):
    an = analyse(load())
    need = [a for a in an if a["why"]]
    st = Counter(a["rule"]["status"] for a in an)
    print(f"共 {len(an)} 筆；對照表只命中一列 {st['single']}、多列 {st['multi']}、都沒命中 {st['none']}")
    print(f"程式判定模式與現有不同：{sum(1 for a in an if a['rule']['mode'] and a['rule']['mode'] != a['row']['專案模式'].strip())}")
    print(f"需送模型：{len(need)} 筆")
    print("送模型原因：", dict(Counter(w.split('：')[0].split(' ')[0] for a in need for w in a['why'])))
    return an


def cmd_run(args):
    an = cmd_rules(args)
    ups = [u for a in an for u in updates_from_rules(a)]
    need = [a for a in an if a["why"]]
    id_map, reqs = {}, []
    for i, a in enumerate(need):
        cid = f"b01_{i:05d}"
        id_map[cid] = a["row"]["專案ID"]
        user = USER_TMPL.format(
            current=json.dumps(a["row"], ensure_ascii=False),
            rule=json.dumps({"命中列": a["rule"]["rows"], "模式": a["rule"]["mode"], "子類": a["rule"]["subtype"],
                             "備註抽出": a["proc"]}, ensure_ascii=False),
            why="；".join(a["why"]))
        reqs.append(bu.build_request(cid, MODEL, SYSTEM, user, MAX_TOKENS, EFFORT))

    model_ups, gaps, failed = [], [], []
    if reqs:
        tag = f"step3_reclassify_{date.today():%Y%m%d}"
        bu.submit(tag, reqs, meta={"id_map": id_map})
        res = bu.collect(tag, TASK)
        rows_by_id = {a["row"]["專案ID"]: a["row"] for a in need}
        for cid, pid in id_map.items():
            r = res.get(cid)
            try:
                j = parse_json_output(r["text"]) if r and r["ok"] else None
            except ValueError:
                j = None
            if j is None:
                failed.append(pid); continue
            row = rows_by_id[pid]
            for c in j.get("changes", []):
                f = c.get("field", "")
                model_ups.append({"列號": row.get("列號", ""), "專案ID": pid, "欄位": f,
                                  "原值": row.get(f, ""), "新值": c.get("new", ""),
                                  "理由": "模型：" + c.get("reason", "")})
            if j.get("rule_gap"):
                gaps.append(f"{pid}：{j['rule_gap']}")

    # 程式結果優先；模型只補程式沒給的欄位（例如都沒命中時的模式、抽不到的採購欄位）
    have = {(u["專案ID"], u["欄位"]) for u in ups}
    ups += [u for u in model_ups if (u["專案ID"], u["欄位"]) not in have]
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / "batch01_updates.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["列號", "專案ID", "欄位", "原值", "新值", "理由"])
        w.writeheader(); w.writerows(ups)
    if gaps:
        (OUT / "batch01_rule_gaps.md").write_text("# 批次01 重分類的規則缺口\n\n" + "\n".join(f"- {g}" for g in gaps), encoding="utf-8")

    c = Counter(u["欄位"] for u in ups)
    print(f"\n→ data/out/batch01_updates.csv：{len(ups)} 列")
    print(f"模式變動：{c['專案模式']} 筆；信心 B→A：{c['信心等級']} 筆")
    print(f"回填採購欄位：決標方式 {c['決標方式']}、招標方式 {c['招標方式']}、投標家數 {c['投標家數']}")
    if failed:
        print(f"⚠ 模型回應解析失敗 {len(failed)} 筆：{failed[:10]}")


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, fn in (("rules", cmd_rules), ("run", cmd_run)):
        p = sub.add_parser(name)
        p.add_argument("--send-procurement", action="store_true",
                       help="只缺採購欄位的列也送模型（提示詞包原文作法）")
        p.set_defaults(f=fn)
    args = ap.parse_args()
    global SEND_PROCUREMENT
    SEND_PROCUREMENT = args.send_procurement
    args.f(args)


if __name__ == "__main__":
    main()
