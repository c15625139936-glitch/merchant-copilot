"""P2 的读数器：从归档里量「打转」，不跑模型。

为什么从这里开始
--------------
t6 跑了约 150 局、通过 4 次，最后一轮才看清它不是"找不到地方"，是
**红灯第一行就点名 fmt.py、它仍然去改 money.py**。这类失败在轨迹里留下的
痕迹不是"没到访"，而是这三种可数的动作：

- 振荡：同一文件上 A→B，再 B→A（`HALF_UP`→`HALF_EVEN`→改回来）
- 套娃：同一行反复往外叠（`.quantize().quantize().quantize()`）
- 改在不会被执行的文件上：编辑过的文件，从没出现在任何一次运行的真实执行路径里

这三件事都能从已有归档里数出来，**一次模型都不用调**。P2 第一个动作不该是
再投一轮 35 分钟，而是先把"打转"这件事变成一列数字——否则又会重演
"我以为瓶颈在这，修完发现不是"。

用法
----
    python lab/probe_loops.py                     # 所有任务、所有臂
    python lab/probe_loops.py --task t6_report
    python lab/probe_loops.py --arm best --top 5  # 只列最会打转的 5 局

读法：`改空` 那一列是重点。它 >0 表示这一局的编辑**全部**落在不会被执行的文件上，
这局的失败与"改得对不对"无关。`组` 列是振荡次数（A→B→A 才算，单纯改多次不算）。
"""
from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE.parent / "traces"

TOOL = re.compile(r"<tool>(.*?)</tool>", re.S)
# 执行路径行：`report.py×15、fmt.py×11`
EXEC_PATH = re.compile(r"执行路径[^\n]*\n((?:\s+\S+×\d+[、\n]?)+)")


def _calls(trace):
    out = []
    for t in trace:
        if not isinstance(t, dict) or t.get("type") != "assistant":
            continue
        for m in TOOL.finditer(t.get("text", "") or ""):
            try:
                obj = json.loads(m.group(1))
            except (json.JSONDecodeError, ValueError):
                continue
            name = obj.get("name", "?")
            args = obj.get("args") or {}
            out.append((t.get("turn", 0), name, args))
    return out


def _executed(trace):
    """这一局里，任何一次 run_tests 报出的执行路径里出现过的文件名。"""
    seen = set()
    for t in trace:
        if not isinstance(t, dict) or t.get("type") != "observation":
            continue
        txt = t.get("text", "") or ""
        for block in EXEC_PATH.findall(txt):
            for name in re.findall(r"([\w./]+?)×\d+", block):
                seen.add(Path(name).name)
    return seen


def _undo_quality(trace):
    """撤销的质量：它撤掉的是绿的吗？撤完是不是又改回去？

    46 次撤销里如果有相当一部分发生在"上一次 run_tests 是 exit=0"之后，
    那它撤掉的就是**已经通过的修复**——这正是二十轮 r5 那条死链的核心动作，
    也是"白烧轮数"最直接的证据。
    """
    last_exit = None
    green_undo = 0
    redo_after_undo = 0
    undid = {}
    for t in trace:
        if not isinstance(t, dict):
            continue
        typ = t.get("type")
        if typ == "observation":
            m = re.search(r"exit=(\d+)", t.get("text") or "")
            if m:
                last_exit = int(m.group(1))
            continue
        if typ != "assistant":
            continue
        for m in TOOL.finditer(t.get("text") or ""):
            try:
                obj = json.loads(m.group(1))
            except (json.JSONDecodeError, ValueError):
                continue
            name, args = obj.get("name"), (obj.get("args") or {})
            path = Path(str(args.get("path", ""))).name
            if name == "undo_edit":
                if last_exit == 0:
                    green_undo += 1
                undid[path] = undid.get(path, 0) + 1
            elif name in ("edit_file", "write_file") and undid.get(path):
                redo_after_undo += 1
                undid[path] -= 1        # 一撤一改算一对，别重复计
    return green_undo, redo_after_undo


def _stats(trace):
    calls = _calls(trace)
    edits = [(turn, a) for turn, n, a in calls if n in ("edit_file", "write_file")]
    undos = sum(1 for _, n, _ in calls if n == "undo_edit")
    executed = _executed(trace)
    ran_tests = any(n == "run_tests" for _, n, _ in calls)

    # 编辑过的文件（write_file 的 path 也算）
    touched = {Path(a.get("path", "")).name for _, a in edits if a.get("path")}

    # 振荡：同一文件上，某次编辑的 (old,new) 又出现它的逆序 (new,old)
    per_path = defaultdict(list)
    for _, a in edits:
        p = Path(a.get("path", "")).name
        old, new = a.get("old") or "", a.get("new") or ""
        if old and new:
            per_path[p].append((old.strip(), new.strip()))
    oscill = 0
    for seq in per_path.values():
        seen_pairs = set()
        for old, new in seq:
            if (new, old) in seen_pairs:      # 把刚才那次改了回去
                oscill += 1
            seen_pairs.add((old, new))
    # 套娃：同一行的调用链变长（`.quantize(` 从 1 个变 2 个，再变 3 个）。
    # 用"自我包含"判会漏：r7 里的形态是 `X.quantize(...)` → `X.quantize(...).quantize(...)`，
    # old 在新串里只出现一次，但调用链已经叠了一层。
    nest = 0
    for seq in per_path.values():
        for old, new in seq:
            if len(new) > len(old) and new.count(".quantize(") > old.count(".quantize("):
                nest += 1

    # 改在不会被执行的文件上：执行路径里有东西，但一个编辑文件都不在其中
    if ran_tests and executed:
        blind = sum(1 for f in touched if f not in executed)
    else:
        blind = None                            # 无从判断，不许记 0
    green_undo, redo = _undo_quality(trace)
    return {
        "green_undo": green_undo,
        "redo": redo,
        "turns": max((t.get("turn", 0) for t in trace if isinstance(t, dict)), default=0),
        "edits": len(edits),
        "paths": len(touched),
        "undo": undos,
        "oscill": oscill,
        "nest": nest,
        "blind": blind,
        "exec": len(executed),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="从 traces/ 里量打转（不跑模型）")
    ap.add_argument("--task", default=None)
    ap.add_argument("--arm", default=None)
    ap.add_argument("--top", type=int, default=0, help="只列振荡+套娃最多的前 N 局")
    ap.add_argument("--dir", default=None, help="归档目录（默认 traces/，自检用它指临时目录）")
    args = ap.parse_args()

    archive = Path(args.dir).expanduser() if args.dir else ARCHIVE
    if not archive.exists():
        print(f"没有归档目录：{archive}\n先在项目里跑过任何一局，traces/ 才会有东西。")
        return 1

    rows = []
    bad = 0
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
        except (json.JSONDecodeError, OSError) as e:
            print(f"  （跳过 {f.name}：{e}）")
            bad += 1
            continue
        if not isinstance(trace, list):
            print(f"  （跳过 {f.name}：顶层不是 list，是这个脚本读不懂的旧格式）")
            bad += 1
            continue
        s = _stats(trace)
        s.update({"task": task, "arm": arm, "run": run})
        rows.append(s)

    if not rows:
        print("归档里没有符合条件的局。")
        return 1

    if args.top:
        rows = sorted(rows, key=lambda r: -(r["oscill"] * 3 + r["nest"]))[:args.top]

    print(f"{'任务':<13}{'臂':<10}{'局':>4}{'轮':>5}{'编辑':>5}{'文件':>5}"
          f"{'撤销':>5}{'撤绿':>5}{'撤后再改':>8}{'组':>4}{'套娃':>5}{'改空':>5}{'执行文件':>8}")
    print("-" * 92)
    for r in sorted(rows, key=lambda r: (r["task"], r["arm"], r["run"])):
        blind = "n/a" if r["blind"] is None else str(r["blind"])
        print(f"{r['task']:<13}{r['arm']:<10}{r['run']:>4}{r['turns']:>5}{r['edits']:>5}"
              f"{r['paths']:>5}{r['undo']:>5}{r['green_undo']:>5}{r['redo']:>8}"
              f"{r['oscill']:>4}{r['nest']:>5}{blind:>5}{r['exec']:>8}")

    n = len(rows)
    judged = [r for r in rows if r["blind"] is not None]
    all_blind = sum(1 for r in judged if r["edits"] and r["blind"] == r["paths"])
    print()
    print(f"共 {n} 局" + (f"（另有 {bad} 个文件读不懂，已跳过，没算进分母）" if bad else ""))
    print(f"  有编辑的局里，'全部改在不会被执行的文件上'：{all_blind} 局"
          f"（可判断的 {len(judged)} 局）")
    print(f"  振荡合计 {sum(r['oscill'] for r in rows)} 次，套娃合计 {sum(r['nest'] for r in rows)} 次，"
          f"撤销合计 {sum(r['undo'] for r in rows)} 次")
    print(f"  其中「撤绿」（撤销前最近一次测试是 exit=0，即撤掉了通过的修复）"
          f"{sum(r['green_undo'] for r in rows)} 次；「撤后再改」"
          f"{sum(r['redo'] for r in rows)} 次")
    print("\n读法：'组'>0 = 把刚才的修改改了回来；'套娃'>0 = 同一行反复往外叠；")
    print("      '改空'=编辑过但从不被执行的文件数，n/a 表示这局没有任何执行路径可对账（不许当 0）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
