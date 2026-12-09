"""主指示 v2.1 中可以用程式判斷的規則：5.1 模式對照表、採購欄位抽取。

對照表依 2026-12-04 核定版（第二版）。改版時只改 MODE_TABLE。
"""
from __future__ import annotations

import re

# (列號, 關鍵字, 模式, 模式子類)
MODE_TABLE = [
    (1, ["培訓", "培力", "培育", "施訓", "教育訓練", "訓練班", "訓練課程", "員訓練", "訓練推廣",
         "課程", "研習", "工作坊", "人才"], "M1", ""),
    (2, ["溫室氣體盤查", "碳盤查", "碳足跡", "14064", "查證"], "M5", "盤查查證"),
    (3, ["成效評估", "影響力評估", "影響力價值", "SROI", "社會投資報酬", "評鑑"], "M5", "成效評估"),
    (4, ["低碳永續家園", "淨零社區", "社區減碳"], "M2", ""),
    (5, ["活動", "展覽", "展會", "博覽會", "參展", "市集", "節慶", "賽事", "比賽", "論壇", "宣傳",
         "馬拉松"], "M4", ""),
    (6, ["營運", "展銷", "輔導", "品牌", "創業", "行銷", "推廣", "認證"], "M3", ""),
    (7, ["平台", "聯盟", "媒合", "網絡", "辦公室", "總顧問"], "M6", ""),
    (8, ["調查", "研究", "研析", "規劃", "盤點", "策略", "推動計畫", "管理計畫", "管理機制",
         "整合協調", "行動方案", "指引", "監測", "推估", "評估", "環境建構", "推動"], "M5", "研究規劃"),
]


def _spans(t: str, kw: str) -> list[tuple[int, int]]:
    return [(m.start(), m.start() + len(kw)) for m in re.finditer(re.escape(kw), t)]


def match_rows(title: str) -> list[int]:
    """回傳案名命中的對照表列號（由上往下）。比對前去除空白，英文不分大小寫。

    2026-12-09 核定：某列關鍵字若每次出現都被上方已命中列的關鍵字完整包含
    （例如「成效評估」中的「評估」），該列不算命中。
    """
    t = re.sub(r"\s+", "", title or "").upper()
    rows, taken = [], []          # taken：上方已命中列的關鍵字所佔位置
    for row, kws, _, _ in MODE_TABLE:
        spans = [sp for k in kws for sp in _spans(t, k.upper())]
        free = [sp for sp in spans if not any(a <= sp[0] and sp[1] <= b for a, b in taken)]
        if free:
            rows.append(row)
            taken.extend(spans)
    return rows


def decide_mode(title: str) -> dict:
    """依對照表判定模式。

    回傳 {rows, mode, subtype, status}；status 為 single（只命中一列）、
    multi（命中多列，取第一列）、none（都沒命中，需要模型判斷）。
    """
    rows = match_rows(title)
    if not rows:
        return {"rows": [], "mode": "", "subtype": "", "status": "none"}
    first = next(r for r in MODE_TABLE if r[0] == rows[0])
    return {"rows": rows, "mode": first[2], "subtype": first[3],
            "status": "single" if len(rows) == 1 else "multi"}


# ---------- 採購欄位：從備註抽取 ----------

AWARD_METHODS = ["準用最有利標", "最有利標", "評分及格最低標", "最低標", "複數決標", "未分項"]
TENDER_METHODS = ["公開招標", "選擇性招標", "限制性招標", "公開取得報價單或企劃書", "公開取得報價單",
                  "公開取得企劃書", "經公開評選或公開徵求之限制性招標"]

_RE_AWARD = re.compile(r"決標方式\s*[:：]?\s*(" + "|".join(map(re.escape, AWARD_METHODS)) + ")")
_RE_TENDER = re.compile(r"招標方式\s*[:：]?\s*(" + "|".join(map(re.escape, sorted(TENDER_METHODS, key=len, reverse=True))) + ")")
_RE_BIDDERS = re.compile(r"投標(?:廠商)?(?:家數\s*[:：]?\s*(\d+)|\s*(\d+)\s*家)")


def extract_procurement(note: str) -> dict:
    """從備註抽出決標方式、招標方式、投標家數。沒有欄位名稱時，退而比對方式名稱本身。"""
    note = note or ""
    out = {"award_method": "", "tender_method": "", "bidder_count": ""}
    if m := _RE_AWARD.search(note):
        out["award_method"] = m.group(1)
    else:
        out["award_method"] = next((a for a in AWARD_METHODS if a in note and a != "未分項"), "")
    if m := _RE_TENDER.search(note):
        out["tender_method"] = m.group(1)
    else:
        out["tender_method"] = next((t for t in sorted(TENDER_METHODS, key=len, reverse=True) if t in note), "")
    if m := _RE_BIDDERS.search(note):
        out["bidder_count"] = m.group(1) or m.group(2)
    return out


if __name__ == "__main__":
    for t in ["114年度旅行業永續發展輔導計畫", "113年度原住民族產業人才培育計畫",
              "機關溫室氣體盤查及查證服務", "某計畫成效評估", "113年度社會影響力評估與規劃", "勞工訓練推廣計畫", "GSTC 國際標準推廣"]:
        print(t, decide_mode(t))
    print(extract_procurement("決標方式：最有利標；招標方式：公開招標；投標廠商家數：3"))
