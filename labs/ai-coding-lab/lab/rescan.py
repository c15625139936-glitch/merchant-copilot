"""从已归档的轨迹重算归因表 —— 不跑模型、不花一秒。

为什么需要它：2026-12-16 那批 `nonoop,best`，归因表上"闸拦"两行都是 0。
按读法第 1 条，这该判"干预没触发"。但实际上计数器只数了读后改闸的
「你还没看过」，而语义空改动闸的文案它根本不认识。于是 35 分钟的批次
给出了一张会把人引向**反向结论**的表。

两件事因此固定下来：

1. 归因表的口径只许有一处（`compare_arms.report`），rescan 复用同一个函数；
2. 任何"读数异常"先用 rescan 对着轨迹重算一次，再决定要不要重跑。
   trace 是原始证据，results.jsonl 是当时的解读；两者打架时以 trace 为准。
"""
import json
import sys
from pathlib import Path

from compare_arms import report  # noqa: E402  （同一套口径，混版本检查也在一起）
from evalrun import _trace_stats

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE.parent / "traces"
RESULTS = HERE.parent / "results.jsonl"
# 每个任务的目标测试：算"跑错了几次"要和它对账
TARGETS = {t["id"]: t.get("test") or ""
           for t in json.loads((HERE / "tasks.json").read_text())["tasks"]}


def main() -> int:
    tasks = [a for a in sys.argv[1:] if not a.startswith("-")]
    if "--arms" in sys.argv:
        arms = sys.argv[sys.argv.index("--arms") + 1].split(",")
    else:
        arms = None

    if not ARCHIVE.exists():
        print(f"没有归档目录 {ARCHIVE}；先跑一批，或从别处拷回 traces/")
        return 1

    rows: list[dict] = []
    seen: dict[tuple, dict] = {}
    if RESULTS.exists():
        for line in RESULTS.read_text().splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            seen[(r.get("task"), r.get("arm") or "", r.get("run"))] = r

    for f in sorted(ARCHIVE.glob("*__r*.json")):
        stem = f.name[: -len(".json")]
        try:
            task, arm, run = stem.rsplit("__", 2)
            run = int(run.lstrip("r"))
        except ValueError:
            continue
        if tasks and task not in tasks:
            continue
        if arms and arm not in arms:
            continue
        try:
            trace = json.loads(f.read_text())
        except json.JSONDecodeError:
            print(f"（跳过损坏的归档 {f.name}）")
            continue

        base = seen.get((task, arm, run)) or {}
        merged = dict(base)
        merged.update({"task": task, "arm": arm, "run": run})
        merged.setdefault("passed", False)
        merged.setdefault("turns", max((t.get("turn", 0) for t in trace), default=0))
        merged.update(_trace_stats(trace, TARGETS.get(task, "")))
        rows.append(merged)

    if not rows:
        print("归档里没有匹配的轨迹。")
        return 1

    # 同名臂跑过两遍时，同 (task, arm, run) 只认最后一个文件
    dedup: dict[tuple, dict] = {}
    for r in rows:
        dedup[(r["task"], r["arm"], r["run"])] = r
    rows = list(dedup.values())

    print(f"重算自 {ARCHIVE}（{len(rows)} 局轨迹；通过/轮数取自 results.jsonl，"
          "闸与到访取自 trace）")
    if not RESULTS.exists():
        print("⚠ 没有 results.jsonl：通过列全按 False 显示，只看闸与到访两列")
    print()
    report(rows, arms)
    return 0


if __name__ == "__main__":
    sys.exit(main())
