"""离线全链路演练：用假模型把 evalrun 跑通，不联网、不花 GPU。

为什么需要
--------
2026-12-16 那一次，整批 35 分钟在 `argparse` 处就死了——因为我在 3.12 上验过
`--help`，而用户是 3.15。`selftest.py` 之后能挡住那一类，但它只验**零件**
（parser 能建、闸能拦、摘要能出）。真正会吃掉时间的还有另一类：
**零件都对，串起来在某个环节断**——行没写进 results、trace 没归档、
归因表读不到新臂、`sandbox` 目录被写坏。

所以这里造一个假模型：它按剧本发 `read_file` / `edit_file` / `run_tests`，
真实地走完 `Agent.run` → 工具 → pytest → 判分 → 写行 → 归档 → 归因表。
全程用临时目录里的一份复制，不污染工作区的 `sandbox/`、`results.jsonl`、`traces/`。

跑法
----
    python lab/dryrun.py

两幕：
  幕一  `best`（语义空改动闸开）：先只换引号（应被拒）→ 再改对那一行 → 绿。
  幕二  `nonoop`（闸关）：只换引号的编辑会落地 → 仍然红，行记为 FAIL。
判据是"两幕的结果都必须与剧本一致"，否则打印现场。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJ = HERE.parent

DRIVER = r'''
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent / "lab"))
import agent, evalrun

SEQ = json.loads(sys.argv[1])

def fake_chat(self, messages):
    return SEQ.pop(0) if SEQ else "<final>done</final>"

agent.Agent.chat = fake_chat
sys.argv = ["evalrun.py"] + sys.argv[2:]
# 必须把退出码透出来：驱动自己 exit 0 会把 evalrun 的所有闸（磁盘满、覆盖、
# 旧轮次）在演练里全部变成"通过"。第三十八轮的覆盖事故就藏在这种吞退出码里。
sys.exit(evalrun.main() or 0)
'''


def turn(name, **args) -> str:
    return "<tool>" + json.dumps({"name": name, "args": args}, ensure_ascii=False) + "</tool>"


# 剧本：读 → 只换引号（空改动）→ 改对那一行 → 跑测试 → 收工
EDIT_NOOP = dict(
    path="fmt.py",
    old='d = Decimal(str(x * 100)).quantize(Decimal("1." + "0" * nd), rounding=ROUND_HALF_UP)',
    new="d = Decimal(str(x * 100)).quantize(Decimal('1.' + '0' * nd), rounding=ROUND_HALF_UP)",
)
EDIT_REAL = dict(
    path="fmt.py",
    old='d = Decimal(str(x)).quantize(Decimal("0.01"))',
    new='d = Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)',
)
SCRIPT = [
    turn("read_file", path="fmt.py"),
    turn("edit_file", **EDIT_NOOP),
    turn("edit_file", **EDIT_REAL),
    turn("run_tests", path="tests/test_report.py"),
    "<final>done</final>",
]
# 幕二：闸关，只换引号就够了，测试不会变绿
SCRIPT2 = [
    turn("read_file", path="fmt.py"),
    turn("edit_file", **EDIT_NOOP),
    turn("run_tests", path="tests/test_report.py"),
    "<final>done</final>",
]


# 幕三：改对 → 撤回 → 再把同一行改回来。第 5 轮那个"和你在第 3 轮发出的完全一样"
# 的闸必须忘掉旧账：撤回改变了文件状态，"你试过这个"不再成立。
# r5 就是被这道闸拦掉了唯一正确的动作。
SCRIPT3 = [
    turn("read_file", path="fmt.py"),
    turn("edit_file", **EDIT_REAL),
    turn("undo_edit", path="fmt.py"),
    turn("edit_file", **EDIT_REAL),
    turn("run_tests", path="tests/test_report.py"),
    "<final>done</final>",
]


# 幕五：裁判唯一化。第一手就是跑别人的测试（best r1 t10 那个"别人的绿"的来源），
# 必须被拒绝且**没有真的跑**；然后改对那一行、跑裁判 → 绿。
SCRIPT5 = [
    turn("read_file", path="money.py"),
    turn("run_tests", path="tests/test_money_round.py"),
    turn("edit_file", **EDIT_REAL),
    turn("run_tests", path="tests/test_report.py"),
    "<final>done</final>",
]


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="dryrun_"))
    proj = tmp / "proj"
    (proj / "lab").mkdir(parents=True)
    for f in list((PROJ / "lab").glob("*.py")) + list((PROJ / "lab").glob("*.json")):
        shutil.copy2(f, proj / "lab" / f.name)
    shutil.copytree(PROJ / "fixtures", proj / "fixtures")
    (proj / "_dry.py").write_text(DRIVER)

    fails: list[str] = []

    def run(name: str, script: list[str], extra: list[str], want_pass: bool,
            want_noop_blocks: str = ">=1", want_judge: int = -1) -> None:
        cmd = [sys.executable, str(proj / "_dry.py"), json.dumps(script),
               "--task", "t6_report", "--runs", "1", "--arm", name,
               "--force-overwrite"] + extra
        print(f"\n=== 幕 {name}：{' '.join(extra) or '（默认配置）'}")
        r = subprocess.run(cmd, cwd=proj, capture_output=True, text=True)
        out = r.stdout + r.stderr
        if r.returncode != 0:
            print(out[-2000:])
            fails.append(f"{name} 退出码 {r.returncode}")
            return
        rows = [json.loads(x) for x in
                (proj / "results.jsonl").read_text().splitlines() if x.strip()]
        rows = [x for x in rows if x.get("arm") == name]
        if not rows:
            fails.append(f"{name} 没写出结果行")
            return
        row = rows[-1]
        print(f"    turns={row['turns']}  passed={row['passed']}  "
              f"touch={ {k: v for k, v in (row.get('touch') or {}).items() if 'test' not in k} }")
        if row["passed"] != want_pass:
            fails.append(f"{name} 判分不符预期（要 {want_pass}，得 {row['passed']}）")
        if not (proj / "traces" / f"t6_report__{name}__r0.json").exists():
            fails.append(f"{name} trace 没归档")

        # 闸必须"拦过"，而且必须被数到。只验"测试变绿"是不够的：
        # 2026-12-16 那批就是闸在拦、计数器却在报 0，表格把人往反方向带。
        if name == "replay":
            txt = (proj / "traces" / f"t6_report__replay__r0.json").read_text()
            if "这个调用被拦下、没有执行" in txt:
                fails.append("replay 幕：撤销之后重做同一处改动被拦下了（旧账没作废）")
        if want_judge >= 0:
            got = row.get("judge_refused", -1)
            print(f"    裁判拒绝 {got} 次")
            if got != want_judge:
                fails.append(f"{name} 幕：裁判拒绝 {got} 次，要 {want_judge} 次")
        nb = (row.get("gate_detail") or {}).get("noop", 0)
        print(f"    空改被拦 {nb} 次")
        if want_noop_blocks == ">=1" and nb < 1:
            fails.append(f"{name} 空改闸一次都没拦到（闸或计数有问题）")
        if want_noop_blocks == "==0" and nb != 0:
            fails.append(f"{name} 闸已关却拦了 {nb} 次（开关没生效）")

    # 幕一：闸开 → 空改动被拒、真改动生效、测试变绿
    run("best", SCRIPT, [], want_pass=True)
    # 幕二：闸关 → 空改动落地、测试仍红
    run("nonoop", SCRIPT2, ["--no-noop-gate"], want_pass=False, want_noop_blocks="==0")
    # 幕三：撤销后重做同一处改动，不许被"重复调用"闸拦掉
    run("replay", SCRIPT3, [], want_pass=True, want_noop_blocks="==0")

    # 幕五：裁判唯一化 —— 跑别人的测试被拒（且没跑），改对后跑裁判变绿
    run("judge", SCRIPT5, ["--single-judge"], want_pass=True,
        want_noop_blocks="==0", want_judge=1)
    jt = (proj / "traces" / "t6_report__judge__r0.json").read_text() \
        if (proj / "traces" / "t6_report__judge__r0.json").exists() else ""
    if "没有执行 tests/test_money_round.py" not in jt:
        fails.append("judge 幕：跑别人的测试没有被拒绝（拒绝文案没进轨迹）")

    # 幕四：整批演练 —— 两臂 × 每臂 2 局，落进同一个 results.jsonl。
    # 验的是"批量"才有的三件事：两臂共用一个指纹、行数对得上、归因表愿意出表。
    # 用户那台机器上真实翻过车：best 臂跑到一半磁盘满了，表照样出，n=10 是假的。
    # 覆盖闸本身也要演一遍：同一个 (task, arm, run) 再来一次、不给 --force-overwrite，
    # 必须 exit 4 且明说会覆盖谁。这是第三十八轮丢 5 个轨迹文件的直接教训。
    SCRIPT_G = [turn("read_file", path="fmt.py"),
                turn("edit_file", **EDIT_REAL),
                "<final>done</final>"]
    print("\n=== 幕 覆盖闸（不给 --force-overwrite，必须 exit 4）")
    guard = subprocess.run(
        [sys.executable, str(proj / "_dry.py"), json.dumps(SCRIPT_G),
         "--task", "t6_report", "--runs", "1", "--arm", "best"],
        cwd=proj, capture_output=True, text=True)
    if guard.returncode != 4:
        fails.append(f"覆盖闸：期望 exit 4，实际 {guard.returncode}")
    elif "会覆盖" not in (guard.stdout + guard.stderr):
        fails.append("覆盖闸：没明说会覆盖哪些文件")

    print("\n=== 幕 整批（两臂 × 2 局，同一份 results.jsonl）")
    SCRIPT4 = [turn("read_file", path="fmt.py"),
               turn("edit_file", **EDIT_REAL),
               "<final>done</final>"]
    for name, extra in (("best", []), ("noanchor", ["--no-anchor"])):
        cmd = [sys.executable, str(proj / "_dry.py"), json.dumps(SCRIPT4),
               "--task", "t6_report", "--runs", "2", "--arm", name,
               "--force-overwrite"] + extra
        rr = subprocess.run(cmd, cwd=proj, capture_output=True, text=True)
        if rr.returncode != 0:
            print((rr.stdout + rr.stderr)[-1200:])
            fails.append(f"整批：{name} 退出码 {rr.returncode}")
    rows4 = [json.loads(x) for x in
             (proj / "results.jsonl").read_text().splitlines() if x.strip()]
    codes = {r.get("code") for r in rows4}
    if len(codes) != 1 or None in codes:
        fails.append(f"整批：指纹不一致或缺 {codes}")
    for name in ("best", "noanchor"):
        # 按"轮次"数，不是按行数：前面的幕已经往同一个 results.jsonl 写过 best#0，
        # 行会累积，去重是 compare_arms 的事。
        n = len({r.get("run") for r in rows4 if r.get("arm") == name})
        if n != 2:
            fails.append(f"整批：{name} 应有 2 个轮次，实际 {n}")

    # 归因表能读到这两臂
    print("\n=== 归因表")
    r = subprocess.run([sys.executable, str(proj / "lab" / "compare_arms.py"),
                        "t6_report", "--arms", "best,nonoop,noanchor"],
                       cwd=proj, capture_output=True, text=True)
    print((r.stdout + r.stderr).strip()[-1200:])
    if r.returncode != 0:
        print((r.stdout + r.stderr)[-800:])
        fails.append(f"归因表拒绝出表（退出码 {r.returncode}）")
    if "t6_report" not in r.stdout or "best" not in r.stdout:
        fails.append("归因表读不到臂")

    # inspect_edits 能读出档案（这是"看它在 fmt.py 写了什么"的唯一入口）
    r2 = subprocess.run([sys.executable, str(proj / "lab" / "inspect_edits.py"),
                         "--task", "t6_report", "--arm", "best", "--path", "fmt.py"],
                        cwd=proj, capture_output=True, text=True)
    if "edit_file" not in r2.stdout:
        print(r2.stdout[-800:], r2.stderr[-800:])
        fails.append("inspect_edits 读不出归档")

    shutil.rmtree(tmp, ignore_errors=True)
    print()
    if fails:
        for f in fails:
            print(f"  FAIL {f}")
        return 1
    print("离线演练全部通过：判分 / 闸 / 执行路径 / 归档 / 归因表 / 档案读取 都通了")
    return 0


if __name__ == "__main__":
    sys.exit(main())
