"""把 results.jsonl 汇总成一张能看的表：通过率 + 置信区间 + 轮数分布。

为什么必须有它：前面十几轮我一直在报"2/3""4/5""9/15"，这些数字被反复误读。
4/5 和 9/15 看起来差很多，其实 4/5 的 95% 区间是 38%–96%——什么结论都撑不住。
**不写区间就报通过率，等于用一个自己也不知道有多宽的数去下结论。**

用法：
  python lab/summarize.py
  python lab/summarize.py --json results.jsonl --task t5_parser
"""
import argparse
import json
import math
import statistics
from collections import defaultdict
from pathlib import Path


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson 区间。比 k/n ± 1.96*sqrt(p(1-p)/n) 靠谱：小样本、0 或 1 都不会算出负数。"""
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    m = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    # 夹到 [0, 1]：Wilson 本身不会越界，但浮点误差会算出 -1e-17，
    # 格式化出来就是那个难看的 "-0%"。
    return (max(0.0, (c - m) / d), min(1.0, (c + m) / d))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", default="results.jsonl")
    ap.add_argument("--task", default=None, help="只看某个任务")
    args = ap.parse_args()

    path = Path(args.json)
    if not path.exists():
        print(f"没有 {path}。先跑几轮：python lab/evalrun.py --task t5_parser --runs 5")
        return 1

    rows = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue

    if args.task:
        rows = [r for r in rows if r.get("task") == args.task]
    if not rows:
        print("这个筛选条件下没有记录。")
        return 1

    # 按 (任务, 通道) 分组：通道不同不能混在一起算通过率
    groups = defaultdict(list)
    for r in rows:
        cfg = []
        if r.get("native"):
            cfg.append("native")
        if r.get("repo_map"):
            cfg.append("+map")
        if r.get("stack"):
            cfg.append("+stack")
        if r.get("exec_trace"):
            cfg.append("+exec")
        if r.get("read_gate"):
            cfg.append("+gate")
        if r.get("offpath"):
            cfg.append("+offpath")
        if r.get("exec_first"):
            cfg.append("+first")
        if r.get("noop_gate"):
            cfg.append("+noop")
        if r.get("arm"):
            cfg.append(f'@{r["arm"]}')
        key = (r.get("task"), " ".join(cfg) or "text")
        groups[key].append(r)

    print(f"共 {len(rows)} 次运行，来自 {path}\n")
    print("| 任务 | 配置 | n | 通过 | 通过率 | 95% 区间 | 轮数(中位/最大) | 秒/轮 | 电源 |")
    print("|---|---|---|---|---|---|---|---|---|")

    for (task, chan), rs in sorted(groups.items()):
        n = len(rs)
        k = sum(1 for r in rs if r.get("passed"))
        lo, hi = wilson(k, n)
        turns = [r.get("turns") or 0 for r in rs]
        spt = [r.get("secs_per_turn") or 0 for r in rs if r.get("secs_per_turn")]
        powers = {r.get("power", "?") for r in rs}
        pw = "/".join(sorted(powers))
        probe = " 🔬" if any(r.get("probe") for r in rs) else ""
        print(f"| {task}{probe} | {chan} | {n} | {k} | **{k / n:.0%}** | "
              f"{lo:.0%}–{hi:.0%} | {statistics.median(turns):.0f} / {max(turns)} | "
              f"{(statistics.mean(spt) if spt else 0):.1f}s | {pw} |")

    # 区间宽度直接告诉你"这个数能不能拿去下结论"
    print("\n读数纪律：")
    print("- 区间跨了 50%，说明样本还不够，任何对比都可能是噪声。n=5 基本都跨。")
    print("- 想比较两个配置，各跑 n≥10，且**区间不重叠**才算有差别。")
    print("- 电源那一栏不是 AC 时，秒/轮 不能和别的批次比（电池下会慢 3-4 倍）。")

    mixed = [g for g in groups.values() if len({r.get("power") for r in g}) > 1]
    if mixed:
        print("\n⚠ 有分组里混了不同电源状态，耗时数字不可比。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
