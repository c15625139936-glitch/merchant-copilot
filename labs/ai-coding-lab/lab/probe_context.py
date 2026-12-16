"""P2 第二个主题的读数器：上下文预算到底在哪一刻被撑破（不跑模型）。

为什么是这个问题
--------------
t6 那十局全是 15–24 轮，而 `compact()` 的预算是**按字符**算的（`budget=24000`，
`size()` 只做 `len(content)` 求和），模型的上下文却是**按 token** 算的（`num_ctx`）。
24000 个字符的中文大约 12–15k token：如果 `num_ctx` 是 8192，那压缩阈值设在容量的
**两倍以上**——压缩永远来不及触发，先发生的是 Ollama 对 prompt 的静默截断
（截掉的是最前面，也就是 system prompt 和任务目标）。

这个不一致不需要模型就能量：轨迹里每一轮的 assistant 文本和 observation 文本都在，
把它们按轮累加，就能算出"第几轮越过了 num_ctx"。

用法
----
    python lab/probe_context.py                     # 按 num_ctx=8192 估
    python lab/probe_context.py --num-ctx 16384     # 你实际设在 Modelfile/环境里的值
    python lab/probe_context.py --task t6_report --arm best

读法：`越线轮` 是估计 token 首次超过 num_ctx 的轮次。若它普遍 **小于** 那一局的轮数，
说明后半程一直在被截断的上下文里跑；若普遍是 `-`（从没越线）而 `峰字符` 已远超
24000，说明压缩在正常工作、只是压缩点设得偏高。两种情况的处置完全不同。
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE.parent / "traces"

# 字符→token 的粗估。qwen 系对中文大约 1 token ≈ 1.1–1.6 字符，对代码/英文 ≈ 3–4 字符。
# 取 1.6 是保守值：宁可低估 token 数，也不要虚报"你早就超了"。
CHARS_PER_TOKEN = 1.6

TOOL = re.compile(r"<tool>(.*?)</tool>", re.S)


def _est_tokens(chars: int) -> int:
    return int(chars / CHARS_PER_TOKEN)


def _scan(trace, num_ctx: int, budget_chars: int):
    """按轮累加可见文本，返回峰值与首次越线的轮次。"""
    by_turn = {}
    for t in trace:
        if not isinstance(t, dict):
            continue
        if t.get("type") not in ("assistant", "observation"):
            continue
        turn = t.get("turn") or 0
        by_turn[turn] = by_turn.get(turn, 0) + len(t.get("text") or "")

    if not by_turn:
        return None

    real = [t for t in trace if isinstance(t, dict) and t.get("type") == "compact"]
    cum = 0
    peak = 0
    cross_turn = None
    compacted_at = None
    for turn in sorted(by_turn):
        cum += by_turn[turn]
        peak = max(peak, cum)
        if cross_turn is None and _est_tokens(cum) > num_ctx:
            cross_turn = turn
        if compacted_at is None and cum > budget_chars:
            compacted_at = turn
    # 有真实压缩事件时以事件为准：估算是按可见文本累加的，不含 system prompt 与工具说明，
    # 所以会出现"实压=1 但估算没到预算"的情况（r0）。两个数打架时，事件是证据，估算是猜测。
    if real:
        compacted_at = min((t.get("turn") or 0) for t in real)
    return {
        "real_compact": len(real),
        "last_turn": max(by_turn),
        "peak_chars": peak,
        "peak_tokens": _est_tokens(peak),
        "cross_turn": cross_turn,
        "compact_turn": compacted_at,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="从 traces/ 估上下文预算越线点（不跑模型）")
    ap.add_argument("--task", default=None)
    ap.add_argument("--arm", default=None)
    ap.add_argument("--dir", default=None)
    ap.add_argument("--num-ctx", type=int, default=8192, help="模型实际上下文（模型/环境里的 num_ctx）")
    ap.add_argument("--budget", type=int, default=None,
                    help="agent 的压缩预算（字符）。默认按 num_ctx 推导：num_ctx×0.6×1.6")
    args = ap.parse_args()
    if args.budget is None:
        # 必须和 agent.token_budget_chars 保持一致，否则读数器报的预算和实际跑的不是一个数
        from agent import token_budget_chars
        args.budget = token_budget_chars(args.num_ctx)

    archive = Path(args.dir).expanduser() if args.dir else ARCHIVE
    if not archive.exists():
        print(f"没有归档目录：{archive}")
        return 1

    rows = []
    skipped = 0
    for f in sorted(archive.glob("*.json")):
        stem = f.stem
        if "__" not in stem:
            continue
        task, arm, run = (stem.split("__") + ["", ""])[:3]
        if args.task and task != args.task:
            continue
        if args.arm and arm != args.arm:
            continue
        try:
            trace = json.loads(f.read_text())
        except (json.JSONDecodeError, OSError):
            skipped += 1
            continue
        if not isinstance(trace, list):
            skipped += 1
            continue
        s = _scan(trace, args.num_ctx, args.budget)
        if not s:
            skipped += 1
            continue
        s.update({"task": task, "arm": arm, "run": run})
        rows.append(s)

    if not rows:
        print("没有可读的归档。")
        return 1

    print(f"假设 num_ctx={args.num_ctx}  token≈字符/{CHARS_PER_TOKEN}（保守低估）")
    print(f"     压缩预算={args.budget} 字符（agent 内部按字符算）\n")
    print(f"{'任务':<13}{'臂':<10}{'局':>4}{'末轮':>5}{'峰字符':>8}{'峰token':>8}"
          f"{'压缩轮':>7}{'越线轮':>7}{'实压':>5}")
    print("-" * 66)
    for r in sorted(rows, key=lambda r: (r["task"], r["arm"], r["run"])):
        ct = "-" if r["compact_turn"] is None else str(r["compact_turn"])
        xt = "-" if r["cross_turn"] is None else str(r["cross_turn"])
        print(f"{r['task']:<13}{r['arm']:<10}{r['run']:>4}{r['last_turn']:>5}"
              f"{r['peak_chars']:>8}{r['peak_tokens']:>8}{ct:>7}{xt:>7}{r['real_compact']:>5}")

    n = len(rows)
    crossed = [r for r in rows if r["cross_turn"] is not None]
    compacted = [r for r in rows if r["compact_turn"] is not None]
    print()
    print(f"共 {n} 局" + (f"（{skipped} 个文件读不懂，已跳过）" if skipped else ""))
    print(f"  估计 token 越过 num_ctx：{len(crossed)} 局（{len(crossed) / n:.0%}）")
    print(f"  字符越过压缩预算 {args.budget}：{len(compacted)} 局（{len(compacted) / n:.0%}）")
    if crossed and compacted:
        earlier = sum(1 for r in crossed
                      if r["compact_turn"] is None
                      or (r["cross_turn"] and r["cross_turn"] < r["compact_turn"]))
        print(f"  其中「先越 num_ctx、之后才轮到压缩触发」（或压缩从未触发）的：{earlier} 局")
        print("    → 这些局的后半程是在被静默截断的上下文里跑的，压缩阈值没起保护作用。")
    print(f"  峰值字符中位 {sorted(r['peak_chars'] for r in rows)[n // 2]}，"
          f"峰值 token 中位 {sorted(r['peak_tokens'] for r in rows)[n // 2]}")
    print(f"  轨迹里真实记录到的压缩次数合计：{sum(r['real_compact'] for r in rows)}"
          f"（'实压' 列；老归档没有这类事件，所以它只对改动之后的批次有效）")
    print("  注：重读同一个文件、重复 observation 会被累计，所以这是【上限估计】，不是精确计数。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
