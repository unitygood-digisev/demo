"""Manual mode: the model steps are done by someone else (e.g. Claude in a chat), the program does the rest.

The API pipeline calls Claude twice per chapter (Step 1 extraction, Step 2 drafting) and once per
checklist. In manual mode the program writes those exact prompts into a work folder, the chat model
answers them into files, and the program then runs the *same* code paths as the API pipeline —
`pipeline.run` / `checklist` with a ReplayLLM holding the answers — so the calculations, Step 3
checks, file names, Word export and tracking sheet are identical.

Work folder layout (chapter):
  job.json                         client / year / chapter / modes
  inputs/past.txt survey.txt instructions.txt reference.txt   ingested text (〔表N〕 anchors kept)
  step1_system.md step1_user.md step1_schema.json             → the model writes step1.json
  fact_sheet.md step2_system_<mode>.md step2_user_<mode>.md   → the model writes draft_<mode>.md
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import checklist as cl_mod
from . import facts as facts_mod
from .ingest import load_many
from .pipeline import MODES, DraftInputs, ReplayLLM, build_step1, build_step2, run
from .verify import verify


class SchemaError(ValueError):
    pass


def check_schema(data: Any, schema: dict[str, Any], path: str = "$") -> list[str]:
    """Small JSON-schema subset (type/required/properties/additionalProperties/items/enum).

    Structured outputs guarantee this shape in API mode; in manual mode the program enforces it.
    """
    errs: list[str] = []
    t = schema.get("type")
    types = {"object": dict, "array": list, "string": str, "boolean": bool}
    if t == "number":
        if isinstance(data, bool) or not isinstance(data, (int, float)):
            return [f"{path} 應為數字（不可為字串或 null）"]
    elif t in types and not isinstance(data, types[t]):
        return [f"{path} 應為 {t}"]
    if "enum" in schema and data not in schema["enum"]:
        errs.append(f"{path} 必須是 {schema['enum']} 之一，目前為 {data!r}")
    if t == "object":
        props = schema.get("properties", {})
        for key in schema.get("required", []):
            if key not in data:
                errs.append(f"{path} 缺少欄位 {key}")
        if schema.get("additionalProperties") is False:
            for key in data:
                if key not in props:
                    errs.append(f"{path} 有多餘欄位 {key}")
        for key, sub in props.items():
            if key in data:
                errs += check_schema(data[key], sub, f"{path}.{key}")
    if t == "array" and "items" in schema:
        for i, item in enumerate(data):
            errs += check_schema(item, schema["items"], f"{path}[{i}]")
    return errs


def load_json_checked(path: Path, schema: dict[str, Any]) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SchemaError(f"{path.name} 不是合法 JSON：{exc}") from exc
    errs = check_schema(data, schema)
    if errs:
        shown = "\n  ".join(errs[:30])
        more = f"\n  …另有 {len(errs) - 30} 項" if len(errs) > 30 else ""
        raise SchemaError(f"{path.name} 不符合格式（{len(errs)} 項）：\n  {shown}{more}")
    return data


# ---------------------------------------------------------------- chapter drafting

def _read(work: Path, name: str) -> str:
    p = work / "inputs" / name
    return p.read_text(encoding="utf-8") if p.is_file() else ""


def load_inputs(work: Path) -> tuple[DraftInputs, tuple[str, ...]]:
    job = json.loads((work / "job.json").read_text(encoding="utf-8"))
    inputs = DraftInputs(_read(work, "past.txt"), _read(work, "survey.txt"), _read(work, "instructions.txt"),
                         client=job["client"], year=job["year"], chapter=job["chapter"],
                         reference=_read(work, "reference.txt"))
    return inputs, tuple(job["modes"])


def prepare(work: Path, past: list[Path], survey: list[Path], instructions: str, reference: list[Path],
            client: str, year: str, chapter: str, modes: tuple[str, ...]) -> DraftInputs:
    """Ingest the source files and write the Step 1 prompt."""
    for m in modes:
        if m not in MODES:
            raise ValueError(f"未知的輸出模式：{m}")
    (work / "inputs").mkdir(parents=True, exist_ok=True)
    inputs = DraftInputs(load_many(past), load_many(survey), instructions, client=client, year=year,
                         chapter=chapter, reference=load_many(reference) if reference else "")
    for name, text in [("past.txt", inputs.past_year_final_section), ("survey.txt", inputs.current_year_survey_data),
                       ("instructions.txt", inputs.special_instructions), ("reference.txt", inputs.reference)]:
        (work / "inputs" / name).write_text(text, encoding="utf-8")
    (work / "job.json").write_text(json.dumps({"client": client, "year": year, "chapter": chapter,
                                               "modes": list(modes)}, ensure_ascii=False, indent=1),
                                   encoding="utf-8")
    system, user = build_step1(inputs)
    (work / "step1_system.md").write_text(system, encoding="utf-8")
    (work / "step1_user.md").write_text(user, encoding="utf-8")
    (work / "step1_schema.json").write_text(json.dumps(facts_mod.STEP1_SCHEMA, ensure_ascii=False, indent=1),
                                            encoding="utf-8")
    return inputs


def facts(work: Path, step1_path: Path | None = None) -> facts_mod.FactSheet:
    """Check step1.json, compute the fact sheet in code and write the Step 2 prompts."""
    inputs, modes = load_inputs(work)
    data = load_json_checked(step1_path or work / "step1.json", facts_mod.STEP1_SCHEMA)
    sheet = facts_mod.compute(data)
    (work / "fact_sheet.md").write_text("# 溯稿 Step 1 已驗算事實表\n\n" + facts_mod.render_fact_sheet(sheet),
                                        encoding="utf-8")
    for mode in modes:
        system, user = build_step2(inputs, mode, sheet)
        (work / f"step2_system_{mode}.md").write_text(system, encoding="utf-8")
        (work / f"step2_user_{mode}.md").write_text(user, encoding="utf-8")
    return sheet


def _drafts(work: Path, modes: tuple[str, ...]) -> dict[str, str]:
    drafts = {}
    for mode in modes:
        p = work / f"draft_{mode}.md"
        if not p.is_file():
            raise FileNotFoundError(f"找不到 {p.name}：請先依 step2_system_{mode}.md 寫出初稿")
        drafts[mode] = p.read_text(encoding="utf-8")
    return drafts


def check(work: Path):
    """Step 3 on the current drafts without writing output files (for revise-and-recheck loops)."""
    inputs, modes = load_inputs(work)
    sheet = facts_mod.compute(load_json_checked(work / "step1.json", facts_mod.STEP1_SCHEMA))
    return {mode: verify(md.strip() + "\n", mode, inputs.sources_text(), sheet, reference_text=inputs.reference)
            for mode, md in _drafts(work, modes).items()}


def finish(work: Path, out: Path):
    """Same as `sourcedraft draft`: fact sheet, Step 3, docx/md/QA/fact-sheet files with handbook names."""
    inputs, modes = load_inputs(work)
    step1 = load_json_checked(work / "step1.json", facts_mod.STEP1_SCHEMA)
    llm = ReplayLLM(step1, _drafts(work, modes))
    return run(inputs, llm, out, modes)


# ---------------------------------------------------------------- client checklist

def checklist_prepare(work: Path, chapters: list[tuple[str, Path]], departments: dict[str, str],
                      client: str, year: str) -> list[cl_mod.Row]:
    work.mkdir(parents=True, exist_ok=True)
    rows = cl_mod.collect_rows(chapters)
    system, user = cl_mod.build_prompt(client, year, rows, departments)
    (work / "checklist_system.md").write_text(system, encoding="utf-8")
    (work / "checklist_user.md").write_text(user, encoding="utf-8")
    (work / "checklist_schema.json").write_text(json.dumps(cl_mod.SCHEMA, ensure_ascii=False, indent=1),
                                                encoding="utf-8")
    (work / "checklist_job.json").write_text(json.dumps({"client": client, "year": year,
                                                         "rows": [r.__dict__ for r in rows]},
                                                        ensure_ascii=False, indent=1), encoding="utf-8")
    return rows


def checklist_build(work: Path, answer: Path | None = None) -> cl_mod.Checklist:
    job = json.loads((work / "checklist_job.json").read_text(encoding="utf-8"))
    data = load_json_checked(answer or work / "checklist_answer.json", cl_mod.SCHEMA)
    cl = cl_mod.Checklist(job["client"], job["year"], data["items"], data["consultant_only"],
                          [cl_mod.Row(**r) for r in job["rows"]])
    cl.problems = cl_mod.validate(cl)
    return cl
