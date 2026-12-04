"""彙總 logs/cost_log.csv：依任務與模型列出 token 與花費，並顯示距離預算還剩多少。

用法：python cost_report.py [--recompute]
  --recompute  依目前 pricing.json 重新計算每列花費（適合先跑、後填單價的情況）
"""
import argparse
import csv
from collections import defaultdict

from common import COST_LOG, estimate_cost, load_pricing


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--recompute", action="store_true")
    args = ap.parse_args()

    pricing = load_pricing()
    budget = pricing.get("budget_usd", 100)
    if not COST_LOG.exists():
        print("尚無 cost_log.csv"); return

    zero_price = [m for m, p in pricing["models"].items() if not any(p.values())]
    if zero_price:
        print(f"⚠ pricing.json 尚未填單價：{', '.join(zero_price)}（花費會顯示 0）\n")

    agg = defaultdict(lambda: [0, 0, 0, 0, 0, 0.0])  # calls, in, cache_r, cache_w, out, cost
    with open(COST_LOG, encoding="utf-8") as f:
        for r in csv.DictReader(f):
            nums = [int(r[k] or 0) for k in ("input_tokens", "cache_read_tokens", "cache_write_tokens", "output_tokens")]
            if args.recompute:
                cost = estimate_cost(r.get("served_model") or r["model"], *nums,
                                     batch=r.get("batch") == "1", pricing=pricing)
            else:
                cost = float(r["cost_usd"] or 0)
            a = agg[(r["task"], r.get("served_model") or r["model"])]
            a[0] += 1
            for i, n in enumerate(nums):
                a[i + 1] += n
            a[5] += cost

    hdr = f"{'任務':<22}{'模型':<20}{'次數':>6}{'輸入':>12}{'快取讀':>12}{'快取寫':>12}{'輸出':>12}{'美元':>10}"
    print(hdr); print("-" * len(hdr))
    total = 0.0
    for (task, model), a in sorted(agg.items()):
        print(f"{task:<22}{model:<20}{a[0]:>6}{a[1]:>12,}{a[2]:>12,}{a[3]:>12,}{a[4]:>12,}{a[5]:>10.2f}")
        total += a[5]
    print("-" * len(hdr))
    print(f"總花費：${total:.2f}　預算：${budget:.2f}　剩餘：${budget - total:.2f}")


if __name__ == "__main__":
    main()
