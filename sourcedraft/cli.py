"""溯稿 SourceDraft command line.

  sourcedraft draft   --past 往年.docx --survey 自收表.docx [...]   產出初稿
  sourcedraft prompt  --past ... --survey ...                         只輸出組好的提示詞（貼到 Dify / Claude Project）
  sourcedraft verify  初稿.md --sources 往年.docx 自收表.docx         對既有初稿跑 Step 3 檢核
  sourcedraft demo                                                     離線跑內建範例（不呼叫 API）
  sourcedraft manual prepare|facts|check|finish …                      對話模式：Claude 在對話中擔任模型，其餘由程式執行
  sourcedraft manual checklist-prepare|checklist-finish …              對話模式的客戶補件清單
  sourcedraft serve                                                    啟動網頁介面
  sourcedraft adduser 帳號                                             新增／重設網頁登入帳號
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import facts as facts_mod
from .ingest import load_many
from .pipeline import MODES, DraftInputs, ReplayLLM, build_step1, build_step2, run
from .verify import verify

EXAMPLE_DIR = Path(__file__).resolve().parent.parent / "examples" / "q12_training"


def _modes(value: str) -> tuple[str, ...]:
    return MODES if value == "both" else (value,)


def _inputs(args: argparse.Namespace) -> DraftInputs:
    instructions = args.instructions or ""
    if args.instructions_file:
        instructions = Path(args.instructions_file).read_text(encoding="utf-8")
    return DraftInputs(
        past_year_final_section=load_many([Path(p) for p in args.past]),
        current_year_survey_data=load_many([Path(p) for p in args.survey]),
        special_instructions=instructions,
        client=args.client, year=args.year, chapter=args.chapter,
        reference=load_many([Path(p) for p in args.reference]) if getattr(args, "reference", None) else "",
    )


def _add_input_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--past", nargs="+", required=True, help="往年完稿章節（docx/pdf/md/txt，可多檔）")
    p.add_argument("--survey", nargs="+", required=True, help="當年自收表（docx/xlsx/pdf/md/txt，可多檔）")
    p.add_argument("--instructions", default="", help="補充要求／特殊披露重點")
    p.add_argument("--instructions-file", help="補充要求檔案")
    p.add_argument("--reference", nargs="*", default=[],
                   help="寫作範本（他院報告書），只參考架構與語氣，不得引用其數字與事實")
    p.add_argument("--client", default="客戶", help="客戶簡稱，用於檔名")
    p.add_argument("--year", default="", help="報導年度，用於檔名")
    p.add_argument("--chapter", default="章節", help="章節代號，例如 CH5永續職場")
    p.add_argument("--mode", choices=["internal", "client", "both"], default="internal")


def _print_run(result) -> int:
    worst = 0
    if result.fact_sheet is not None:
        fs = result.fact_sheet
        print(f"Step 1：{len(fs.facts)} 筆數值、{len(fs.calcs)} 筆計算、{len(fs.gaps)} 個缺口、{len(fs.flags)} 個檢核旗標")
    for d in result.drafts:
        r = d.report
        print(f"[{d.mode}] Step 3 檢核：錯誤 {len(r.errors)}、警示 {len(r.warnings)}")
        for f in r.errors:
            print(f"   ❌ {f.check}：{f.detail}")
        for key, path in d.files.items():
            print(f"   {key:8s} → {path}")
        worst = max(worst, 1 if r.errors else 0)
    for key, path in result.files.items():
        print(f"{key:12s} → {path}")
    return worst


def cmd_draft(args: argparse.Namespace) -> int:
    from .llm import ClaudeLLM, LLMError

    llm = ClaudeLLM(model=args.model, effort=args.effort)
    try:
        step1 = json.loads(Path(args.facts).read_text(encoding="utf-8")) if args.facts else None
        result = run(_inputs(args), llm, Path(args.out), _modes(args.mode), use_fact_sheet=not args.no_fact_sheet,
                     step1_data=step1)
    except LLMError as exc:
        print(f"失敗：{exc}", file=sys.stderr)
        return 2
    code = _print_run(result)
    for u in llm.usage:
        print(f"usage: {u}")
    return code


def cmd_prompt(args: argparse.Namespace) -> int:
    inputs = _inputs(args)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    s1_sys, s1_user = build_step1(inputs)
    (out / "step1_system.md").write_text(s1_sys, encoding="utf-8")
    (out / "step1_user.md").write_text(s1_user, encoding="utf-8")
    for mode in _modes(args.mode):
        system, user = build_step2(inputs, mode, None)
        (out / f"step2_system_{mode}.md").write_text(system, encoding="utf-8")
    print(f"提示詞已輸出至 {out}（step2 為單次呼叫版，未含程式驗算事實表）")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    draft = Path(args.draft).read_text(encoding="utf-8")
    sources = load_many([Path(p) for p in args.sources]) if args.sources else ""
    sheet = None
    if args.facts:
        sheet = facts_mod.compute(json.loads(Path(args.facts).read_text(encoding="utf-8")))
    report = verify(draft, args.mode, sources, sheet)
    print(report.to_markdown())
    return 1 if report.errors else 0


def cmd_demo(args: argparse.Namespace) -> int:
    ex = EXAMPLE_DIR
    data = json.loads((ex / "input.json").read_text(encoding="utf-8"))
    inputs = DraftInputs(data["past_year_final_section"], data["current_year_survey_data"],
                         data["special_instructions"], client="範例公司", year="2025", chapter="3.2員工培育與發展")
    llm = ReplayLLM(json.loads((ex / "reference_step1.json").read_text(encoding="utf-8")),
                    {"internal": (ex / "reference_draft_internal.md").read_text(encoding="utf-8"),
                     "client": (ex / "reference_draft_client.md").read_text(encoding="utf-8")})
    print("（離線示範：Step 1／Step 2 使用內建參考輸出（人工撰寫的驗收樣本），計算與檢核為實際執行）")
    return _print_run(run(inputs, llm, Path(args.out), MODES))


def _write_checklist(cl, args: argparse.Namespace) -> int:
    from . import checklist
    from .export_docx import markdown_to_docx
    from .naming import build_stem

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = build_stem(out, cl.client, cl.year, "", "", doc_type="客戶補件清單")
    (out / f"{stem}.json").write_text(json.dumps(checklist.to_json(cl), ensure_ascii=False, indent=1), encoding="utf-8")
    md = checklist.to_markdown(cl, due=args.due, stage=args.stage)
    (out / f"{stem}.md").write_text(md, encoding="utf-8")
    markdown_to_docx(md, out / f"{stem}.docx", title=f"{cl.client} 補件清單")
    checklist.to_xlsx(cl, out / f"{stem}_追蹤表.xlsx")
    print(f"附錄 {len(cl.rows)} 列 → 補件 {len(cl.items)} 項、顧問自行處理 {len(cl.consultant_only)} 列")
    for p in cl.problems:
        print(f"   ❌ {p}")
    print(f"輸出：{out / stem}.docx／.md／.json／_追蹤表.xlsx")
    return 1 if cl.problems else 0


def _chapters(values: list[str]) -> list[tuple[str, Path]]:
    return [(c.split("=", 1)[0], Path(c.split("=", 1)[1])) for c in values]


def cmd_checklist(args: argparse.Namespace) -> int:
    from . import checklist
    from .llm import ClaudeLLM, LLMError

    depts = dict(d.split("=", 1) for d in args.dept)
    llm = ClaudeLLM(model=args.model, effort=args.effort)
    try:
        cl = checklist.run(args.client, args.year, _chapters(args.chapter), depts, llm)
    except LLMError as exc:
        print(f"失敗：{exc}", file=sys.stderr)
        return 2
    code = _write_checklist(cl, args)
    for u in llm.usage:
        print(f"usage: {u}")
    return code


def cmd_book(args: argparse.Namespace) -> int:
    from .export_docx import markdown_to_docx
    from .naming import build_stem

    parts = [Path(args.cover).read_text(encoding="utf-8").strip()] if args.cover else []
    parts += [Path(c).read_text(encoding="utf-8").strip() for c in args.chapters]
    md = "\n\n---\n\n".join(parts) + "\n"
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stem = build_stem(out, args.client, args.year, "", args.mode, doc_type=f"{args.stage}全書")
    (out / f"{stem}.md").write_text(md, encoding="utf-8")
    markdown_to_docx(md, out / f"{stem}.docx", title=f"{args.client} {args.year} 永續報告書 {args.stage}")
    print(f"{len(parts)} 份合併 → {out / stem}.docx／.md")
    return 0


# ---- manual mode: Claude in a chat answers the prompts, the program does everything else

def _manual_errors(fn):
    def wrapper(args: argparse.Namespace) -> int:
        from .manual import SchemaError
        try:
            return fn(args)
        except (SchemaError, FileNotFoundError, ValueError) as exc:
            print(f"失敗：{exc}", file=sys.stderr)
            return 2
    return wrapper


@_manual_errors
def cmd_manual_prepare(args: argparse.Namespace) -> int:
    from . import manual

    instructions = args.instructions or ""
    if args.instructions_file:
        instructions = Path(args.instructions_file).read_text(encoding="utf-8")
    work = Path(args.work)
    inputs = manual.prepare(work, [Path(p) for p in args.past], [Path(p) for p in args.survey], instructions,
                            [Path(p) for p in args.reference], args.client, args.year, args.chapter,
                            _modes(args.mode))
    print(f"讀入：往年完稿 {len(inputs.past_year_final_section)} 字、自收表 {len(inputs.current_year_survey_data)} 字"
          + (f"、寫作範本 {len(inputs.reference)} 字" if inputs.reference else ""))
    print(f"下一步（Step 1）：依 {work / 'step1_system.md'} 的規則讀 {work / 'step1_user.md'}，"
          f"輸出符合 {work / 'step1_schema.json'} 的 JSON，存成 {work / 'step1.json'}，再執行 manual facts")
    return 0


@_manual_errors
def cmd_manual_facts(args: argparse.Namespace) -> int:
    from . import manual

    work = Path(args.work)
    sheet = manual.facts(work)
    print(f"Step 1：{len(sheet.facts)} 筆數值、{len(sheet.calcs)} 筆計算、{len(sheet.gaps)} 個缺口、"
          f"{len(sheet.flags)} 個檢核旗標")
    for c in sheet.calcs:
        if c.error:
            print(f"   ⚠ {c.id} 無法計算：{c.error}")
    _, modes = manual.load_inputs(work)
    for mode in modes:
        print(f"下一步（Step 2）：以 {work / f'step2_system_{mode}.md'} 為系統指示、"
              f"{work / f'step2_user_{mode}.md'} 為使用者訊息，寫出章節初稿存成 {work / f'draft_{mode}.md'}")
    print("全部寫完後執行 manual check（只檢核）或 manual finish（檢核並輸出檔案）")
    return 0


@_manual_errors
def cmd_manual_check(args: argparse.Namespace) -> int:
    from . import manual

    worst = 0
    for mode, report in manual.check(Path(args.work)).items():
        print(f"## [{mode}]")
        print(report.to_markdown())
        worst = max(worst, 1 if report.errors else 0)
    return worst


@_manual_errors
def cmd_manual_finish(args: argparse.Namespace) -> int:
    from . import manual

    return _print_run(manual.finish(Path(args.work), Path(args.out)))


@_manual_errors
def cmd_manual_checklist_prepare(args: argparse.Namespace) -> int:
    from . import manual

    work = Path(args.work)
    rows = manual.checklist_prepare(work, _chapters(args.chapter), dict(d.split("=", 1) for d in args.dept),
                                    args.client, args.year)
    print(f"附錄共 {len(rows)} 列")
    print(f"下一步：依 {work / 'checklist_system.md'} 的規則讀 {work / 'checklist_user.md'}，"
          f"輸出符合 {work / 'checklist_schema.json'} 的 JSON，存成 {work / 'checklist_answer.json'}，"
          "再執行 manual checklist-finish")
    return 0


@_manual_errors
def cmd_manual_checklist_finish(args: argparse.Namespace) -> int:
    from . import manual

    return _write_checklist(manual.checklist_build(Path(args.work)), args)


def cmd_catalog_build(args: argparse.Namespace) -> int:
    from . import catalog

    items = []
    for f in args.listing:
        data = json.loads(Path(f).read_text(encoding="utf-8"))
        items += data["files"] if isinstance(data, dict) else data
    roots = json.loads(Path(args.roots).read_text(encoding="utf-8"))
    entries = catalog.build(items, roots)
    catalog.write_csv(entries, Path(args.out))
    for row in catalog.summarize(entries):
        print(row)
    print(f"{len(entries)} 個檔案 → {args.out}")
    return 0


def cmd_catalog_suggest(args: argparse.Namespace) -> int:
    from . import catalog

    entries = catalog.read_csv(Path(args.catalog))
    for role, found in catalog.suggest(entries, args.client, args.year).items():
        print(f"【{role}】{len(found)} 個候選")
        for e in found[: args.top]:
            print(f"  {e.modified}  {e.path}／{e.title}  {e.url}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    import os

    import uvicorn

    from .auth import load_users

    if not load_users():
        if args.host in ("127.0.0.1", "localhost", "::1"):
            os.environ["SOURCEDRAFT_ALLOW_NO_AUTH"] = "1"
            print("未設定帳號：僅限本機使用、不需登入。要給團隊用請先 sourcedraft adduser 並設定 SOURCEDRAFT_USERS_FILE。")
        else:
            print("未設定帳號，網頁會拒絕所有請求。請先執行 sourcedraft adduser <帳號> 並設定 SOURCEDRAFT_USERS_FILE。",
                  file=sys.stderr)
    uvicorn.run("sourcedraft.web:app", host=args.host, port=args.port, proxy_headers=True)
    return 0


def cmd_adduser(args: argparse.Namespace) -> int:
    import getpass
    import os

    from .auth import hash_password

    path = Path(args.users_file or os.environ.get("SOURCEDRAFT_USERS_FILE") or "users.txt")
    password = getpass.getpass(f"設定 {args.name} 的密碼：")
    if len(password) < 10:
        print("密碼至少 10 個字元", file=sys.stderr)
        return 1
    if getpass.getpass("再輸入一次：") != password:
        print("兩次輸入不一致", file=sys.stderr)
        return 1
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    lines = [ln for ln in lines if not ln.startswith(args.name + ":")]
    lines.append(f"{args.name}:{hash_password(password)}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    print(f"已寫入 {path}（同名帳號會被覆蓋，即重設密碼）")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sourcedraft", description="溯稿 SourceDraft：永續報告書初稿產線")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("draft", help="產出章節初稿")
    _add_input_args(p)
    p.add_argument("--out", default="output")
    p.add_argument("--model", default=None)
    p.add_argument("--effort", default=None, choices=["low", "medium", "high", "xhigh", "max"])
    p.add_argument("--no-fact-sheet", action="store_true", help="略過 Step 1 程式驗算，只用 v2 提示詞單次起草")
    p.add_argument("--facts", help="沿用先前產出的事實表 JSON，略過 Step 1 只重新起草（例如事實表經人工修正後）")
    p.set_defaults(func=cmd_draft)

    p = sub.add_parser("prompt", help="輸出組好的提示詞，不呼叫 API")
    _add_input_args(p)
    p.add_argument("--out", default="output/prompts")
    p.set_defaults(func=cmd_prompt)

    p = sub.add_parser("verify", help="對既有初稿跑 Step 3 檢核")
    p.add_argument("draft")
    p.add_argument("--mode", choices=list(MODES), default="internal")
    p.add_argument("--sources", nargs="*", help="輸入物料（用於數值溯源比對）")
    p.add_argument("--facts", help="Step 1 事實表 JSON")
    p.set_defaults(func=cmd_verify)

    p = sub.add_parser("demo", help="離線跑內建範例")
    p.add_argument("--out", default="output/demo")
    p.set_defaults(func=cmd_demo)

    p = sub.add_parser("serve", help="啟動網頁介面")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("checklist", help="由顧問版初稿附錄產出客戶補件清單（Word＋追蹤表）")
    p.add_argument("--chapter", nargs="+", required=True, help="章節代號=顧問版初稿.md，例如 CH4=初稿CH4.md")
    p.add_argument("--dept", nargs="*", default=[], help="章節代號=建議部室，例如 CH4=醫療部、護理部")
    p.add_argument("--client", required=True)
    p.add_argument("--year", required=True)
    p.add_argument("--due", default="", help="回覆期限，例如 2026/12/5")
    p.add_argument("--stage", default="初稿", help="稿件階段，用於清單開頭文字（初稿、次稿…）")
    p.add_argument("--out", default="output")
    p.add_argument("--model", default=None)
    p.add_argument("--effort", default=None, choices=["low", "medium", "high", "xhigh", "max"])
    p.set_defaults(func=cmd_checklist)

    p = sub.add_parser("book", help="把審閱說明與各章初稿依序合併成全書 Word")
    p.add_argument("chapters", nargs="+", help="各章 md，依章節順序")
    p.add_argument("--cover", help="放在最前面的審閱說明 md")
    p.add_argument("--client", required=True)
    p.add_argument("--year", required=True)
    p.add_argument("--stage", default="初稿", help="初稿、次稿…，用於檔名與標題")
    p.add_argument("--mode", default="internal")
    p.add_argument("--out", default="output")
    p.set_defaults(func=cmd_book)

    p = sub.add_parser("manual", help="對話模式：模型步驟由 Claude（對話中）完成，計算、檢核與輸出由程式執行")
    msub = p.add_subparsers(dest="manual_cmd", required=True)
    q = msub.add_parser("prepare", help="讀入檔案並寫出 Step 1 提示詞")
    _add_input_args(q)
    q.add_argument("--work", required=True, help="工作資料夾")
    q.set_defaults(func=cmd_manual_prepare)
    q = msub.add_parser("facts", help="檢查 step1.json、程式驗算事實表並寫出 Step 2 提示詞")
    q.add_argument("work")
    q.set_defaults(func=cmd_manual_facts)
    q = msub.add_parser("check", help="對 draft_<mode>.md 跑 Step 3 檢核（不輸出檔案）")
    q.add_argument("work")
    q.set_defaults(func=cmd_manual_check)
    q = msub.add_parser("finish", help="Step 3 檢核並輸出 docx／md／檢核報告／事實表（與 draft 指令相同）")
    q.add_argument("work")
    q.add_argument("--out", default="output")
    q.set_defaults(func=cmd_manual_finish)
    q = msub.add_parser("checklist-prepare", help="收集附錄列並寫出補件清單提示詞")
    q.add_argument("--chapter", nargs="+", required=True, help="章節代號=顧問版初稿.md")
    q.add_argument("--dept", nargs="*", default=[], help="章節代號=建議部室")
    q.add_argument("--client", required=True)
    q.add_argument("--year", required=True)
    q.add_argument("--work", required=True)
    q.set_defaults(func=cmd_manual_checklist_prepare)
    q = msub.add_parser("checklist-finish", help="檢查 checklist_answer.json 並輸出補件清單（與 checklist 指令相同）")
    q.add_argument("work")
    q.add_argument("--due", default="")
    q.add_argument("--stage", default="初稿")
    q.add_argument("--out", default="output")
    q.set_defaults(func=cmd_manual_checklist_finish)

    p = sub.add_parser("catalog", help="專案索引：建立索引、依客戶與年度找輸入檔")
    csub = p.add_subparsers(dest="catalog_cmd", required=True)
    q = csub.add_parser("build", help="由 Drive 檔案清單（JSON）建立索引 CSV")
    q.add_argument("listing", nargs="+", help="Drive 檔案清單 JSON（files 陣列）")
    q.add_argument("--roots", required=True, help="JSON：客戶根資料夾 ID → 客戶名稱")
    q.add_argument("--out", default="catalog.csv")
    q.set_defaults(func=cmd_catalog_build)
    q = csub.add_parser("suggest", help="依客戶與報導年度列出建議的往年完稿、自收表、查證意見")
    q.add_argument("catalog")
    q.add_argument("--client", required=True)
    q.add_argument("--year", required=True, help="本次報導年度，例如 2026")
    q.add_argument("--top", type=int, default=10)
    q.set_defaults(func=cmd_catalog_suggest)

    p = sub.add_parser("adduser", help="新增或重設網頁登入帳號")
    p.add_argument("name")
    p.add_argument("--users-file", help="帳號檔路徑（預設 SOURCEDRAFT_USERS_FILE 或 users.txt）")
    p.set_defaults(func=cmd_adduser)

    args = parser.parse_args(argv)
    if getattr(args, "model", "x") is None:
        from .llm import DEFAULT_MODEL
        args.model = DEFAULT_MODEL
    if getattr(args, "effort", "x") is None:
        from .llm import DEFAULT_EFFORT
        args.effort = DEFAULT_EFFORT
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
