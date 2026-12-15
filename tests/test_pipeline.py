import copy
import json
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from sourcedraft import facts
from sourcedraft.export_docx import markdown_to_docx
from sourcedraft.ingest import load
from sourcedraft.naming import build_stem
from sourcedraft.pipeline import DraftInputs, ReplayLLM, build_step2, run
from sourcedraft.verify import verify

EX = Path(__file__).resolve().parent.parent / "examples" / "q12_training"


@pytest.fixture
def step1():
    return json.loads((EX / "reference_step1.json").read_text(encoding="utf-8"))


@pytest.fixture
def inputs():
    d = json.loads((EX / "input.json").read_text(encoding="utf-8"))
    return DraftInputs(d["past_year_final_section"], d["current_year_survey_data"], d["special_instructions"],
                       client="範例公司", year="2025", chapter="CH3")


def _calc(sheet, cid):
    return next(c for c in sheet.calcs if c.id == cid)


# ---------- v2 acceptance figures (section 三 預期輸出特徵) ----------

def test_acceptance_figures(step1):
    sheet = facts.compute(step1)
    assert _calc(sheet, "C1").display == "12,300"
    assert _calc(sheet, "C5").display == "-1.2%"
    assert _calc(sheet, "C6").display == "+8.6%"
    assert _calc(sheet, "C3").display == "32.4"
    assert _calc(sheet, "C4").display == "35.6"
    assert _calc(sheet, "C7").display == "-9.0%"
    assert sheet.flags == []


def test_v1_wrong_past_average_is_flagged(step1):
    """v1 wrote 12,450 ÷ 350 as 32.5; the self-consistency check must catch it."""
    data = copy.deepcopy(step1)
    next(f for f in data["facts"] if f["id"] == "F7")["value"] = 32.5
    sheet = facts.compute(data)
    kinds = [f.kind for f in sheet.flags]
    assert "往年不自洽" in kinds
    assert "35.6" in next(f for f in sheet.flags if f.kind == "往年不自洽").detail


def test_abnormal_swing_and_caliber_mismatch(step1):
    data = copy.deepcopy(step1)
    next(f for f in data["facts"] if f["id"] == "F4")["value"] = 500  # +42.9% headcount
    next(f for f in data["facts"] if f["id"] == "F5")["caliber"] = "年度平均人數"
    sheet = facts.compute(data)
    kinds = {f.kind for f in sheet.flags}
    assert "異常波動" in kinds
    assert "口徑不一致" in kinds


def test_safe_eval_rejects_code():
    with pytest.raises(facts.ExpressionError):
        facts.safe_eval("__import__('os').system('echo hi')")
    assert facts.safe_eval("3,200 × 2 ÷ 4") == Decimal(1600)
    assert facts.safe_eval("（1 + 2）") == Decimal(3)


def test_round_half_up():
    assert facts.quantize(Decimal("0.25"), "1dp") == Decimal("0.3")  # banker's rounding would give 0.2


# ---------- Step 3 verify ----------

def test_reference_drafts_pass(step1, inputs):
    sheet = facts.compute(step1)
    for mode in ("internal", "client"):
        draft = (EX / f"reference_draft_{mode}.md").read_text(encoding="utf-8")
        report = verify(draft, mode, inputs.sources_text(), sheet)
        assert report.errors == [], report.to_markdown()
        assert report.warnings == [], report.to_markdown()


def test_wrong_calc_marker_is_error(inputs):
    draft = ("## 3.2\n平均每人受訓 32.5 小時 [依往年完稿 3.2 計算：12,450 ÷ 350 = 32.5] [源自自收表: Q12]\n"
             "## 附錄：本章顧問審校與待補件清單\n| 序號 | 對應小節 | 狀態 | 內容 | 備忘 |\n| :- | :- | :-: | :- | :- |\n")
    report = verify(draft, "internal", inputs.sources_text())
    assert any(f.check == "計算錨點重算" for f in report.errors)


def test_fabricated_number_is_flagged(step1, inputs):
    draft = (EX / "reference_draft_internal.md").read_text(encoding="utf-8")
    draft = draft.replace("全員完課率達 92%", "全員完課率達 92%，員工滿意度達 87.5%")
    report = verify(draft, "internal", inputs.sources_text(), facts.compute(step1))
    assert any(f.check == "數值溯源" and "87.5" in f.detail for f in report.warnings)


def test_client_with_internal_markers_is_error(inputs):
    draft = "## 3.2\n總時數 12,300 小時 [源自自收表: Q12]【待顧問複核：x】\n## 客戶補件清單\n"
    report = verify(draft, "client", inputs.sources_text())
    assert len([f for f in report.errors if f.check == "模式標記"]) >= 2


def test_internal_appendix_status_values(inputs):
    draft = ("## 3.2\n總時數 12,300 小時 [源自自收表: Q12]\n## 附錄：本章顧問審校與待補件清單\n"
             "| 序號 | 對應小節 | 狀態 | 內容 | 備忘 |\n| :- | :- | :-: | :- | :- |\n| 1 | 3.2 | 處理中 | x | y |\n")
    report = verify(draft, "internal", inputs.sources_text())
    assert any(f.check == "附錄狀態" and "處理中" in f.detail for f in report.errors)
    report = verify("## 3.2\n文字 [源自自收表: Q12]\n", "internal", "")
    assert any("缺少" in f.detail for f in report.errors)


# ---------- prompt assembly / pipeline / export ----------

def test_step2_prompt_fills_all_variables(inputs, step1):
    for mode in ("internal", "client"):
        system, user = build_step2(inputs, mode, facts.compute(step1))
        assert "{{" not in system
        assert inputs.current_year_survey_data in system
        assert f"【輸出模式】：{mode}" in system
        assert "已驗算事實表" in system and "C7" in system
        assert mode in user


def test_full_run_offline(tmp_path, inputs, step1):
    llm = ReplayLLM(step1, {m: (EX / f"reference_draft_{m}.md").read_text(encoding="utf-8")
                            for m in ("internal", "client")})
    result = run(inputs, llm, tmp_path, ("internal", "client"))
    assert [d.mode for d in result.drafts] == ["internal", "client"]
    for d in result.drafts:
        assert d.files["docx"].exists() and d.files["qa"].exists()
        assert d.report.errors == []
    assert result.files["facts_json"].exists()
    # second run gets V2, never overwrites
    run(inputs, llm, tmp_path, ("internal",))
    assert (tmp_path / f"{result.drafts[0].files['markdown'].stem.replace('V1', 'V2')}.md").exists()
    assert result.drafts[0].files["markdown"].exists()  # V1 untouched


def test_naming(tmp_path):
    stem = build_stem(tmp_path, "明台產險", "2026", "CH5 永續職場", "internal", date(2026, 11, 11))
    assert stem == "明台產險_2026_初稿CH5永續職場_internal_V1_20261111"


def test_docx_roundtrip(tmp_path):
    md = (EX / "reference_draft_internal.md").read_text(encoding="utf-8")
    out = markdown_to_docx(md, tmp_path / "x.docx")
    text = load(out)
    assert "線上 ESG 數位學習平台" in text
    assert "〔表1〕" in text and "12,300" in text


def test_ingest_xlsx(tmp_path):
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Q12"
    ws.append(["職級", "時數"])
    ws.append(["基層主管", 3200])
    wb.save(tmp_path / "s.xlsx")
    text = load(tmp_path / "s.xlsx")
    assert "〔工作表 Q12〕" in text and "| 2 | 基層主管 | 3200 |" in text


def test_list_numbering_is_not_a_figure(inputs):
    draft = ("## 3.2\n| 評核機制 | 1. 年度規劃。<br>7. 追蹤成效。 |\n| 時數 | 30.5 [源自往年完稿] |\n"
             "## 附錄：本章顧問審校與待補件清單\n| 序號 | 對應小節 | 狀態 | 內容 | 備忘 |\n| :- | :- | :-: | :- | :- |\n")
    report = verify(draft, "internal", inputs.sources_text())
    assert [f.detail for f in report.warnings if f.check == "數值溯源"] == [
        "正文數值「30.5」在輸入物料與事實表中都找不到，請確認非杜撰"]


def test_numbers_glued_to_chinese_are_traced_and_checked(inputs):
    sources = "地址：集山路三段272巷16號；完課率達92%"
    ok = verify("## 1\n位於集山路三段272巷16號，完課率達92% [源自自收表: Q1]\n## 附錄\n", "internal", sources)
    assert not [f for f in ok.warnings if f.check == "數值溯源"]
    bad = verify("## 1\n滿意度達87.5分 [源自自收表: Q1]\n## 附錄\n", "internal", sources)
    assert any("87.5" in f.detail for f in bad.warnings if f.check == "數值溯源")


def test_consistency_check_against_reported_percentage():
    base = {"id": "", "label": "", "unit": "", "period": "2025", "caliber": "", "source": "自收表",
            "origin": "current_survey", "kind": "raw", "note": ""}
    def fact(i, v, unit="份", kind="raw"):
        return {**base, "id": i, "label": i, "value": v, "unit": unit, "kind": kind}
    calc = {"id": "C1", "label": "回收率驗算", "kind": "consistency_check", "expression": "F2 / F1", "unit": "%",
            "rounding": "1dp", "caliber": "", "anchor_basis": "自收表", "reported_fact_id": "F3"}
    good = facts.compute({"facts": [fact("F1", 128), fact("F2", 106), fact("F3", 82.81, "%", "reported_derived")],
                          "calculations": [calc]})
    assert good.flags == []
    bad = facts.compute({"facts": [fact("F1", 21953), fact("F2", 20435), fact("F3", 92.9, "%", "reported_derived")],
                         "calculations": [calc]})
    assert [f.kind for f in bad.flags] == ["數據不自洽"] and "93.1%" in bad.flags[0].detail


def test_anchor_intermediates_recompute_to_same_rounding(step1):
    data = copy.deepcopy(step1)
    data["facts"].append({**data["facts"][0], "id": "F90", "value": 37.2})
    data["facts"].append({**data["facts"][0], "id": "F91", "value": 39.856})
    data["calculations"].append({"id": "C90", "label": "x", "kind": "yoy", "expression": "(C91 - F90) / F90",
                                 "unit": "%", "rounding": "percent_1dp", "caliber": "", "anchor_basis": "自收表",
                                 "reported_fact_id": ""})
    data["calculations"].insert(-1, {"id": "C91", "label": "y", "kind": "sum", "expression": "F91 + 0",
                                     "unit": "噸", "rounding": "1dp", "caliber": "", "anchor_basis": "自收表",
                                     "reported_fact_id": ""})
    sheet = facts.compute(data)
    c = next(c for c in sheet.calcs if c.id == "C90")
    report = verify(f"## x\n增加 {c.display} {c.anchor} [源自自收表]\n## 附錄\n", "internal", "37.2 39.856")
    assert c.display == "+7.1%" and not report.errors, (c.anchor, report.to_markdown())


def test_gap_gri_codes_matched_without_prefix(step1, inputs):
    data = copy.deepcopy(step1)
    data["gaps"] = [{**data["gaps"][0], "gri": "GRI 302-1、GRI 302-3"}]
    sheet = facts.compute(data)
    draft = "## x\n能源（GRI 302-1、302-3）【待顧問複核：未提供】 [源自自收表]\n## 附錄\n"
    assert not [f for f in verify(draft, "internal", "", sheet).warnings if "302" in f.detail]
    draft2 = "## x\n能源（GRI 302-1）【待顧問複核：未提供】 [源自自收表]\n## 附錄\n"
    assert [f for f in verify(draft2, "internal", "", sheet).warnings if "302-3" in f.detail]


def test_rerun_from_saved_fact_sheet(tmp_path, inputs, step1):
    llm = ReplayLLM(None, {"internal": (EX / "reference_draft_internal.md").read_text(encoding="utf-8")})
    result = run(inputs, llm, tmp_path, ("internal",), step1_data=step1)
    assert [c[0] for c in llm.calls] == ["draft"]  # no extraction call
    assert result.drafts[0].report.errors == []


def test_flag_counts_as_reflected_by_its_figure(step1, inputs):
    data = copy.deepcopy(step1)
    next(f for f in data["facts"] if f["id"] == "F4")["value"] = 500  # headcount +42.9%
    sheet = facts.compute(data)
    swing = next(f for f in sheet.flags if f.kind == "異常波動")
    covered = "## x\n人數增加 +42.9%【待顧問複核：超過 ±30%，請說明】 [源自自收表]\n## 附錄\n"
    missing = "## x\n人數增加【待顧問複核：請說明】 [源自自收表]\n## 附錄\n"
    assert not any(swing.item in f.detail for f in verify(covered, "internal", "", sheet).warnings)
    assert any(swing.item in f.detail for f in verify(missing, "internal", "", sheet).warnings)


def test_unitless_percentage_not_flagged():
    base = {"id": "", "label": "", "unit": "人", "period": "2025", "caliber": "", "source": "自收表",
            "origin": "current_survey", "kind": "raw", "note": ""}
    data = {"facts": [{**base, "id": "F1", "value": 275}, {**base, "id": "F2", "value": 192},
                      {**base, "id": "F3", "value": 69.8, "unit": "", "kind": "reported_derived"}],
            "calculations": [{"id": "C1", "label": "女性占比驗算", "kind": "consistency_check", "expression": "F2 / F1",
                              "unit": "%", "rounding": "1dp", "caliber": "", "anchor_basis": "自收表",
                              "reported_fact_id": "F3"}]}
    assert facts.compute(data).flags == []


def test_checklist_coverage_and_internal_wording(tmp_path):
    from sourcedraft import checklist as K

    draft = tmp_path / "ch.md"
    draft.write_text("## x\n正文\n## 附錄：本章顧問審校與待補件清單\n| 序號 | 對應小節 | 狀態 | 需核對／補件內容 | 風險提示／查證備忘 |\n"
                     "| :- | :- | :-: | :- | :- |\n| 1 | 4.1 | 待補件 | 男女人數 | GRI 405-1 |\n"
                     "| 2 | 4.2 | 待複核 | 院長的話待撰寫 | 顧問撰寫 |\n| 3 | 4.3 | 數據矛盾 | 92.9 vs 93.1 | 程式檢核 |\n",
                     encoding="utf-8")

    class Fake:
        def extract(self, system, user, schema):
            assert "CH4-1" in user and "CH4-3" in user
            return {"items": [
                {"department": "人事室", "chapter": "CH4", "section": "4.1", "request": "請提供男女人數",
                 "format": "Excel", "priority": "必要", "source_ids": ["CH4-1"]},
                {"department": "資訊室", "chapter": "CH4", "section": "4.3", "request": "程式檢核 F12 不一致",
                 "format": "文字", "priority": "建議", "source_ids": ["CH4-9"]}],
                "consultant_only": [{"source_id": "CH4-2", "reason": "顧問撰寫"}]}

    cl = K.run("東華醫院", "2025", [("CH4", draft)], {}, Fake())
    text = "；".join(cl.problems)
    assert "CH4-3" in text  # row 3 not handled
    assert "CH4-9" in text  # unknown id
    assert "內部用語" in text  # 「程式檢核」「F12」 leaked
    md = K.to_markdown(cl, due="2026/12/5")
    assert "## 人事室（1 項）" in md and "2026/12/5" in md
    assert K.to_xlsx(cl, tmp_path / "t.xlsx").exists()


def test_checklist_chapter_order_and_naming(tmp_path):
    from sourcedraft import checklist as K
    assert sorted(["CH6", "序論", "CH1／CH5", "CH2"], key=K.chapter_rank) == ["序論", "CH1／CH5", "CH2", "CH6"]
    assert build_stem(tmp_path, "東華醫院", "2025", "", "", date(2026, 11, 23), doc_type="客戶補件清單") == \
        "東華醫院_2025_客戶補件清單_V1_20261123"


def test_reference_numbers_are_flagged_and_not_extracted(inputs, step1):
    import dataclasses
    ref = "常春醫院 2027 年目標：志工服務時數 8,888 小時，病床 321 床。"
    with_ref = dataclasses.replace(inputs, reference=ref)
    assert "8,888" not in with_ref.sources_text()  # never a source of figures
    system, _ = build_step2(with_ref, "internal", facts.compute(step1))
    assert "寫作範本" in system and "8,888" in system
    draft = (EX / "reference_draft_internal.md").read_text(encoding="utf-8").replace(
        "全員完課率達 92%", "全員完課率達 92%，志工服務 8,888 小時")
    report = verify(draft, "internal", with_ref.sources_text(), facts.compute(step1), reference_text=ref)
    assert any(f.check == "範本數字" and "8,888" in f.detail for f in report.errors)
