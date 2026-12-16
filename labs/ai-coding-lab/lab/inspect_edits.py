"""看它在某个文件上到底写了什么。纯读归档，不跑模型。

为什么需要
--------
t6 走到这一步，问题已经换了：`--exec-first` 把「到过 fmt.py 的局数」从 50% 抬到
85%，通过率却没动。于是"它到了也改不对"从猜测变成了待解释的事实，
而要解释它，只需要看它在 fmt.py 上提交的那几个 old/new。

以前这件事做不了，因为 `sandbox/<task>_r<n>/trace.json` 会被下一批原地覆盖
（我因此丢过两批数据）。现在每批归档到 `traces/<task>__<臂>__r<n>.json`。

用法
----
    python lab/inspect_edits.py --arm first --path fmt.py
    python lab/inspect_edits.py --arm nogate --path fmt.py --full
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE.parent / "traces"
RESULTS = HERE.parent / "results.jsonl"

TOOL = re.compile(r"<tool>(.*?)</tool>", re.S)


def _calls(trace: list[dict]) -> list[tuple[int, str, dict]]:
    """把轨迹里的 tool 调用还原成 (轮次, 工具名, 参数)。"""
    out = []
    for t in trace:
        if t.get("type") != "assistant":
            continue
        for m in TOOL.finditer(t.get("text", "")):
            try:
                obj = json.loads(m.group(1))
            except json.JSONDecodeError:
                continue
            out.append((t.get("turn", 0), obj.get("name", "?"),
                        obj.get("args", {}) or {}))
    return out


def _outcomes() -> dict[tuple[str, str, int], bool]:
    if not RESULTS.exists():
        return {}
    d = {}
    for line in RESULTS.read_text().splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        d[(r.get("task"), r.get("arm") or "", r.get("run"))] = bool(r.get("passed"))
    return d


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", default="t6_report")
    ap.add_argument("--arm", required=True)
    ap.add_argument("--path", default="fmt.py")
    ap.add_argument("--width", type=int, default=58)
    ap.add_argument("--full", action="store_true", help="打印 old/new 全文")
    ap.add_argument("--run", type=int, default=None,
                    help="只看某一局（rN）。默认全部——写这条是因为我给别人下过 --run 却根本不存在")
    ap.add_argument("--path-any", action="store_true",
                    help="不按文件过滤，把该局所有工具调用按顺序打出来（查'它到底做了什么'）")
    args = ap.parse_args()

    files = sorted(ARCHIVE.glob(f"{args.task}__{args.arm}__r*.json"))
    if not files:
        print(f"{ARCHIVE} 里没有 {args.task}__{args.arm}__r*.json")
        return 1
    if args.run is not None:
        files = [f for f in files if f.name.endswith(f"__r{args.run}.json")]
        if not files:
            print(f"没有 r{args.run}")
            return 1
    outs = _outcomes()
    w = 10 ** 9 if args.full else args.width

    for f in files:
        run = int(re.search(r"__r(\d+)\.json$", f.name).group(1))
        ok = outs.get((args.task, args.arm, run))
        trace = json.loads(f.read_text())
        calls = _calls(trace)
        touched = calls if args.path_any else [
            c for c in calls if c[2].get("path", "").endswith(args.path)]
        mark = "PASS" if ok else "FAIL"
        n_ass = len([t for t in trace if t.get('type') == 'assistant'])
        # --path-any 时 touched 是全部调用，"碰 fmt.py ×18"是假的：18 是调用总数
        head = (f"全部调用 ×{len(touched)}" if args.path_any
                else f"碰 {args.path} ×{len(touched)}")
        print(f"\n=== r{run}  {mark}  轮数={n_ass}  {head}")
        if not touched:
            # 没碰过也要说清它去了哪，否则"没碰"和"没读到"分不开
            seen = []
            for _, n, a in calls:
                p = a.get("path")
                if p and p not in seen:
                    seen.append(p)
            print(f"    （没碰 {args.path}；去过的文件：{', '.join(seen[:8])}）")
            continue
        for turn, name, a in touched:
            if name in ("edit_file", "write_file"):
                o = str(a.get("old", a.get("content", ""))).replace("\n", "⏎")
                nw = str(a.get("new", a.get("content", ""))).replace("\n", "⏎")
                print(f"    t{turn:<2} {name:<9} old={o[:w]}")
                if name == "edit_file":
                    print(f"    {'':<16} new={nw[:w]}")
            else:
                p = a.get("path") or ""
                print(f"    t{turn:<2} {name}" + (f"  {p}" if p else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
