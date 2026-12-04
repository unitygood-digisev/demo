"""優樂地 API 專案共用模組：呼叫 Claude、記錄 token 與花費。

金鑰只從環境變數讀取（ANTHROPIC_API_KEY，或 `ant auth login` 的設定檔），
不寫進任何檔案。
"""
from __future__ import annotations

import csv
import json
import os
from datetime import datetime
from pathlib import Path

import anthropic

ROOT = Path(__file__).resolve().parent
PROMPTS = ROOT / "prompts"
LOGS = ROOT / "logs"
COST_LOG = LOGS / "cost_log.csv"
PRICING_FILE = PROMPTS / "pricing.json"

COST_FIELDS = [
    "time", "task", "model", "served_model", "batch",
    "input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens",
    "cost_usd", "request_id",
]

_client: anthropic.Anthropic | None = None


def get_client() -> anthropic.Anthropic:
    global _client
    if _client is None:
        # 不帶參數：SDK 依序讀 ANTHROPIC_API_KEY → ANTHROPIC_AUTH_TOKEN → ant 登入設定檔
        _client = anthropic.Anthropic()
    return _client


# ---------- 定價與花費 ----------

def load_pricing() -> dict:
    with open(PRICING_FILE, encoding="utf-8") as f:
        return json.load(f)


def estimate_cost(model: str, input_tokens: int, cache_read: int, cache_write: int,
                  output_tokens: int, batch: bool = False, pricing: dict | None = None) -> float:
    """依 prompts/pricing.json（每百萬 token 美元）估算花費。單價為 0 時回傳 0。"""
    pricing = pricing or load_pricing()
    p = pricing.get("models", {}).get(model)
    if p is None:
        return 0.0
    cost = (
        input_tokens * p.get("input", 0)
        + cache_read * p.get("cache_read", 0)
        + cache_write * p.get("cache_write_5m", 0)
        + output_tokens * p.get("output", 0)
    ) / 1_000_000
    if batch:
        cost *= pricing.get("batch_discount", 0.5)
    return round(cost, 6)


def log_usage(task: str, model: str, usage, *, batch: bool = False,
              served_model: str = "", request_id: str = "") -> float:
    """把一次呼叫的用量追加寫入 logs/cost_log.csv，回傳估計花費（美元）。

    usage 可以是 SDK 的 Usage 物件，也可以是同欄位的 dict。
    """
    get = (lambda k: usage.get(k) or 0) if isinstance(usage, dict) else (lambda k: getattr(usage, k, 0) or 0)
    inp, cr, cw, out = (get("input_tokens"), get("cache_read_input_tokens"),
                        get("cache_creation_input_tokens"), get("output_tokens"))
    # 實際服務的模型若因 fallback 不同，依實際模型計價
    price_model = served_model or model
    cost = estimate_cost(price_model, inp, cr, cw, out, batch=batch)
    LOGS.mkdir(parents=True, exist_ok=True)
    new_file = not COST_LOG.exists()
    with open(COST_LOG, "a", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COST_FIELDS)
        if new_file:
            w.writeheader()
        w.writerow({
            "time": datetime.now().isoformat(timespec="seconds"),
            "task": task, "model": model, "served_model": served_model or model,
            "batch": int(batch),
            "input_tokens": inp, "cache_read_tokens": cr, "cache_write_tokens": cw,
            "output_tokens": out, "cost_usd": cost, "request_id": request_id,
        })
    return cost


# ---------- 呼叫 Claude ----------

def cached_system(system: str) -> list[dict]:
    """把 system 包成開啟 prompt caching 的區塊。"""
    return [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]


def call_claude(model: str, system: str, user, max_tokens: int, *,
                task: str = "adhoc", effort: str | None = None,
                fallback: bool = True) -> tuple[str, object]:
    """呼叫 Claude，system 開啟 prompt caching，並寫入 cost_log.csv。

    user 可以是字串或 content block 清單（例如 PDF document 區塊）。
    回傳 (文字內容, 完整 response)。
    fallback=True 時開啟伺服器端 fallback：模型因安全分類拒答時改由替代模型回答，
    實際模型記在 served_model 欄位。
    """
    client = get_client()
    kwargs: dict = dict(
        model=model,
        max_tokens=max_tokens,
        system=cached_system(system),
        messages=[{"role": "user", "content": user}],
    )
    if effort:
        kwargs["output_config"] = {"effort": effort}

    if fallback:
        resp = client.beta.messages.create(
            betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs)
    else:
        resp = client.messages.create(**kwargs)

    cost = log_usage(task, model, resp.usage, served_model=getattr(resp, "model", model),
                     request_id=getattr(resp, "id", ""))
    if resp.stop_reason == "refusal":
        raise RuntimeError(f"模型拒答（refusal），已記錄花費 ${cost}")
    text = "".join(b.text for b in resp.content if b.type == "text")
    return text, resp


def parse_json_output(text: str):
    """從模型輸出取出 JSON（容許前後有 ``` 圍欄）。"""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t
        t = t.rsplit("```", 1)[0]
    start = min([i for i in (t.find("{"), t.find("[")) if i >= 0], default=0)
    return json.loads(t[start:])


if __name__ == "__main__":
    # 10 token 測試呼叫：確認金鑰可用、cost_log.csv 可寫入
    text, resp = call_claude("claude-sonnet-5-5", "回答只用一個詞。", "說 OK", 10,
                             task="step1_test", effort="low")
    print("回應：", text)
    print("用量：", resp.usage)
    print("已寫入", COST_LOG)
