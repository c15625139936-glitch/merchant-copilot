"""推送前的自检：把「我这儿能跑、你那儿炸掉」的坑挡在本地。

为什么有它
--------
2026-12-16 那一批：`--help` 里写着「到访率 45% 反而低于 50%」，argparse 把 help
当 % 格式串。我的机器是 Python 3.12，`--help` 时才炸；用户机器是 **3.15**，
它在 `add_argument` 那一刻就校验（`_check_help`），于是**两条臂全部退出码 1**，
35 分钟的批次一秒没跑。整批时间白费，原因只是两个百分号。

本地改完、`--help` 通过、语法 OK —— 三件事都做了，还是炸。因为**版本差异**。
这类错误的共同点是：**它不体现在 diff 里，只体现在别人的解释器里**。
所以唯一的防法是每次推送前跑一遍这里，而不是靠我回忆"上次踩过什么"。

跑法
----
    python lab/selftest.py

不联网、不调模型、不跑 pytest（几秒内结束）。任何一条 FAIL 都别推送。
"""
from __future__ import annotations

import importlib
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
fails: list[str] = []


def check(name: str, fn) -> None:
    try:
        fn()
        print(f"  ok   {name}")
    except Exception as e:                       # noqa: BLE001 — 自检就要抓全部
        print(f"  FAIL {name}: {type(e).__name__}: {e}")
        fails.append(name)


def _help_renders() -> None:
    """argparse 的 help 里有裸 % 时，3.12 在 --help 炸、3.15 在 add_argument 炸。

    这里同时覆盖两段：构造 parser（3.15 的校验点）+ 渲染 help（3.12 的校验点）。
    """
    import evalrun
    ap = evalrun.build_parser()
    text = ap.format_help()
    assert "--arm" in text
    # 渲染结果里不该残留 %%（说明转义多了一层）
    assert "%%" not in text, "help 里残留 %%：转义做了两遍"


def _imports() -> None:
    for m in ("agent", "tools", "repomap", "summarize", "arms",
              "compare_arms", "inspect_edits", "evalrun", "_tracepytest"):
        importlib.import_module(m)


def _trace_stats() -> None:
    import evalrun
    tr = [{"type": "assistant",
           "text": '<tool>{"name": "edit_file", "args": {"path": "money.py"}}</tool>'},
          {"type": "tool", "text": "ERROR: 你还没看过 money.py"},
          {"type": "tool", "text": "❗ 注意：money.py 不在这次失败的执行路径里"}]
    st = evalrun._trace_stats(tr)
    assert st["touch"] == {"edit_file:money.py": 1}, st
    assert st["gate_block"] == 1 and st["offpath_hit"] == 1, st


def _skeleton_and_gate() -> None:
    import shutil
    from tools import Tools, _skeleton
    assert _skeleton('a = Decimal("0.01")') == _skeleton("a = Decimal('0.01')")
    # 只换引号必须被拒；真改动必须放行
    tmp = Path(tempfile.mkdtemp())
    src = HERE.parent / "fixtures" / "repo"
    dst = tmp / "repo"
    shutil.copytree(src, dst)
    t = Tools(dst)
    t.read_file("fmt.py")
    bad = t.edit_file("fmt.py",
                      'd = Decimal(str(x)).quantize(Decimal("0.01"))',
                      "d = Decimal(str(x)).quantize(Decimal('0.01'))")
    assert bad.startswith("ERROR: 这次改动只动了引号"), bad
    good = t.edit_file("fmt.py",
                       'd = Decimal(str(x)).quantize(Decimal("0.01"))',
                       'd = Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)')
    assert good.startswith("OK"), good
    # 真改完之后目标测试必须真的变绿
    out = t.run_tests("tests/test_report.py")
    assert "exit=0" in out, out[:300]
    shutil.rmtree(tmp, ignore_errors=True)


def _digest_has_exec_path() -> None:
    import shutil
    from tools import Tools
    tmp = Path(tempfile.mkdtemp())
    dst = tmp / "repo"
    shutil.copytree(HERE.parent / "fixtures" / "repo", dst)
    t = Tools(dst)                     # 默认：exec_trace 开 + 放前面
    out = t.run_tests("tests/test_report.py")
    assert "执行路径" in out, out[:400]
    assert "fmt.py" in t.last_digest, t.last_digest
    # 默认顺序：执行路径在断言之前
    assert t.last_digest.index("执行路径") < t.last_digest.index("失败断言"), t.last_digest
    # 哨兵行必须已经从正文里删干净（否则模型会拿它当文件名去 read_file）
    assert "__EXEC_TRACE__" not in out, "哨兵没删干净"
    shutil.rmtree(tmp, ignore_errors=True)


def _tasks_spec() -> None:
    spec = json.loads((HERE / "tasks.json").read_text())
    ids = [t["id"] for t in spec["tasks"]]
    assert len(ids) == len(set(ids)), f"任务 id 重复：{ids}"
    for p in spec["all_tests"]:
        assert (HERE.parent / "fixtures" / "repo" / p).exists(), f"缺测试文件 {p}"


def _help_percent() -> None:
    """所有 add_argument 的 help 里不能有裸 %（3.15 在注册期就崩）。

    这条是针对 2026-12-16 那次"整批 35 分钟一秒没跑"的定点复查：
    当时 3 个帮助文本里的 % 让 argparse 把 help 当格式串。人眼会漏，
    所以让机器逐文件扫。
    """
    import re
    bad = []
    for f in sorted(HERE.glob("*.py")):
        src = f.read_text()
        for m in re.finditer(r"add_argument\(([\s\S]{0,400}?)\)\s*$", src, re.M):
            seg = m.group(1)
            for h in re.finditer(r"help\s*=\s*([\"'])((?:\\.|(?!\1).)*)\1", seg, re.S):
                text = h.group(2)
                bare = [i for i, ch in enumerate(text)
                        if ch == "%" and (i + 1 >= len(text) or text[i + 1] not in "%")]
                if bare:
                    bad.append(f"{f.name}: help 里有裸 % → 「{text[:40]}」")
    assert not bad, ("   \n".join(bad)
                     + "\n  → 用 _add(ap, ...) 注册，或把 % 写成 %%")


def _gate_counting() -> None:
    """计数器必须真的能数到每一道闸。

    2026-12-16 那批 `nonoop,best` 的归因表上"闸拦"两行都是 0，读法第 1 条
    会让人判"干预没触发"。真相是 `_trace_stats` 只认识读后改闸的文案，
    语义空改动闸拦了多少次它根本看不见。**一条恒为 0 的列比没有列更坏**，
    所以这里直接喂三个假 observation，断言每一道闸都被数到。
    """
    from evalrun import GATE_MARKS, _trace_stats
    marks = {
        "noop": "ERROR: 这次改动只动了引号或空白，**行为不会有任何变化**",
        "emptyop": "ERROR: old 和 new 完全一样，这是空操作——文件不会有任何变化",
        "read": "ERROR: 你还没看过 fmt.py 现在长什么样，不许直接 edit_file。",
        "offpath": "（你改的文件不在这次失败的执行路径里）",
    }
    assert set(GATE_MARKS) == {"noop", "emptyop", "read"}, GATE_MARKS
    trace = []
    for i, (k, txt) in enumerate(marks.items(), 1):
        trace.append({"turn": i, "type": "assistant",
                      "text": '{"name": "edit_file", "args": {"path": "fmt.py"}}'})
        trace.append({"turn": i, "type": "observation", "text": txt})
    st = _trace_stats(trace)
    assert st["gate_detail"] == {"noop": 1, "emptyop": 1, "read": 1}, st
    assert st["gate_block"] == 3, st
    assert st["offpath_hit"] == 1, st
    assert st["touch"] == {"edit_file:fmt.py": 4}, st


def _offtarget_banner() -> None:
    """跑错测试文件时，返回必须先把目标测试的真实结果摆出来。

    r5 的死链起点：`fmt.py` 已改对，它转头跑了 `tests/test_money_round.py`
    （另一个任务的 bug，断言同样是 0.12 vs 0.13），看到红灯就把正确修复 undo 了。
    原来也有一句提醒，但 append 在一大段红灯之后，等于脚注。
    """
    import shutil
    import tempfile
    from tools import Tools

    tmp = Path(tempfile.mkdtemp(prefix="selftest_offtarget_"))
    try:
        root = tmp / "repo"
        shutil.copytree(HERE.parent / "fixtures" / "repo", root)
        t = Tools(root=root, target_test="tests/test_report.py")
        msg = t.edit_file("fmt.py",
                          'd = Decimal(str(x)).quantize(Decimal("0.01"))',
                          'd = Decimal(str(x)).quantize(Decimal("0.01"), '
                          'rounding=ROUND_HALF_UP)')
        assert msg.startswith("OK"), msg
        out = t.run_tests("tests/test_money_round.py")
        head = out[:700]
        assert out.startswith("⚠ 这不是本任务的目标测试"), out[:200]
        assert "tests/test_report.py 现在的真实输出" in head, head
        assert "exit=0" in head, "目标测试当时是绿的，这个事实必须摆在最前面"
        assert "❗失败断言" not in out, "别人的红灯不能包装成「你的失败断言」"
        assert t.offtarget_hits == 1, t.offtarget_hits

        # 对照开关：关掉锚定必须退回旧行为（否则 next 批的 A/B 是假的）
        t3 = Tools(root=root, target_test="tests/test_report.py", anchor=False)
        old_style = t3.run_tests("tests/test_money_round.py")
        assert not old_style.startswith("⚠ 这不是本任务"), "anchor=False 应退回旧行为"
        assert t3.offtarget_hits == 0, t3.offtarget_hits

        # 跑目录是全量跑，不算跑错
        t2 = Tools(root=root, target_test="tests/test_report.py")
        assert not t2.run_tests("tests").startswith("⚠ 这不是本任务"), "跑整个 tests/ 不该报警"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _fixture_pristine() -> None:
    """靶场必须是干净的：不许有 __pycache__ / .pyc / sandbox 残留。

    这不是洁癖。2026-12-16 用户那台机器写满磁盘时，报错信息是
    "复制 fixtures/repo/tests/__pycache__/test_textstat.cpython-315-pytest-9.2.0.pyc 失败"——
    一个本不该存在的文件出现在错误路径里，害我在几百行 traceback 里找了半天。
    靶场里有生成物，说明有人（包括我）在靶场里直接跑过测试。
    """
    junk = [p for p in (HERE.parent / "fixtures").rglob("*")
            if p.name in ("__pycache__", ".pytest_cache") or p.suffix == ".pyc"]
    assert not junk, (f"靶场里有 {len(junk)} 个生成物，先清：\n"
                      "  find fixtures \\( -name __pycache__ -o -name .pytest_cache -o -name '*.pyc' \\) "
                      "-prune -exec rm -rf {} +")


def _code_fp_stable() -> None:
    """harness 指纹必须存在且稳定；变了就说明 lab/ 下有文件改动。"""
    from evalrun import code_fp
    a = code_fp()
    assert len(a) == 8, a
    assert a == code_fp(), "同一进程里两次算出的指纹不一致"


def _mixed_version_guard() -> None:
    """同一臂混两个 harness 版本的 n 不许出表。

    用户那台机器上真实发生过：best 臂跑到第 2 局磁盘写满，前 9 行是旧版代码、
    第 10 行是新版，归因表把 10 行当一个臂统计，看起来完全正常。
    """
    import compare_arms
    rows = [
        {"task": "x", "arm": "a", "run": 0, "passed": True, "turns": 5, "code": "aaaaaaaa"},
        {"task": "x", "arm": "a", "run": 1, "passed": False, "turns": 6},   # 无指纹
    ]
    out, err = io.StringIO(), io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            compare_arms.report(rows, ["a"])
    except SystemExit as e:
        assert e.code == 2, e.code
        assert "混了两个以上" in (out.getvalue() + err.getvalue()), "拒表了但没给出原因"
    else:
        raise AssertionError("混版本没有拒绝出表")


import contextlib
import io


def _disk_full_aborts_batch() -> None:
    """臂退出码 3（写盘失败）必须让整批停下，而不是"下面的臂继续跑"。

    2.15 那次磁盘满，best 臂被打死后 nonoop 臂照样接着跑，
    于是同一份 results.jsonl 里混进两个时间点的数据。
    """
    import arms
    calls = []

    class R:
        returncode = 3

    orig = (arms.preflight, arms.power_state, arms.stale_runs, arms.subprocess.run)
    arms.preflight = lambda *a, **k: []          # 跳过网络/磁盘预检
    arms.power_state = lambda: "?"              # 跳过电源提示
    # 必须连 stale_runs 一起屏蔽：它读的是工作区真实的 results.jsonl。
    # 2026-12-16 在用户机器上就是因为这条没屏蔽，本项报"退出码 3 实际 2"——
    # 沙箱里没有那个文件所以是绿的，两边结论相反。
    arms.stale_runs = lambda *a, **k: []
    arms.subprocess.run = lambda cmd, **k: (calls.append(cmd), R())[1]
    old_argv = sys.argv
    sys.argv = ["arms.py", "--arms", "best,nonoop", "--runs", "1", "--task", "t6_report"]
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):   # 别让整批的横幅污染自检输出
            rc = arms.main()
    finally:
        sys.argv = old_argv
        # 打完补丁必须还回去：这四项是模块级状态，留着会让后面的自检项
        # 看见被猴子补丁过的 arms（第 14 项就这么被前一项的 stale_runs 顶掉了）。
        (arms.preflight, arms.power_state,
         arms.stale_runs, arms.subprocess.run) = orig
    assert rc == 3, f"退出码 3 应原样传出，实际 {rc}"
    ran = [c for c in calls if any("evalrun.py" in str(x) for x in c)]
    assert len(ran) == 1, f"第一臂写盘失败后仍跑了 {len(ran)} 个臂"
    assert not any("compare_arms" in str(x) for x in calls), "写盘失败后不该出归因表"


def _stale_runs_block_batch() -> None:
    """历史上有超出本次轮次范围的旧行，必须开跑前就拦住。

    归因表按（任务, 臂, 轮次）去重留最后一条，run 0..N-1 会被覆盖，
    但 run>=N 的行永远覆盖不到 —— 跑完才发现同臂混两个指纹，整批白跑。
    """
    import arms
    import json
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "results.jsonl"
        p.write_text("\n".join(json.dumps(r) for r in [
            {"task": "t", "arm": "a", "run": 0, "code": "aa11bb22"},
            {"task": "t", "arm": "a", "run": 12, "code": "aa11bb22"},
            {"task": "t", "arm": "b", "run": 3, "code": "aa11bb22"},
        ]) + "\n")
        assert arms.stale_runs(["t"], "a", 10, p) == [("aa11bb22", 12)]
        assert arms.stale_runs(["t"], "a", 13, p) == []      # 抬到 13 就不冲突
        assert arms.stale_runs(["t"], "b", 10, p) == []      # 另一臂不受牵连
        assert arms.stale_runs(["t"], "a", 10, Path(d) / "nope") == []


def _probe_loops_counts() -> None:
    """P2 读数器必须真的数出振荡 / 套娃 / 改空，且读不懂的归档要跳过而不是崩。

    这个项目里"仪器恒为 0"出过三次事故（闸拦列、selftest 第 7 项、混版本 exit 0）。
    新仪器一进来就必须先证明它在**已知答案的输入**上给出非零。
    """
    import json
    import tempfile
    from pathlib import Path
    import probe_loops

    def a(turn, name, **args):
        return {"turn": turn, "type": "assistant",
                "text": "<tool>" + json.dumps({"name": name, "args": args}) + "</tool>"}

    q = "d.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)"
    exec_txt = "执行路径（这次运行真正跑过的文件，数字是进入次数）：\n    report.py×15、fmt.py×11\n"
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / "t__best__r0.json").write_text(json.dumps([
            a(1, "read_file", path="money.py"),
            a(2, "edit_file", path="money.py", old=q, new=q.replace("HALF_UP", "HALF_EVEN")),
            a(3, "run_tests", path="tests/test_report.py"),
            {"turn": 3, "type": "observation", "text": exec_txt},
            a(4, "edit_file", path="money.py", old=q.replace("HALF_UP", "HALF_EVEN"), new=q),
            a(5, "edit_file", path="money.py", old=q, new=q + ".quantize(Decimal('0.01'))"),
            a(6, "undo_edit", path="money.py"),
        ]))
        (d / "t__best__r1.json").write_text(json.dumps({"steps": []}))      # 旧格式
        st = probe_loops._stats(json.loads((d / "t__best__r0.json").read_text()))
    assert st["oscill"] == 1, st        # A→B→A 只算一次
    assert st["nest"] == 1, st          # 调用链加长一次
    assert st["undo"] == 1, st
    assert st["blind"] == 1, st         # 只改了 money.py，而执行路径只有 report/fmt
    assert probe_loops._stats([])["blind"] is None, "没有任何执行路径时必须记 n/a，不许记 0"


def _probe_context_scan() -> None:
    """上下文读数器必须在已知答案的输入上算出正确的越线轮/压缩轮。

    这一项存在的理由很具体：`compact()` 的预算按【字符】算（24000），
    模型的上下文按【token】算（num_ctx）。两个单位混着用时，压缩可能永远
    来不及触发，先发生的是 Ollama 的静默截断。这正是"仪器自己不报警"的典型。
    """
    import probe_context

    trace = []
    for t in range(1, 21):                     # 20 轮 × 3000 字
        trace.append({"turn": t, "type": "assistant", "text": "<tool>{}</tool>"})
        trace.append({"turn": t, "type": "observation", "text": "x" * 3000})
    s = probe_context._scan(trace, num_ctx=8192, budget_chars=24000)
    # 累计字符 = 3007 × 轮；token ≈ 字符/1.6
    # 第 5 轮 ≈ 15035 字符 ≈ 9397 token > 8192 → 越线
    # 第 8 轮 ≈ 24056 字符 > 24000 → 压缩该触发
    assert s["cross_turn"] == 5, s
    assert s["compact_turn"] == 8, s
    assert s["peak_chars"] == 3015 * 20, s     # 3000 + len("<tool>{}</tool>")
    assert probe_context._scan([], 8192, 24000) is None, "空轨迹必须返回 None，不许编 0"
    # 有真实压缩事件时，压缩轮必须取事件轮次，不能被"估算没到预算"盖掉
    real = [{"turn": 1, "type": "observation", "text": "x" * 2000},
            {"turn": 9, "type": "compact", "text": "c", "before": 9000, "after": 4000}]
    r = probe_context._scan(real, num_ctx=16384, budget_chars=15728)
    assert r["compact_turn"] == 9 and r["real_compact"] == 1, r


def _offtarget_counted_from_calls() -> None:
    """「跑错测试」必须从调用参数数，不能从返回文本数。

    锚定一开，返回文本里第一个 .py 是目标测试（提示头里替它跑的那次），
    它自己跑的那个排在后面 —— 于是"跑错"被数成 0。best r1 有锚定、实际跑错 8 次，
    归因表却记 2 次。这个错会让「锚定有效」这个结论凭空成立。
    """
    import evalrun
    decoy = ("⚠ 这不是本任务的目标测试。本任务要修的是 tests/test_report.py，"
             "你跑的是 tests/test_money_round.py。\n"
             "$ _tracepytest.py -q tests/test_report.py\n"
             "1 failed, 1 passed in 0.3s\n"
             "$ _tracepytest.py -q --no-header tests/test_money_round.py\n"
             "2 passed in 0.2s")
    tr = [
        {"turn": 1, "type": "assistant", "text":
         "<tool>" + '{"name": "run_tests", "args": {"path": "tests/test_money_round.py"}}'
         + "</tool>"},
        {"turn": 1, "type": "observation", "text": decoy},
    ]
    st = evalrun._trace_stats(tr, "tests/test_report.py")
    assert st["offtarget"] == 1, st
    assert st["runs"] == 1, st          # 一次调用就是一次，别把提示头里那次数进去
    # 全量跑不是"跑错"
    tr2 = [{"turn": 1, "type": "assistant", "text":
            "<tool>" + '{"name": "run_tests", "args": {"path": "tests"}}' + "</tool>"},
           {"turn": 1, "type": "observation", "text": "13 failed"}]
    assert evalrun._trace_stats(tr2, "tests/test_report.py")["offtarget"] == 0


def _new_batch_can_dodge_history() -> None:
    """开新一批必须能避开旧轮次和旧指纹。

    两次踩过：`--runs 5` 撞上 best 的 r0..r9（旧轮次闸 exit 2，白等）；
    真跑下去的话 `traces/<task>__<arm>__r<n>.json` 会被**同名覆盖**，
    而那是上一批唯一的一手证据。`--run-base` 就是为这个存在的。
    """
    import contextlib
    import io
    import json

    import arms
    import compare_arms

    tmp = Path(tempfile.mkdtemp())
    rj = tmp / "results.jsonl"
    old = [{"task": "t6_report", "arm": "best", "run": i, "passed": False,
            "code": "OLDFP", "turns": 15} for i in range(10)]
    rj.write_text("\n".join(json.dumps(r) for r in old) + "\n")

    # 从 0 开始跑 5 局：5..9 那几行覆盖不掉 → 必须报出来
    assert arms.stale_runs(["t6_report"], "best", 5, path=rj, base=0) == [("OLDFP", 9)]
    # 从 10 开始：0..9 全在窗口之外，谁都不覆盖谁 → 干净
    assert arms.stale_runs(["t6_report"], "best", 5, path=rj, base=10) == []

    # 两个脚本都得有 --run-base，不然"能避开"只是说法
    for script in ("lab/evalrun.py", "lab/arms.py"):
        h = __import__("subprocess").run(
            [__import__("sys").executable, script, "--help"],
            capture_output=True, text=True)
        assert h.returncode == 0, (script, h.stderr)
        assert "--run-base" in h.stdout, f"{script} 少了 --run-base"

    # --code latest：只比最新指纹，且必须明说排除了几行
    new = [{"task": "t6_report", "arm": "best", "run": 10, "passed": False,
            "code": "NEWFP", "turns": 12, "touch": {}, "gate_block": 0,
            "gate_detail": {}, "offpath_hit": 0, "offtarget": 0, "power": "AC"}]
    rj.write_text("\n".join(json.dumps(r) for r in old + new) + "\n")
    real_results, real_argv = compare_arms.RESULTS, __import__("sys").argv
    compare_arms.RESULTS = rj
    __import__("sys").argv = ["compare_arms.py", "t6_report", "--code", "latest"]
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            compare_arms.report(json.loads("[" + ",".join(
                json.dumps(r) for r in old + new) + "]"))
    finally:
        compare_arms.RESULTS = real_results
        __import__("sys").argv = real_argv
    out = buf.getvalue()
    assert "只比指纹 NEWFP" in out, out
    assert "排除 10 行" in out, out

    # 跑错列只算真的跑了：judge 臂 12 次企图全被拒 → 跑错必须是 0、裁判拒 12。
    # 两边都记的话同一件事被数两次，而且 judge 会看着像"污染了 12 次"。
    two = [{"task": "t6_report", "arm": "best", "run": 1, "passed": False,
            "code": "C", "turns": 8, "touch": {}, "gate_block": 0,
            "gate_detail": {}, "offpath_hit": 0, "offtarget": 20,
            "power": "AC", "judge_refused": 0},
           {"task": "t6_report", "arm": "judge", "run": 1, "passed": False,
            "code": "C", "turns": 8, "touch": {}, "gate_block": 0,
            "gate_detail": {}, "offpath_hit": 0, "offtarget": 12,
            "power": "AC", "judge_refused": 12}]
    buf2 = io.StringIO()
    with contextlib.redirect_stdout(buf2):
        compare_arms.report(two, ["judge", "best"])
    txt = buf2.getvalue().splitlines()
    # 从**右边**取列：中间那列「轮数中位/最大」自带空格，按表头下标取会整体错位。
    # 右边锚定只在一件事上失效——在表尾追加新列时，必须同步改这里。
    def cell(arm: str, off: int) -> str:
        row = [x for x in txt if x.startswith("t6_report") and arm in x.split()][0]
        return row.split()[off]
    # 右侧顺序：跑错 裁判拒 告知 p2p坏 提醒
    assert cell("judge", -5) == "0", txt       # 跑错=0（12 次企图全被拒，没真跑）
    assert cell("judge", -4) == "12", txt      # 裁判拒=12
    assert cell("best", -5) == "20", txt       # 没被拒的臂照旧数实跑

    # 不给 --code 时仍必须拒表（守卫不能被削弱成"默认只比最新"）
    __import__("sys").argv = ["compare_arms.py", "t6_report"]
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            compare_arms.report(old + new)
    except SystemExit as e:
        assert e.code == 2, e.code
    else:
        raise AssertionError("混版本没有拒表")
    finally:
        __import__("sys").argv = real_argv


def _nokw_probe_is_a_clean_counterfactual() -> None:
    """反事实探针只能改一件事：`money.py` 文档里的"四舍五入"。

    这个探针要回答的是"它第一眼选 money 是不是因为那四个字"。
    如果靶场变体还顺手改了别的东西，答案就作废 —— 所以逐文件比对，
    并且断言关键词只出现在 money.py、且被删干净了。
    """
    a = HERE.parent / "fixtures" / "repo"
    b = HERE.parent / "fixtures" / "repo_nokw"
    fa = {p.relative_to(a) for p in a.rglob("*")
          if p.is_file() and "__pycache__" not in p.parts}
    fb = {p.relative_to(b) for p in b.rglob("*")
          if p.is_file() and "__pycache__" not in p.parts}
    assert fa == fb, ("变体的文件集合不同", sorted(fa ^ fb))
    diff = [str(k) for k in sorted(fa) if (a / k).read_bytes() != (b / k).read_bytes()]
    assert diff == ["money.py"], ("只许改 money.py", diff)

    ma, mb = (a / "money.py").read_text(), (b / "money.py").read_text()
    assert ma.count("四舍五入") == 2, ma.count("四舍五入")
    assert mb.count("四舍五入") == 0, "关键词没删干净"
    # 关键词在**源码**里只出现在 money.py —— 否则这个反事实没有指向性。
    # （tests/ 里也有这个词，但两个变体的 tests 完全相同，不影响归因。）
    hits = [p.name for p in a.glob("*.py") if "四舍五入" in p.read_text()]
    assert hits == ["money.py"], hits
    thits = [p.name for p in (a / "tests").glob("*.py") if "四舍五入" in p.read_text()]
    assert thits, "tests 里本该也有这个词（它不随变体变，可作为对照）"
    # bug 一个字节都没动：两个靶场的 report 测试必须同样是红
    assert 'return float(d.quantize(Decimal("0.01")))' in mb, "bug 行被动了"

    import json
    d = json.loads((HERE.parent / "lab" / "tasks.json").read_text())
    t6b = [t for t in d["tasks"] if t["id"] == "t6b_report_nokw"]
    assert t6b, "探针任务没登记"
    t6b = t6b[0]
    assert t6b.get("fixture") == "repo_nokw", t6b
    assert t6b.get("probe") is True, "探针不能计入工程基准分"
    t6 = [t for t in d["tasks"] if t["id"] == "t6_report"][0]
    assert t6b["test"] == t6["test"] and t6b["prompt"] == t6["prompt"], \
        "探针的测试与提示必须与 t6 完全一致，否则不是同一个题"


def _aware_reports_collateral() -> None:
    """拒绝执行时，必须把"你改过的文件还有别的测试在测它"报出来。

    依据是量出来的：judge 臂 5/5 局都把 money.round_cents 改坏了
    （tests/test_contract.py::test_round_cents_returns_two_decimal_float 红），
    而它一次都不可能知道 —— 拒绝执行把"我弄坏了别的模块"的反馈通道关掉了。
    这一项保证那条通道被重新接上，并且只报事实、不给"你修好了"的暗示。
    """
    import shutil

    tmp = Path(tempfile.mkdtemp()) / "repo"
    shutil.copytree(HERE.parent / "fixtures" / "repo", tmp,
                    ignore=shutil.ignore_patterns(
                        "__pycache__", ".pytest_cache", "*.pyc"))
    import tools as T

    def flow(aware: bool) -> tuple[str, int]:
        # 每个变体都要一份干净靶场：上一个变体已经把 money.py 改坏了
        d = Path(tempfile.mkdtemp()) / "repo"
        shutil.copytree(tmp, d)
        t = T.Tools(root=d, target_test="tests/test_report.py",
                    single_judge=True, aware=aware, read_gate=False)
        t.read_file("money.py")
        t.edit_file("money.py", 'return float(d.quantize(Decimal("0.01")))',
                    'return int(d.quantize(Decimal("1")))')
        out = t.run_tests("tests/test_money_round.py")
        return out, t.judge_refused

    out, refused = flow(True)
    assert refused == 1, refused
    # 采到的次数必须 > 0：否则表里那列恒 0，"没生效"和"没触发"永远分不开
    t_probe = T.Tools(root=tempfile.mkdtemp()) if False else None
    assert "aware_reports" in __import__("inspect").getsource(T.Tools.__init__)
    assert "没有执行" in out, out[:200]
    assert "tests/test_contract.py" in out, "没报出契约测试被弄坏"
    assert "2 failed" in out or "failed" in out.split("tests/test_contract.py")[1][:40], out
    assert "不算你修好" in out or "只是**事实**" in out, "没说清楚那边的颜色不作数"

    quiet_out, _ = flow(False)
    assert "=== 另外" not in quiet_out, "aware 关掉时不该多这一段"
    assert "tests/test_contract.py" not in quiet_out, "aware 关掉时不该提别的测试"

    # 新臂必须真的存在，并且比 judge 正好多一个变量
    import arms
    assert "judge_aware" in arms.PRESETS
    assert arms.PRESETS["judge_aware"][0] == ["--single-judge", "--aware"]
    assert "--aware" in __import__("subprocess").run(
        [__import__("sys").executable, "lab/evalrun.py", "--help"],
        capture_output=True, text=True).stdout


def _dry_cmd_equals_real_cmd() -> None:
    """`--dry` 打印的命令必须和真正执行的命令逐字相同。

    这条是被真实事故逼出来的：arms 里 dry 和执行各拼一遍命令，于是
    `--run-base` 只加进了打印的那条，表上写 r10–r14、实际跑 r0–r4，
    覆盖了 5 个轨迹文件。凡是"同一件事写两遍"，都必须有这一条。
    """
    import contextlib
    import io

    import arms

    real = {"run": arms.subprocess.run,
            "preflight": arms.preflight,
            "power": arms.power_state,
            "stale": arms.stale_runs}

    class Done:
        returncode = 0

    seen: list[list[str]] = []

    def fake_run(cmd, **kw):
        seen.append(list(cmd))
        return Done()

    arms.subprocess.run = fake_run
    arms.preflight = lambda *a, **k: []
    arms.power_state = lambda: "AC"
    arms.stale_runs = lambda *a, **k: []

    def run(argv):
        seen.clear()
        out = io.StringIO()
        real_argv = __import__("sys").argv
        __import__("sys").argv = ["arms.py"] + argv
        try:
            with contextlib.redirect_stdout(out):
                arms.main()
        finally:
            __import__("sys").argv = real_argv
        return out.getvalue(), [c for c in seen if c and "evalrun.py" in c[1]]

    try:
        base_argv = ["--task", "t6_report", "--runs", "5",
                     "--arms", "judge,best", "--run-base", "10"]
        dry_out, _ = run(base_argv + ["--dry"])
        printed = [x.strip() for x in dry_out.splitlines() if "evalrun.py" in x]
        out2, executed = run(base_argv)
        assert len(printed) == 2 and len(executed) == 2, (printed, executed)
        for p_line, cmd in zip(printed, executed):
            assert p_line == " ".join(cmd), ("打印的和跑的不一样", p_line, cmd)
        assert all("--run-base" in c and "10" in c for c in executed), executed
        # best 臂必须带 --single-judge 才算真的和 judge 不同
        assert any("--single-judge" in c for c in executed), executed
        assert not any("--single-judge" in c and "judge" not in " ".join(c)
                       for c in executed)
        # 不传 --run-base 时不能凭空出现 "--run-base 0" 之外的东西
        _, no_base = run(["--task", "t6_report", "--runs", "2", "--arms", "best"])
        assert no_base and "--run-base" in no_base[0], no_base
    finally:
        arms.subprocess.run = real["run"]
        arms.preflight = real["preflight"]
        arms.power_state = real["power"]
        arms.stale_runs = real["stale"]


def _path_gate_binds_execution_path() -> None:
    """`path_gate` 必须在"没跑过测试"时放行，跑过之后只放行路径上的文件。

    这道闸要能证明两件事，否则读数没法解释：
    1) `_last_exec` 为空时**不拦** —— 否则第一次改动就被挡，闸是死锁不是纠偏；
    2) 有失败之后，路径外的文件改动**不落地**（文件内容逐字节不变），且计数器加一。
    计数器是前置判据：路拦恒为 0 时后面所有结论都不许解释，所以它必须能被数准。
    """
    import tools as T
    root = Path(tempfile.mkdtemp())
    (root / "money.py").write_text("X = 1\n")
    (root / "fmt.py").write_text("Y = 2\n")

    t = T.Tools(root=root, path_gate=True)
    assert t.path_block == 0, t.path_block
    # 1) 还没跑过任何测试：放行
    t._last_exec = set()
    msg = t.edit_file("money.py", "X = 1", "X = 11")
    assert "不在最近一次失败的执行路径里" not in msg, msg
    assert (root / "money.py").read_text() == "X = 11\n"
    assert t.path_block == 0, "没跑过测试就拦了 —— 这是死锁"

    # 2) 路径是 fmt.py：改 money 必须被拦，且文件不变
    t._last_exec = {"fmt.py"}
    before = (root / "money.py").read_text()
    msg = t.edit_file("money.py", "X = 11", "X = 111")
    assert "不在最近一次失败的执行路径里" in msg, msg
    assert "fmt.py" in msg, "拦截文案必须把它该去的地方说出来"
    assert (root / "money.py").read_text() == before, "被拦了却落地了 —— 闸没生效"
    assert t.path_block == 1, t.path_block

    # 3) 路径上的文件必须放行
    msg = t.edit_file("fmt.py", "Y = 2", "Y = 22")
    assert "不在最近一次失败的执行路径里" not in msg, msg
    assert (root / "fmt.py").read_text() == "Y = 22\n"
    assert t.path_block == 1, "放行一次不该加计数"

    # 4) 整文件重写走同一道闸
    msg = t.write_file("money.py", "X = 999\n")
    assert "不在最近一次失败的执行路径里" in msg, msg
    assert (root / "money.py").read_text() == before
    assert t.path_block == 2, t.path_block

    # 5) 闸关着时一律不拦（这是 best 臂，必须与加闸前逐字节一致）
    off = T.Tools(root=root, path_gate=False)
    off._last_exec = {"fmt.py"}
    off.edit_file("money.py", "X = 11", "X = 12")
    assert (root / "money.py").read_text() == "X = 12\n"
    assert off.path_block == 0, off.path_block


def _single_judge_refuses() -> None:
    """裁判唯一化：非目标测试必须被拒绝，且**真的没有去跑它**。

    这条挡的是「模型拿别人的绿当成功信号」（best r1 t10 绿 → t14 撤销正确修复）。
    断言里要看两件事：文案拒绝、以及 pytest 一次都没被叫去跑那个文件。
    """
    import subprocess
    import tools
    from pathlib import Path

    root = Path(tempfile.mkdtemp())
    (root / "tests").mkdir()
    (root / "tests" / "test_target.py").write_text("def test_ok():\n    assert True\n")
    (root / "tests" / "test_decoy.py").write_text("def test_no():\n    assert False\n")

    t = tools.Tools(root, target_test="tests/test_target.py", single_judge=True)
    seen: list[list[str]] = []
    real = subprocess.run

    class Fake:
        returncode = 1
        stdout = "1 failed in 0.01s"
        stderr = ""

    def spy(cmd, *a, **kw):
        seen.append([str(c) for c in cmd])
        return Fake()

    subprocess.run = spy
    try:
        out = t.run_tests("tests/test_decoy.py")
    finally:
        subprocess.run = real
    assert "没有执行" in out, out
    assert "只有一个裁判" in out, out
    # faker 插件每次加载 14 秒，跟这些测试毫无关系；必须显式关掉
    assert any("-p" in c and "no:faker" in c for c in seen), \
        f"run_tests 没关 faker 插件（每次白付十几秒）：{seen}"
    assert not any("test_decoy" in " ".join(c) for c in seen), \
        f"拒绝执行却真的跑了它：{seen}"
    assert any("test_target" in " ".join(c) for c in seen), \
        f"拒绝了却没有替它跑裁判：{seen}"

    # 全量跑仍然放行（那不是"别人的测试"，是自己检查有没有弄坏别处）
    assert t.run_tests("tests") is not None
    # 关掉开关时保持旧行为（只提醒不拒绝），否则就分不清是谁在起作用
    t2 = tools.Tools(root, target_test="tests/test_target.py", single_judge=False)
    subprocess.run = spy
    try:
        out2 = t2.run_tests("tests/test_decoy.py")
    finally:
        subprocess.run = real
    assert "没有执行" not in out2, out2


def _probe_red_sees_rename() -> None:
    """红灯后的动作必须真数得出来（不是恒 0 的列）。"""
    import probe_red
    tool = lambda n, **a: "<tool>" + __import__("json").dumps({"name": n, "args": a}) + "</tool>"
    tr = [
        {"turn": 1, "type": "assistant", "text": tool("read_file", path="fmt.py")},
        {"turn": 1, "type": "observation", "text": "def fmt_money(x): ..."},
        {"turn": 2, "type": "assistant", "text": tool("run_tests")},
        {"turn": 2, "type": "observation",
         "text": "1 failed, 22 passed in 0.4s\nFAILED tests/test_report.py::t"},
        {"turn": 3, "type": "assistant", "text": tool(
            "edit_file", path="fmt.py",
            old="def fmt_money(x):", new="def format_currency(a):\n    return 1")},
        {"turn": 3, "type": "observation", "text": "ok"},
        {"turn": 4, "type": "assistant", "text": tool("undo_edit")},
        {"turn": 4, "type": "observation", "text": "已撤销"},
        {"turn": 5, "type": "assistant", "text": tool(
            "edit_file", path="never.py", old="x", new="x" * 50)},
        {"turn": 5, "type": "observation", "text": "ok"},
    ]
    st = probe_red._scan(tr)
    assert st["red_edits"] == 3, st          # rename + undo + grow，都在红后
    assert st["rename"] == 1 and st["undo"] == 1 and st["grow"] == 1, st
    assert st["first_action"] == "rename", st
    assert st["unread"] == 1, st             # never.py 这局从没读过
    assert st["first_red"] == 2, st
    assert probe_red._scan([]) is None, "空轨迹必须返回 None"
    # 绿着的时候改，不算红后动作
    tr2 = [{"turn": 1, "type": "assistant", "text": tool("run_tests")},
           {"turn": 1, "type": "observation", "text": "23 passed in 0.2s"},
           {"turn": 2, "type": "assistant", "text": tool(
               "edit_file", path="a.py", old="ab", new="a")},
           {"turn": 2, "type": "observation", "text": "ok"}]
    assert probe_red._scan(tr2)["red_edits"] == 0, probe_red._scan(tr2)

    # --final：末态那一屏的红灯点的是谁。两臂都 FAIL 但 p2p 一真一假时，
    # 不看这一行就是在猜"它到底弄坏了谁"。
    import subprocess as sp
    tmpd = Path(tempfile.mkdtemp())
    (tmpd / "t6_report__best__r10.json").write_text(__import__("json").dumps(
        tr + [{"turn": 6, "type": "observation",
               "text": "FAILED tests/test_contract.py::test_total\n1 failed, 2 passed"}],
        ensure_ascii=False))
    (tmpd / "t6_report__judge__r10.json").write_text(__import__("json").dumps(
        tr + [{"turn": 6, "type": "observation", "text": "3 passed in 0.2s"}],
        ensure_ascii=False))
    o = sp.run([__import__("sys").executable, "lab/probe_red.py",
                "--dir", str(tmpd), "--final"],
               capture_output=True, text=True)
    assert o.returncode == 0, o.stderr
    assert "tests/test_contract.py::test_total" in o.stdout, o.stdout
    assert "3 passed" in o.stdout, o.stdout
    assert "--final" in sp.run([__import__("sys").executable, "lab/probe_red.py",
                                "--help"], capture_output=True, text=True).stdout

    # 「改回」必须认得出精确反向（t6 r1 的 t12 就是这种），且 --hit 能定位到行
    fix_old = 'quantize(Decimal("0.01"))'
    fix_new = 'quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)'
    tr3 = [
        {"turn": 1, "type": "assistant", "text": tool(
            "edit_file", path="fmt.py", old=fix_old, new=fix_new)},
        {"turn": 1, "type": "observation", "text": "ok"},
        {"turn": 2, "type": "assistant", "text": tool(
            "edit_file", path="fmt.py", old=fix_new, new=fix_old)},
        {"turn": 2, "type": "observation", "text": "ok"},
    ]
    st3 = probe_red._scan(tr3, hit=fix_old)
    assert st3["back"] == 1, st3          # 第二次正好是第一次的反向
    assert st3["hit"] == 1, st3           # 只有第一次的 old 含这段代码

    # 同构代码在两处时，命中必须按文件拆开数（否则 fmt 第 7 行和 money 第 8 行混成一个数）
    tr4 = [
        {"turn": 1, "type": "assistant", "text": tool(
            "edit_file", path="fmt.py", old=fix_old, new=fix_new)},
        {"turn": 1, "type": "observation", "text": "ok"},
        {"turn": 2, "type": "assistant", "text": tool(
            "edit_file", path="money.py", old=fix_old, new=fix_new)},
        {"turn": 2, "type": "observation", "text": "ok"},
    ]
    st4 = probe_red._scan(tr4, hit=fix_old)
    assert st4["hit"] == 2, st4
    assert st4["hit_by"] == {"fmt.py": 1, "money.py": 1}, st4
    h = __import__("subprocess").run(
        [__import__("sys").executable, "lab/probe_red.py", "--help"],
        capture_output=True, text=True)
    assert h.returncode == 0, h.stderr
    for flag in ("--run", "--seq", "--hit"):
        assert flag in h.stdout, f"probe_red 少了 {flag}"


def _inspect_edits_has_run() -> None:
    """读数器必须支持 --run：我给用户下过这条命令，它当时根本不存在。"""
    import subprocess
    h = subprocess.run([sys.executable, "lab/inspect_edits.py", "--help"],
                       capture_output=True, text=True)
    assert h.returncode == 0, h.stderr
    assert "--run" in h.stdout, "inspect_edits 少了 --run"
    assert "--path-any" in h.stdout, "inspect_edits 少了 --path-any"


def _compact_budget_from_num_ctx() -> None:
    """压缩预算必须由 num_ctx 推导，且压缩发生时真的在轨迹里留一条事件。

    2026-12-17 查出来的事：预算是写死的 24000 **字符**，和 num_ctx（token）之间
    没有任何换算；70 局里压缩一次都没触发（峰值字符中位 9402），而峰值 token
    中位 5876 早越过模型档位。也就是说上下文管理在这 70 局里是死代码——
    它没有让任何一项读数变红，所以从来没人发现。
    """
    from agent import Agent, token_budget_chars, CHARS_PER_TOKEN, compact

    # 换算：8192 token ×0.6 余量 ×1.6 字符/token
    assert token_budget_chars(8192) == int(8192 * 0.6 * CHARS_PER_TOKEN)
    assert token_budget_chars(16384) > token_budget_chars(8192)
    assert token_budget_chars(64) == 2000, "再小的档位也要留一个能干活的下限"

    ag = Agent(root=HERE.parent / "fixtures" / "repo", num_ctx=100, verbose=False)
    assert ag.budget == 2000, ag.budget
    msgs = [{"role": "system", "content": "S"}] + [{"role": "user", "content": "x" * 3000}] * 3
    out = ag._maybe_compact(msgs, 3)
    assert sum(len(m["content"]) for m in out) < sum(len(m["content"]) for m in msgs)
    ev = [t for t in ag.trace if t.get("type") == "compact"]
    assert len(ev) == 1 and ev[0]["after"] < ev[0]["before"], ag.trace
    # 不该压缩的时候必须一条事件都不留
    ag.trace.clear()
    ag._maybe_compact([{"role": "user", "content": "short"}], 1)
    assert not ag.trace, "没超预算却记了压缩事件"


def _ctx_mismatch_is_visible() -> None:
    """num_ctx 不进指纹，所以混档必须在表上现形，不能靠人记得。

    第四十三轮的事故：`best` 5 局 16384，`pathgate` 前 2 局 8192 —— 新终端没有
    重新 `export LLM_NUM_CTX`，`evalrun` 退回默认 8192，预算从 15728 掉到 7864 字符。
    两臂并排，指纹一样，表看不出任何异常，而那 2 局的读数根本没有可比性。

    这里钉三条：
    1) `ctx_spread` 能数出每臂用过的档位；
    2) **臂内**混两档 → 拒表（n 是假的，必须 exit 2，不能只是警告）；
    3) **臂间**不同 → 只警告，但要把每臂的档位印出来（拒表就没人看得到表了）。
    """
    import contextlib
    import io

    import compare_arms

    rows = ([{"task": "t6_report", "arm": "best", "run": i, "passed": False,
              "turns": 20, "num_ctx": 16384} for i in range(5)]
            + [{"task": "t6_report", "arm": "pathgate", "run": i, "passed": False,
                "turns": 3, "num_ctx": 8192} for i in range(2)])
    assert compare_arms.ctx_spread(rows) == {"best": {16384}, "pathgate": {8192}}

    tmp = Path(tempfile.mkdtemp())
    rj = tmp / "results.jsonl"
    rj.write_text("")
    real_results, real_argv = compare_arms.RESULTS, __import__("sys").argv
    compare_arms.RESULTS = rj
    __import__("sys").argv = ["compare_arms.py", "t6_report"]
    try:
        # 3) 臂间不同：出表，但必须同时印出两臂的档位和"不能横向比"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            compare_arms.report(rows)
        out = buf.getvalue()
        assert "best=16384" in out and "pathgate=8192" in out, out
        assert "不能横向比" in out, out
        assert "t6_report" in out, "臂间不同不该拒表"

        # 2) 臂内混档：直接 exit 2（SystemExit），且不许打出数据行
        mixed = rows + [{"task": "t6_report", "arm": "pathgate", "run": 9,
                         "passed": False, "turns": 6, "num_ctx": 16384}]
        buf = io.StringIO()
        code = 0
        try:
            with contextlib.redirect_stdout(buf):
                compare_arms.report(mixed)
        except SystemExit as e:
            code = e.code
        assert code == 2, code
        assert "两个以上 num_ctx" in buf.getvalue(), buf.getvalue()
    finally:
        compare_arms.RESULTS = real_results
        __import__("sys").argv = real_argv


def _circuit_break_ignores_gates() -> None:
    """熔断必须分清「模型打转」和「harness 把动作收走了」。

    第四十三轮的事故：`pathgate` 5 局里 3 局 `agent_final` 写"最后一次有新进展在
    第 0 轮" —— 工作区**一次都没被改过**，因为第一次编辑就被 `path_gate` 拦了。
    旧口径只看写盘，于是"被拦"和"重读同一行"在它眼里一模一样，连续 6 轮就判死。
    它当时刚读完 `report.py`、`fmt.py`，正走到正确文件门口。

    这里钉四条：
    1) 读到**新**文件算新状态（探索期本来就只有读）；
    2) 重读同一份不算（否则打转永远熔断不了）；
    3) 被闸拒绝的轮不增加 `blocks`，只累计 `blocked`；
    4) `blocked` 撞到阈值要停，且文案与 CIRCUIT_BREAK 不同（不然分不清两种死）。
    """
    from agent import next_progress

    d0 = "digest-0"
    states = {(d0, frozenset())}

    # 1) 读到新文件 → 新状态，blocks 清零
    blocks, progress, blocked, stop = next_progress(
        states, (d0, frozenset({"fmt.py"})), False, 3, 2, 0, 7)
    assert (blocks, progress, blocked, stop) == (0, 7, 0, ""), (blocks, progress, blocked, stop)
    assert (d0, frozenset({"fmt.py"})) in states, "新状态没被记下来，下一轮会重复算新"

    # 2) 重读同一份 → 算打转
    blocks, progress, blocked, stop = next_progress(
        states, (d0, frozenset({"fmt.py"})), False, 0, 7, 0, 8)
    assert (blocks, progress) == (1, 7), (blocks, progress)

    # 3) 被闸拒绝 → blocks 不动，blocked 涨
    blocks, progress, blocked, stop = next_progress(
        states, (d0, frozenset({"fmt.py"})), True, 4, 7, 0, 9)
    assert (blocks, blocked, stop) == (4, 1, ""), (blocks, blocked, stop)

    # 4) 连续被拒到阈值 → 停，且文案可区分
    blocks, progress, blocked, stop = next_progress(
        states, (d0, frozenset({"fmt.py"})), True, 4, 7, 5, 14)
    assert blocked == 6 and "STUCK_ON_GATE" in stop, (blocked, stop)
    assert "CIRCUIT_BREAK" not in stop, "两种死必须能分开数"
    assert blocks == 4, "被拒的轮不许污染 blocks"

    # 工具侧：闸拦一次，refusals 必须涨（agent 就是靠这个差值判断"这轮被收走了"）
    import tools as T
    root = Path(tempfile.mkdtemp())
    (root / "money.py").write_text("X = 1\n")
    (root / "fmt.py").write_text("Y = 2\n")
    t = T.Tools(root=root, path_gate=True)
    t._last_exec = {"fmt.py"}
    assert t.refusals == 0
    t.edit_file("money.py", "X = 1", "X = 2")
    assert t.refusals == 1, "闸拦了但 refusals 没涨 —— 熔断会继续把它当打转"


def _battery_blocks_a_batch() -> None:
    """电池供电必须让整批**跑不起来**，不能只是一行警告。

    第四十五轮：`best` 有一局 26983 秒（7.5 小时）、单轮 1124 秒 —— 合盖睡眠把
    耗时伪造成了几小时，而那一批 20 局的估时是 105 分钟。警告打印过，没人拦。
    同一件事还会把 `secs_per_turn` 这类判据整列废掉，所以：
    1) `arms` 在 BATTERY 下 return 2，且**一次 subprocess 都不许调**；
    2) `evalrun` 也要拒（有人直接调它），`--force-battery` 才放行；
    3) 已经跑出来的污染行必须被标 `suspect`（单轮 >60 秒），出表时单独提示。
    """
    import contextlib
    import io

    import arms
    import evalrun

    real_power, real_argv, real_run = arms.power_state, __import__("sys").argv, arms.subprocess.run
    calls = []

    def spy(*a, **k):
        calls.append(a)
        raise AssertionError("电池下不许真的开跑")

    arms.power_state = lambda: "BATTERY"
    arms.subprocess.run = spy
    __import__("sys").argv = ["arms.py", "--task", "t6_report", "--runs", "10",
                              "--arms", "best"]
    buf = io.StringIO()
    rc = 0
    try:
        with contextlib.redirect_stdout(buf):
            rc = arms.main()
    finally:
        arms.power_state, arms.subprocess.run = real_power, real_run
        __import__("sys").argv = real_argv
    assert rc == 2, rc
    assert not calls, calls
    assert "电池" in buf.getvalue(), "拒绝的时候必须说清为什么"

    # evalrun 侧：电池下没有 --force-battery 就必须拒
    ap = evalrun.build_parser()
    assert "--force-battery" in ap.format_help()

    # 污染行的判定：单轮 >60 秒
    import compare_arms
    rows = [{"task": "t6_report", "arm": "best", "run": 403, "passed": False,
             "turns": 24, "num_ctx": 16384, "power": "BATTERY",
             "secs_per_turn": 1124.0, "suspect": True}]
    tmp = Path(tempfile.mkdtemp())
    (tmp / "results.jsonl").write_text("")
    real_results = compare_arms.RESULTS
    compare_arms.RESULTS = tmp / "results.jsonl"
    __import__("sys").argv = ["compare_arms.py", "t6_report"]
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out):
            compare_arms.report(rows)
    finally:
        compare_arms.RESULTS = real_results
        __import__("sys").argv = real_argv
    txt = out.getvalue()
    assert "耗时类判据作废" in txt, txt
    assert "电源" in txt and "BATTERY" in txt, txt


def main() -> int:
    print(f"Python {sys.version.split()[0]}  {HERE}")
    for name, fn in (
        ("模块可导入", _imports),
        ("--help 可构造可渲染（含裸 % 地狱）", _help_renders),
        ("轨迹统计口径", _trace_stats),
        ("语义空改动闸 + 参考解真的能变绿", _skeleton_and_gate),
        ("失败摘要含执行路径且在前、哨兵已删", _digest_has_exec_path),
        ("任务清单与测试文件对得上", _tasks_spec),
        ("所有 help 无裸 %（3.15 注册期不崩）", _help_percent),
        ("每道闸都真的被数到（不是恒为 0 的列）", _gate_counting),
        ("跑错测试文件时先报目标测试的真实结果", _offtarget_banner),
        ("靶场干净（没有 __pycache__ / .pyc）", _fixture_pristine),
        ("harness 指纹可用", _code_fp_stable),
        ("同一臂混版本时不替代出表", _mixed_version_guard),
        ("臂写盘失败时整批中止（不再跑后面的臂）", _disk_full_aborts_batch),
        ("历史旧轮次会让归因表拒表，开跑前先拦", _stale_runs_block_batch),
        ("P2 读数器真的数出振荡/套娃/改空（不是恒 0）", _probe_loops_counts),
        ("上下文读数器算对越线轮/压缩轮（字符 vs token）", _probe_context_scan),
        ("压缩预算由 num_ctx 推导且真会触发", _compact_budget_from_num_ctx),
        ("读数器真的支持 --run（下过的命令必须存在）", _inspect_edits_has_run),
        ("红灯之后的动作真数得出来（不是恒 0 的列）", _probe_red_sees_rename),
        ("裁判唯一化：非目标测试被拒绝且真的没跑", _single_judge_refuses),
        ("新一批能避开旧轮次与旧指纹（--run-base / --code）", _new_batch_can_dodge_history),
        ("--dry 打印的命令与真正执行的一致", _dry_cmd_equals_real_cmd),
        ("拒绝执行时会把\"你弄坏了别的模块\"报出来（aware）", _aware_reports_collateral),
        ("反事实探针只删了 money.py 里的那四个字", _nokw_probe_is_a_clean_counterfactual),
        ("跑错测试从调用参数数（不从返回文本）", _offtarget_counted_from_calls),
        ("path_gate 只放行执行路径上的文件、空路径不拦", _path_gate_binds_execution_path),
        ("num_ctx 混档必须现形（臂内拒表 / 臂间警告）", _ctx_mismatch_is_visible),
        ("熔断分得清打转与被闸拒绝（读新文件也算进展）", _circuit_break_ignores_gates),
        ("电池供电让整批跑不起来（且污染行被标出来）", _battery_blocks_a_batch),
    ):
        check(name, fn)
    print()
    if fails:
        print(f"{len(fails)} 项失败 —— 不要推送")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
