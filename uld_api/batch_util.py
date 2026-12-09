"""Message Batches API 共用工具：送出、等待、取回結果，並把用量寫進 cost_log.csv。

每次送出都存一份狀態檔（data/out/batches/{tag}.json），中斷後可用同一個 tag 接著取結果，
不會重複送出、重複付費。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
from anthropic.types.messages.batch_create_params import Request

from common import ROOT, cached_system, get_client, log_usage

STATE_DIR = ROOT / "data" / "out" / "batches"


def build_request(custom_id: str, model: str, system: str, user: str, max_tokens: int,
                  effort: str | None = None) -> Request:
    params = dict(
        model=model,
        max_tokens=max_tokens,
        system=cached_system(system),  # 同一份 system 開 prompt caching，每筆只付一次完整費用
        messages=[{"role": "user", "content": user}],
    )
    if effort:
        params["output_config"] = {"effort": effort}
    return Request(custom_id=custom_id, params=MessageCreateParamsNonStreaming(**params))


def submit(tag: str, requests: list[Request], meta: dict | None = None) -> str:
    """送出批次；若同 tag 已送過，直接回傳原批次 ID。"""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    state_file = STATE_DIR / f"{tag}.json"
    if state_file.exists():
        bid = json.loads(state_file.read_text(encoding="utf-8"))["batch_id"]
        print(f"批次 {tag} 已送出過（{bid}），不重送")
        return bid
    batch = get_client().messages.batches.create(requests=requests)
    state_file.write_text(json.dumps({"batch_id": batch.id, "n": len(requests),
                                      "created": batch.created_at.isoformat(), **(meta or {})},
                                     ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"已送出批次 {tag}：{batch.id}，{len(requests)} 筆")
    return batch.id


def wait(batch_id: str, poll: int = 60):
    client = get_client()
    while True:
        b = client.messages.batches.retrieve(batch_id)
        if b.processing_status == "ended":
            c = b.request_counts
            print(f"完成：成功 {c.succeeded}、錯誤 {c.errored}、取消 {c.canceled}、逾期 {c.expired}")
            return b
        print(f"  處理中（{b.request_counts.processing} 筆未完成），{poll} 秒後再查", flush=True)
        time.sleep(poll)


def collect(tag: str, task: str) -> dict[str, dict]:
    """取回結果：{custom_id: {"ok", "text", "stop_reason", "error"}}。

    用量只在第一次取回時記入 cost_log.csv（以 data/out/batches/{tag}.logged 標記）。
    """
    state_file = STATE_DIR / f"{tag}.json"
    state = json.loads(state_file.read_text(encoding="utf-8"))
    batch_id = state["batch_id"]
    wait(batch_id)
    logged_flag = STATE_DIR / f"{tag}.logged"
    do_log = not logged_flag.exists()
    out = {}
    for r in get_client().messages.batches.results(batch_id):
        res = r.result
        if res.type == "succeeded":
            msg = res.message
            if do_log:
                log_usage(task, msg.model, msg.usage, batch=True, request_id=msg.id)
            text = "".join(b.text for b in msg.content if b.type == "text")
            out[r.custom_id] = {"ok": msg.stop_reason == "end_turn", "text": text,
                                "stop_reason": msg.stop_reason, "error": ""}
        else:
            err = getattr(getattr(res, "error", None), "error", None)
            out[r.custom_id] = {"ok": False, "text": "", "stop_reason": res.type,
                                "error": getattr(err, "message", "") or res.type}
    if do_log:
        logged_flag.write_text(batch_id, encoding="utf-8")
    return out


def write_jsonl(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
