"""Manual (chat) mode must produce exactly what the API pipeline produces for the same model answers."""

import json
import shutil
from pathlib import Path

import pytest

from sourcedraft import checklist, manual
from sourcedraft.cli import main
from sourcedraft.facts import STEP1_SCHEMA
from sourcedraft.ingest import load_many
from sourcedraft.pipeline import MODES, DraftInputs, ReplayLLM, run

EX = Path(__file__).resolve().parent.parent / "examples" / "q12_training"


def _sources(tmp: Path) -> tuple[Path, Path]:
    data = json.loads((EX / "input.json").read_text(encoding="utf-8"))
    past, survey = tmp / "past.md", tmp / "survey.md"
    past.write_text(data["past_year_final_section"], encoding="utf-8")
    survey.write_text(data["current_year_survey_data"], encoding="utf-8")
    return past, survey


def test_manual_flow_matches_api_pipeline(tmp_path):
    past, survey = _sources(tmp_path)
    work = tmp_path / "work"
    args = ["--past", str(past), "--survey", str(survey), "--client", "範例公司", "--year", "2025",
            "--chapter", "3.2員工培育與發展", "--mode", "both", "--instructions", "強調數位學習"]
    assert main(["manual", "prepare", *args, "--work", str(work)]) == 0
    for name in ["step1_system.md", "step1_user.md", "step1_schema.json", "job.json"]:
        assert (work / name).is_file()

    shutil.copy(EX / "reference_step1.json", work / "step1.json")
    assert main(["manual", "facts", str(work)]) == 0
    assert "已驗算事實表" in (work / "fact_sheet.md").read_text(encoding="utf-8")
    for mode in MODES:
        shutil.copy(EX / f"reference_draft_{mode}.md", work / f"draft_{mode}.md")
    assert main(["manual", "check", str(work)]) in (0, 1)

    manual_out = manual.finish(work, tmp_path / "out_manual")

    inputs = DraftInputs(load_many([past]), load_many([survey]), "強調數位學習",
                         client="範例公司", year="2025", chapter="3.2員工培育與發展")
    llm = ReplayLLM(json.loads((EX / "reference_step1.json").read_text(encoding="utf-8")),
                    {m: (EX / f"reference_draft_{m}.md").read_text(encoding="utf-8") for m in MODES})
    api_out = run(inputs, llm, tmp_path / "out_api", MODES)

    # identical prompts were the inputs to the model
    for (kind, system), mode in zip(llm.calls[1:], MODES):
        assert system == (work / f"step2_system_{mode}.md").read_text(encoding="utf-8")
    assert llm.calls[0][1] == (work / "step1_system.md").read_text(encoding="utf-8")
    for a, b in zip(manual_out.drafts, api_out.drafts):
        assert a.markdown == b.markdown
        assert a.report.to_markdown() == b.report.to_markdown()
        assert sorted(p.name for p in a.files.values()) == sorted(p.name for p in b.files.values())
    assert (manual_out.files["facts"].read_text(encoding="utf-8")
            == api_out.files["facts"].read_text(encoding="utf-8"))


def test_manual_rejects_malformed_step1(tmp_path):
    past, survey = _sources(tmp_path)
    work = tmp_path / "w"
    manual.prepare(work, [past], [survey], "", [], "甲", "2025", "CH1", ("internal",))
    bad = json.loads((EX / "reference_step1.json").read_text(encoding="utf-8"))
    bad["facts"][0]["value"] = "1,234"
    bad["gaps"].append({"item": "x"})
    (work / "step1.json").write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(manual.SchemaError) as exc:
        manual.facts(work)
    assert "應為數字" in str(exc.value) and "缺少欄位" in str(exc.value)
    assert main(["manual", "facts", str(work)]) == 2


def test_check_schema_accepts_reference():
    data = json.loads((EX / "reference_step1.json").read_text(encoding="utf-8"))
    assert manual.check_schema(data, STEP1_SCHEMA) == []


def test_manual_checklist_matches_api(tmp_path):
    draft = tmp_path / "ch3.md"
    shutil.copy(EX / "reference_draft_internal.md", draft)
    rows = checklist.collect_rows([("CH3", draft)])
    assert rows
    answer = {"items": [{"department": "人資室", "chapter": "CH3", "section": rows[0].section,
                         "request": "請提供年度訓練總時數統計檔", "format": "Excel", "priority": "必要",
                         "source_ids": [r.id for r in rows[:-1]]}],
              "consultant_only": [{"source_id": rows[-1].id, "reason": "文字潤飾，顧問自行處理"}]}

    work = tmp_path / "ck"
    assert main(["manual", "checklist-prepare", "--chapter", f"CH3={draft}", "--dept", "CH3=人資室",
                 "--client", "範例公司", "--year", "2025", "--work", str(work)]) == 0
    (work / "checklist_answer.json").write_text(json.dumps(answer, ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "out"
    assert main(["manual", "checklist-finish", str(work), "--stage", "次稿", "--due", "2027/1/5",
                 "--out", str(out)]) == 0
    mds = list(out.glob("*.md"))
    assert len(mds) == 1 and mds[0].name.startswith("範例公司_2025_客戶補件清單_V1_")
    assert len(list(out.glob("*_追蹤表.xlsx"))) == 1 and len(list(out.glob("*.docx"))) == 1

    class Fake:
        def extract(self, system, user, schema):
            assert system == (work / "checklist_system.md").read_text(encoding="utf-8")
            assert user == (work / "checklist_user.md").read_text(encoding="utf-8")
            return answer
    api = checklist.run("範例公司", "2025", [("CH3", draft)], {"CH3": "人資室"}, Fake())
    assert checklist.to_markdown(api, due="2027/1/5", stage="次稿") == mds[0].read_text(encoding="utf-8")


def test_book_merges_in_order(tmp_path):
    cover = tmp_path / "cover.md"
    cover.write_text("# 審閱說明\n\n說明", encoding="utf-8")
    a, b = tmp_path / "a.md", tmp_path / "b.md"
    a.write_text("# 第一章\n內容A\n", encoding="utf-8")
    b.write_text("# 第二章\n內容B\n", encoding="utf-8")
    out = tmp_path / "out"
    assert main(["book", str(a), str(b), "--cover", str(cover), "--client", "甲院", "--year", "2025",
                 "--stage", "次稿", "--out", str(out)]) == 0
    md = next(out.glob("甲院_2025_次稿全書_internal_V1_*.md")).read_text(encoding="utf-8")
    assert md.index("審閱說明") < md.index("第一章") < md.index("第二章")
    assert len(list(out.glob("*.docx"))) == 1
