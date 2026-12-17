"""红灯之后的动作：红着的时候它到底在干什么。纯读归档，不跑模型。

为什么需要
--------
t6 封存后转 P2，前两个主题（打转/撤销、上下文压缩）都按判据作废。
第三轮读数（`inspect_edits --run 1/2`）看到的东西不能用"它没看到信号"解释：
r1 在 t2 就写对了 money.round_cents，t7 读过 fmt.py，t10/t13 亲眼看到红，
t14 还 undo 了一次 —— 可它 undo 完在 t17 把同一处改动又写回去了。

于是问题从"它知不知道"变成"红灯之后它选了什么动作"。
这件事可以只靠归档数出来，而且必须在改 harness 之前数出来：
本项目已经四次把"修一个真实缺陷"当成"修到瓶颈"。

怎么读
------
每轮一个动作，看它前一次 `run_tests` 是红是绿，给这个动作打一个类：

    shrink  新内容不比旧的长（缩小/维持改动）
    grow    新内容比旧的长（扩大改动）
    rename  旧里有 def A，新里有 def B 且 A≠B（动公开名字）
    undoneo 撤销前是红的（撤销本身是红后动作）
    undo    撤销
    switch  改的文件不在红灯文本里被点名的文件里（换靶）

`未读` = 这个文件在这局里之前从没被 read_file 过。

判读只有一条：**红后动作里 `rename`/`grow` 占比高的局，末态是不是更容易烂尾。**
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
ARCHIVE = HERE.parent / "traces"
RESULTS = HERE.parent / "results.jsonl"

TOOL = re.compile(r"<tool>(.*?)</tool>", re.S)
FAILED = re.compile(r"(\d+)\s+failed")
PASSED = re.compile(r"(\d+)\s+passed")
DEF = re.compile(r"def\s+(\w+)\s*\(")
EDIT_TOOLS = ("edit_file", "write_file")


def _calls(trace: list[dict]) -> dict[int, list[tuple[str, dict]]]:
    """轮次 -> [(工具名, 参数)]，按出现顺序。"""
    out: dict[int, list[tuple[str, dict]]] = {}
    for t in trace:
        if t.get("type") != "assistant":
            continue
        turn = t.get("turn", 0)
        for m in TOOL.finditer(t.get("text", "")):
            try:
                obj = json.loads(m.group(1))
            except json.JSONDecodeError:
                continue
            out.setdefault(turn, []).append(
                (obj.get("name", "?"), obj.get("args", {}) or {}))
    return out


def _obs(trace: list[dict]) -> dict[int, str]:
    """轮次 -> 该轮**全部** observation 拼起来。

    原来用 dict 推导式，同一轮的后一条会把前一条盖掉：best r1 的 t15/t18 是
    `run_tests` + 「上下文压缩：…」两条 observation，结果跑测的颜色被压缩事件
    冲掉，读数器报"无结论"。压缩是自己造的事件，它不该有权限覆盖测试结果。
    """
    out: dict[int, str] = {}
    for t in trace:
        if t.get("type") == "assistant":
            continue
        turn = t.get("turn", 0)
        out[turn] = (out[turn] + "\n" + t.get("text", "")) if turn in out \
            else t.get("text", "")
    return out


def _cls(name: str, a: dict) -> str:
    """不让编辑逃掉的粗分类。宁可粗，也不要一个归不进去的桶。"""
    if name == "undo_edit":
        return "undo"
    old = str(a.get("old", ""))
    new = str(a.get("new", a.get("content", "")))
    if name == "write_file":
        return "write"
    if DEF.search(old) and DEF.search(new):
        if DEF.search(old).group(1) != DEF.search(new).group(1):
            return "rename"
    return "grow" if len(new) > len(old) else "shrink"


def _scan(trace: list[dict], hit: str = "") -> dict:
    """一局读数。返回 None 以外的字典，空轨迹返回 None（不许编 0）。"""
    if not trace:
        return None
    calls = _calls(trace)
    obs = _obs(trace)
    read_before: set[str] = set()
    red_files: set[str] = set()
    last = None          # None / "red" / "green"
    first_red_turn = None
    seq: list[tuple[int, str, str]] = []      # (轮, 动作, 前一次跑测)
    lines: list[str] = []                     # --seq 用的时间线
    stat = {"red_edits": 0, "undo": 0, "rename": 0, "grow": 0,
            "shrink": 0, "write": 0, "unread": 0, "back": 0,
            "first_action": None}
    seen: set[tuple[str, str, str]] = set()   # (文件, old, new) 精确对账
    stat["hit"] = 0            # 有多少次编辑的 old 里含 --hit 那段代码
    stat["hit_by"] = {}        # 按文件拆开：同构的两处必须分开才数得清
    for turn in sorted(set(calls) | set(obs)):
        for name, a in calls.get(turn, []):
            if name == "read_file":
                p = a.get("path") or ""
                read_before.add(Path(p).name)
                lines.append(f"t{turn:<2} 读   {Path(p).name}")
                continue
            if name == "run_tests":
                txt = obs.get(turn, "")
                if FAILED.search(txt) or "ERROR:" in txt:
                    last = "red"
                    if first_red_turn is None:
                        first_red_turn = turn
                    for m in re.finditer(r"[\w/]*?(\w+\.py)", txt):
                        red_files.add(m.group(1))
                elif PASSED.search(txt):
                    last = "green"
                else:
                    # 闸拦 / 提醒 / 超时：不算红也不算绿，颜色不变
                    first = txt.strip().splitlines()[0][:70] if txt.strip() else "（空）"
                    lines.append(f"t{turn:<2} 跑测 {a.get('path') or 'tests'}  → 无结论：{first}")
                    continue
                anchored = "不是本任务的目标测试" in txt
                m = FAILED.search(txt)
                ok = PASSED.search(txt)
                tag = (f"红 {m.group(1)} failed" if last == "red"
                       else f"绿 {ok.group(1) if ok else '?'} passed")
                lines.append(f"t{turn:<2} 跑测 {a.get('path') or 'tests'}  → {tag}"
                             + ("  [带锚定提醒]" if anchored else "  [无锚定]"))
                continue
            if name not in EDIT_TOOLS and name != "undo_edit":
                continue
            k = _cls(name, a)
            pth = str(a.get("path") or "")
            if name in EDIT_TOOLS:
                o = str(a.get("old", ""))
                n = str(a.get("new", a.get("content", "")))
                # 「改回」= 这次提交正好是某次提交的反向。undo 是明说的，
                # back 是没明说但等价于撤销 —— t6 r1 的 t12 就是这种。
                if (pth, n, o) in seen:
                    stat["back"] += 1
                seen.add((pth, o, n))
            if hit and name in EDIT_TOOLS and hit in str(a.get("old", "")):
                stat["hit"] += 1
                f = Path(a.get("path") or "?").name
                stat["hit_by"][f] = stat["hit_by"].get(f, 0) + 1
            # undo 本身不看红绿，但"红着的时候撤销"值得单独算（撤绿那条教训）
            if last == "red":
                stat["red_edits"] += 1
                stat[k] = stat.get(k, 0) + 1
                if stat["first_action"] is None:
                    stat["first_action"] = k
                p = Path(a.get("path") or "").name
                if name in EDIT_TOOLS and p and p not in read_before:
                    stat["unread"] += 1
                if name in EDIT_TOOLS and p and red_files and p not in red_files:
                    stat.setdefault("switch", 0)
                    stat["switch"] += 1
            seq.append((turn, k, last or "-"))
            label = {"undo": "撤销", "rename": "改签名", "grow": "扩大",
                     "shrink": "缩小", "write": "写整份"}.get(k, k)
            show = str(a.get("old", ""))[:38].replace("\n", "⏎")
            lines.append(f"t{turn:<2} {'撤销' if k == 'undo' else '改   '} "
                         f"{Path(pth).name} [{label}] {show}")
    stat.update(seq=seq, lines=lines, turns=len(set(calls) | set(obs)),
                first_red=first_red_turn)
    return stat


def _outcomes() -> dict[tuple[str, str, int], bool]:
    d = {}
    if not RESULTS.exists():
        return d
    for line in RESULTS.read_text().splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        d[(r.get("task"), r.get("arm") or "", r.get("run"))] = bool(r.get("passed"))
    return d


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", default="")
    ap.add_argument("--arm", default="")
    ap.add_argument("--dir", default=str(ARCHIVE))
    ap.add_argument("--top", type=int, default=0, help="只看红后动作最多的前 N 局")
    ap.add_argument("--run", type=int, default=None, help="只看某一局")
    ap.add_argument("--hit", default="",
                    help="统计每局有多少次编辑的 old 里含这段代码（判断它到底动了哪一行）")
    ap.add_argument("--final", action="store_true",
                    help="每局只印最后一次跑测的红灯在点谁（判 p2p 差异时用）")
    ap.add_argument("--seq", action="store_true",
                    help="逐轮时间线：每轮做了什么 + 这次跑测试是红是绿、跑的哪个路径")
    args = ap.parse_args()

    arch = Path(args.dir)
    files = sorted(arch.glob("*.json"))
    if args.task:
        files = [f for f in files if f.name.startswith(f"{args.task}__")]
    if args.arm:
        files = [f for f in files if f"__{args.arm}__" in f.name]
    if args.run is not None:
        files = [f for f in files if f.name.endswith(f"__r{args.run}.json")]
    if not files:
        print(f"{arch} 里没有匹配的归档")
        return 1

    outs = _outcomes()
    rows, skipped = [], 0
    for f in files:
        m = re.match(r"(.+?)__(.+?)__r(\d+)\.json$", f.name)
        if not m:
            skipped += 1
            continue
        task, arm, run = m.group(1), m.group(2), int(m.group(3))
        try:
            trace = json.loads(f.read_text())
        except json.JSONDecodeError:
            skipped += 1
            continue
        if not isinstance(trace, list):
            skipped += 1
            continue
        st = _scan(trace, hit=args.hit)
        if args.final and st is not None:
            # 最后一次跑测的 observation：红灯到底点了哪个文件/哪条断言。
            # 用在"两个臂末态都是 FAIL，但一个 p2p=True 一个 False"的时候 ——
            # 那是"收尾时有没有把本来绿的测试弄坏"，不看原文就是猜。
            obs = _obs(trace)
            last = ""
            for k in sorted(obs):
                if "failed" in obs[k] or "passed" in obs[k]:
                    last = obs[k]
            st["_final"] = last
        if st is None:
            skipped += 1
            continue
        rows.append((task, arm, run, st, outs.get((task, arm, run))))

    if args.final:
        for task, arm, run, st, ok in (rows if not args.top else rows[:args.top]):
            print(f"\n--- {task} {arm} r{run}  轮={st['turns']}  "
                  f"末态={'PASS' if ok else 'FAIL'}")
            txt = st.get("_final") or ""
            if not txt:
                print("    （这一局没有跑测记录）")
                continue
            hits = [x.strip() for x in txt.splitlines()
                    if "FAILED" in x or ".py::" in x or x.strip().startswith("E ")]
            for x in (hits[:6] or [x.strip() for x in txt.splitlines()[:4]]):
                print("    " + x[:150])
        return 0

    if args.seq:
        seq_rows = rows if not args.top else rows[:args.top]
        for task, arm, run, st, ok in seq_rows:
            print(f"\n--- {task} {arm} r{run}  轮={st['turns']}  "
                  f"末态={'PASS' if ok else 'FAIL'}  首红={st['first_red']}")
            for line in st.get("lines", []):
                print("   " + line)
        return 0

    if args.top:
        rows.sort(key=lambda x: -x[3].get("red_edits", 0))
        rows = rows[:args.top]

    print(f"{'任务':<14}{'臂':<10}{'局':>4}{'轮':>4}{'首红':>5}"
          f"{'红后编辑':>7}{'撤销':>5}{'改签名':>7}{'扩大':>5}{'缩小':>5}"
          f"{'写整份':>7}{'未读':>5}{'换靶':>5}{'改回':>5}"
          + (f"{'命中':>5}" if args.hit else "") + "  末态  首动作")
    print("-" * 118)
    tot = {"red_edits": 0, "undo": 0, "rename": 0, "grow": 0,
           "shrink": 0, "write": 0, "unread": 0, "switch": 0, "back": 0}
    for task, arm, run, st, ok in rows:
        for k in tot:
            tot[k] += st.get(k, 0)
        print(f"{task:<14}{arm:<10}r{run:<3}{st['turns']:>4}"
              f"{str(st['first_red'] or '-'):>5}"
              f"{st['red_edits']:>7}{st.get('undo', 0):>5}"
              f"{st.get('rename', 0):>7}{st.get('grow', 0):>5}"
              f"{st.get('shrink', 0):>5}{st.get('write', 0):>7}"
              f"{st.get('unread', 0):>5}{st.get('switch', 0):>5}"
              f"{st.get('back', 0):>5}"
              + (f"{st['hit']:>5}" if args.hit else "")
              + f"  {'PASS' if ok else 'FAIL'}  {st.get('first_action') or '-'}")
    print("-" * 118)
    print(f"{'合计':<24}{len(rows):>4}局      {tot['red_edits']:>7}{tot['undo']:>5}"
          f"{tot['rename']:>7}{tot['grow']:>5}{tot['shrink']:>5}"
          f"{tot['write']:>7}{tot['unread']:>5}{tot['switch']:>5}{tot['back']:>5}")
    # 首动作分布：这个数我在 REPORT 里手数过一遍，手数就会错，让它自己印
    import collections
    first = collections.Counter(st.get("first_action") or "无红后动作"
                                for *_, st, _ok in rows)
    k = sum(v for a, v in first.items() if a != "无红后动作")
    if args.hit:
        n = sum(1 for *_, st, _ok in rows if st["hit"])
        import collections as _c
        by = _c.Counter()
        for *_, st, _ok in rows:
            by.update(st.get("hit_by", {}))
        print(f"  命中「{args.hit}」的局：{n}/{len(rows)}，"
              f"合计 {sum(st['hit'] for *_, st, _ok in rows)} 次编辑")
        print("  按文件：" + "，".join(f"{k} {v} 次" for k, v in by.most_common()))
    print("  红后第一个动作：" + "  ".join(
        f"{a} {v}（{v / k:.0%}）" if k else f"{a} {v}"
        for a, v in first.most_common()))
    if skipped:
        print(f"  另有 {skipped} 个读不懂的归档（顶层非 list），已跳过 —— 不当成 0")
    print("\n读法：'首红'=第一次跑测试变红的轮次；'未读'=改一个这局从没读过的文件；")
    print("      '换靶'=改的文件没出现在红灯文本点名的文件里；'改签名'=动了 def 的名字。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
