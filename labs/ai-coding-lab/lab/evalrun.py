"""评测器：任务 → 沙箱副本 → 跑 agent → 还原 tests → 判分。

判分三段（这就是 eval 的全部科学含量）：
  1) fail_to_pass  目标测试必须由红变绿
  2) pass_to_pass  其它测试不能由绿变红（防回归，防止 agent 到处乱改）
  3) tests/ 在判分前强制还原（防止 agent 改测试作弊）
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
FIXTURE = HERE.parent / "fixtures" / "repo"

# 复制靶场时永远别带上生成物。2026-12-16 用户那台机器上，
# 磁盘被写到 0 字节，报错的样子是"复制 test_textstat.cpython-315.pyc 失败"——
# 一个跟实验毫无关系的字节数把整批 best 臂打死了。
COPY_IGNORE = shutil.ignore_patterns("__pycache__", ".pytest_cache", "*.pyc")
RESULTS = HERE.parent / "results.jsonl"
# 每批 trace 单独归档：sandbox/<task>_r<n> 会被下一批原地覆盖，
# 这已经让我两次拿不到"上一批到底碰了哪些文件"。归档后永不丢。
ARCHIVE = HERE.parent / "traces"


# 每道闸的拒绝文案里挑一个**只属于它**的短语。计数器靠这个认闸。
#
# 2026-12-16 教训：这个函数原来只数读后改闸的「你还没看过」，
# 于是语义空改动闸拦了多少次、根本无处可读 —— 归因表上那个 0
# 不是"闸没触发"，是"计数器天生看不见它"。一条永远读到 0 的列
# 和一条永远显示 ok 的检查一样危险：它会让人得出反向结论。
GATE_MARKS = {
    "noop": "只动了引号或空白",
    "emptyop": "old 和 new 完全一样",
    "read": "你还没看过",
}


DIRS = {"", ".", "tests", "tests/"}


def _calls(trace: list[dict]) -> list[tuple[str, dict]]:
    """把 tool 调用还原成 (名字, 参数)。"""
    import json as _json
    import re
    out = []
    for t in trace:
        if t.get("type") != "assistant":
            continue
        for m in re.finditer(r"<tool>(.*?)</tool>", t.get("text", ""), re.S):
            try:
                obj = _json.loads(m.group(1))
            except _json.JSONDecodeError:
                continue
            out.append((obj.get("name", "?"), obj.get("args") or {}))
    return out


def _runs(trace: list[dict]) -> list[str]:
    """它到底跑过哪些测试 —— **从调用参数读，不从返回文本读**。

    原来是从 observation 文本里找 `_tracepytest.py … xxx.py`。锚定一开，
    返回文本里第一个 .py 是**目标测试**（提示头里替它跑的那次），它自己跑的那个
    排在后面，于是"跑错"被数成 0。结果：「锚定把跑错从 30 压到 0」这个结论
    有一半是计数器看不见，不是它改了行为（best r1 有锚定，实际跑错 8 次）。
    """
    return [(a.get("path") or "tests") for n, a in _calls(trace) if n == "run_tests"]


def _trace_stats(trace: list[dict], target: str = "") -> dict:
    """从轨迹里直接算三个诊断量，不用事后拿脚本去 grep 转义引号。

    历史上这件事我干错过：在 trace.json 原文上找 `"path":`，
    而 tool 调用是字符串里嵌的 JSON、引号全被转义，正则永远 0 条 ——
    于是我拿 10 个空字典当成了"它没碰过任何文件"的证据。算在这里，
    数据就长在结果行里，不再依赖一次性脚本。
    """
    import collections
    import re
    touch = collections.Counter()
    gates = collections.Counter()
    offp = 0
    for t in trace:
        txt = t.get("text", "")
        if t.get("type") == "assistant":
            nm = re.search(r'"name":\s*"(\w+)"', txt)
            pm = re.search(r'"path":\s*"([^"]+)"', txt)
            if nm and pm:
                touch[f"{nm.group(1)}:{pm.group(1)}"] += 1
        else:
            for k, mark in GATE_MARKS.items():
                gates[k] += txt.count(mark)
            offp += txt.count("不在这次失败的执行路径里")
    runs = _runs(trace)
    offt = sum(1 for r in runs
               if target and r.rstrip("/") not in DIRS and r.rstrip("/") != target)
    return {"touch": dict(touch), "gate_block": sum(gates.values()),
            "gate_detail": dict(gates), "offpath_hit": offp,
            "offtarget": offt, "runs": len(runs)}


def run_pytest(root: Path, targets: list[str]) -> tuple[int, str]:
    # 同 tools.run_tests：faker 的 pytest 插件每次加载 14 秒，判分要跑好几遍，
    # 光插件就吃掉几分钟。判分用的是同一批测试，关掉插件不影响结论。
    cmd = [sys.executable, "-m", "pytest", "-q", "--no-header",
           "-p", "no:faker", "-p", "no:cacheprovider", *targets]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    r = subprocess.run(cmd, cwd=root, capture_output=True, text=True,
                       timeout=300, env=env)
    return r.returncode, (r.stdout + r.stderr)


def power_state() -> str:
    """Mac 上记一下是不是在用电池。电池模式下 GPU 被限速，每轮会慢 3-4 倍
    （实测 3.3s/轮 → 13.2s/轮），不记下来的话，跨天的耗时数字就没法比。"""
    try:
        r = subprocess.run(["pmset", "-g", "batt"], capture_output=True,
                           text=True, timeout=5)
        first = (r.stdout.splitlines() or [""])[0]
        if "AC Power" in first:
            return "AC"
        if "Battery Power" in first:
            return "BATTERY"
    except Exception:
        pass
    return "?"


def code_fp() -> str:
    """当前 harness 的指纹：lab/ 下所有 .py 的内容哈希，取前 8 位。

    为什么必须有：2026-12-16 那批 best 臂跑到一半磁盘满了，前 9 行是**上一版代码**
    跑出来的、第 10 行是新代码跑出来的，而归因表把 10 行当成一个臂统计。
    混版本比没有结论更坏——它给出一个看起来正常的数字。
    """
    import hashlib
    h = hashlib.sha1()
    for f in sorted(HERE.glob("*.py")):
        h.update(f.name.encode())
        h.update(f.read_bytes())
    return h.hexdigest()[:8]


def baseline_green(all_tests: list[str], fixture=None) -> list[str]:
    """在未修改的基线上，哪些测试文件本来就是绿的。

    真实基准（如 SWE-bench）的 PASS_TO_PASS 就是这么来的：
    只有"改动前就是绿的"才能进回归集。基线全红的项目没有回归信号，
    这本身就是一个重要的评测结论。
    """
    fix = Path(fixture) if fixture else FIXTURE
    tmp = HERE.parent / "sandbox" / f"_baseline_{fix.name}"
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(fix, tmp, ignore=COPY_IGNORE)
    green = []
    for t in all_tests:
        rc, _ = run_pytest(tmp, [t])
        if rc == 0:
            green.append(t)
    shutil.rmtree(tmp, ignore_errors=True)
    return green


def score(root: Path, fail_test: str, other_tests: list[str]) -> tuple[bool, bool, str]:
    # 判分前强制还原 tests/，杜绝改测试作弊
    shutil.rmtree(root / "tests", ignore_errors=True)
    shutil.copytree(FIXTURE / "tests", root / "tests", ignore=COPY_IGNORE)
    rc_fail, out_fail = run_pytest(root, [fail_test])
    rc_reg, out_reg = run_pytest(root, other_tests) if other_tests else (0, "")
    return rc_fail == 0, rc_reg == 0, (out_fail + out_reg)[-2500:]


def _add(ap: "argparse.ArgumentParser", *a, **kw):
    """add_argument 的包装：把 help 里的裸 % 转义成 %%。

    argparse 把 help 当 % 格式串处理。Python 3.12 在 --help 时才炸，
    3.15 **在 add_argument 那一刻就校验**（_check_help），所以"建完 parser
    再统一转义"在 3.15 上是死路——必须先转义再注册。
    这个坑很蠢但很贵：本地 3.12 跑得好好的，用户机器上整批臂全部退出码 1。
    """
    if "help" in kw and isinstance(kw["help"], str):
        kw["help"] = kw["help"].replace("%", "%%")
    return ap.add_argument(*a, **kw)


def trace_overwrites(task_ids: list[str], arm: str, runs: int, base: int,
                     archive=None) -> list[str]:
    """开跑前先算：这批会踩掉哪些已经存在的轨迹文件。

    轨迹是**可再生但不可恢复**的一手证据 —— 重跑得到的是另一局，不是这一局。
    第三十八轮就是这么丢了 5 个：`--run-base` 只进了 dry 的命令，实际跑 r0–r4。
    编号算错这种 bug 会一直有，所以让"覆盖"变成一件必须先说出口的事。
    """
    arch = Path(archive) if archive else ARCHIVE
    out: list[str] = []
    for tid in task_ids:
        for k in range(runs):
            f = arch / f"{tid}__{arm}__r{base + k}.json"
            if f.exists():
                out.append(f.name)
    return out


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser()
    _add(ap, "--task", action="append", help="只跑指定任务 id，可重复")
    _add(ap, "--runs", type=int, default=1, help="每个任务重复次数（用来算 pass@k）")
    _add(ap, "--path-gate", action="store_true",
                    help="只许改最近一次失败的执行路径里出现过的文件（不在路径上的改动不落地）")
    _add(ap, "--aware", action="store_true",
                    help="裁判拒绝时附带\"你改过的文件还有哪些测试在测它\"（只报有没有弄坏）")
    _add(ap, "--force-battery", action="store_true",
                    help="电池供电下也跑（默认拒绝：GPU 限速 3-4 倍，睡眠还会伪造耗时）")
    _add(ap, "--force-overwrite", action="store_true",
                    help="允许覆盖已存在的 traces/<task>__<arm>__r<n>.json"
                         "（默认拦下：轨迹不可恢复，覆盖前必须先说出口）")
    _add(ap, "--run-base", type=int, default=0,
                    help="轮次编号从几开始。开新一批时用它避开旧沙箱与旧归档"
                         "（traces/<task>__<arm>__r<n>.json 会被同名覆盖）")
    _add(ap, "--model", default=os.getenv("LLM_MODEL", "qwen2.5-coder:7b-instruct"))
    _add(ap, "--base-url", default=os.getenv("LLM_BASE_URL",
                                                    "http://127.0.0.1:11434/v1"))
    _add(ap, "--api-key", default=os.getenv("LLM_API_KEY", "ollama"))
    _add(ap, "--max-turns", type=int, default=24)
    _add(ap, "--verbose", action="store_true")
    _add(ap, "--stack", action="store_true",
                    help="失败摘要里带 traceback 调用链（错在哪几个文件、第几行、哪个函数）。"
                         "默认关，保证历史基线可比。")
    _add(ap, "--offpath", dest="offpath", action="store_true",
                    help="打开「你改的文件不在失败执行路径里」这句提醒。默认关："
                         "它是负面结论——提醒每局都触发，到访率 45% 反而低于不提醒的 50%。"
                         "「别去哪」进不了 7B 的决策，「该去哪」排在最前面才进得去。")
    _add(ap, "--read-gate", dest="read_gate", action="store_true",
                    help="打开「改之前必须先 read_file」这道闸。默认关："
                         "实测与不加闸无差别（到访率 85% vs 80%、轮数 8 vs 8、通过 1 vs 1），"
                         "而它多花一轮。读过之后照样会抄错 old，所以它治的不是那个病。")
    _add(ap, "--arm", default="",
                    help="这一批的名字（例如 off / first）。结果行和 trace 归档都带它，"
                         "这样一批一个变量，事后还能按名字对比。")
    _add(ap, "--single-judge", dest="single_judge", action="store_true",
                    help="裁判唯一化：非目标的 run_tests 直接拒绝执行，只跑目标测试。"
                         "锚定只是把目标测试输出附在别人结果前后，模型仍会拿「别人的绿」"
                         "当成功信号（best r1：t10 绿 → t14 撤销正确修复）。")
    _add(ap, "--no-anchor", dest="anchor", action="store_false",
         help="关掉目标测试锚定：跑别的测试文件也照样把红灯算成你的失败（旧行为）")
    _add(ap, "--no-noop-gate", dest="noop_gate", action="store_false",
                    help="允许「只改引号/空白」的编辑落地。默认禁止：这类改动语义上等于没改，"
                         "工具却回报 OK，模型据此以为改过了、接着去改同一行第二处。")
    _add(ap, "--exec-first", dest="exec_first", action="store_true",
                    help="把执行路径放到失败断言之【前】。摘要就七八行，位置就是权重。")
    _add(ap, "--no-exec-trace", dest="exec_trace", action="store_false",
                    help="关掉失败摘要里的执行路径。默认开：它对 wrong-value 类 bug "
                         "是唯一能指出「错值来自哪个文件」的证据（t6 到访率 50% → 85% 的"
                         "前提），不是消融项。关掉只为复现早期基线。")
    _add(ap, "--no-exec-first", dest="exec_first", action="store_false",
                    help="把执行路径放回断言之【下】。默认放在上面：同一句话，"
                         "位置从下面挪到上面，t6 到访率 50% → 85%、轮数中位 11 → 8。")
    _add(ap, "--repo-map", dest="repo_map", action="store_true",
                    help="把仓库结构（顶层定义 + import 边）注入 system prompt。"
                         "只治'看不见结构'这一类失败，其余全同。")
    _add(ap, "--native", action="store_true",
                    help="用原生 tool calling（OpenAI tools 协议）代替手写文本协议。"
                         "只有一个变量，其余全同。")
    ap.add_argument("--num-ctx", type=int, default=None,
                    help="模型上下文档位（token）：默认读 LLM_NUM_CTX，再不行 8192")
    return ap


def main() -> None:
    ap = build_parser()
    args = ap.parse_args()

    spec = json.loads((HERE / "tasks.json").read_text())
    tasks = [t for t in spec["tasks"] if not args.task or t["id"] in args.task]

    from agent import Agent, token_budget_chars, CHARS_PER_TOKEN  # 延迟导入，--help 不需要模型

    if getattr(args, "native", False):
        # 这条通道在 qwen2.5-coder:7b-instruct 上已经实测证伪（见 RESULTS 第七轮读结果）：
        # 它每次都产出结构正确的调用，但就是不肯加 <tool_call> 包裹，而 Ollama
        # 的解析器只认标签。留着这个开关是给别的模型/端点用的，不是给它。
        print("⚠ --native：本模型（qwen2.5-coder 系）实测拿不到 tool_calls，"
              "整轮会退化成纯文本。除非你先跑 probe_tools.py 看到 A 就通，"
              "否则默认的文本协议才是能用的那条。\n")
    num_ctx = args.num_ctx or int(os.getenv("LLM_NUM_CTX") or 8192)
    # 来源必须说出口。第四十三轮：新开一个终端没重新 export，退回默认 8192，
    # 预算从 15728 掉到 7864 字符，而 num_ctx **不进指纹** —— 5 局 16384 和
    # 2 局 8192 在表上并排、看不出任何异常。静默取默认值就是这种账的来源。
    src = ("命令行" if args.num_ctx
           else ("LLM_NUM_CTX" if os.getenv("LLM_NUM_CTX") else "默认值"))
    budget = token_budget_chars(num_ctx)
    print(f"上下文预算 {budget} 字符（num_ctx={num_ctx} ×0.6 ×{CHARS_PER_TOKEN}，"
          f"来源：{src}）—— 超过它就压缩；低于它说明这一局根本用不到上限")
    if src == "默认值":
        print("⚠ num_ctx 用的是默认 8192（没给 --num-ctx，也没有 LLM_NUM_CTX）。"
              "本机实验配置是 16384：换终端后忘了 export 就会落到这里，"
              "而它不进指纹，混进同一臂里表上看不出来。确认要跑再继续。")
    fix_root = (HERE.parent / "fixtures" / spec["fixture"]
                if spec.get("fixture") else FIXTURE)
    green_before = baseline_green(spec["all_tests"], fix_root)
    power = power_state()
    print(f"基线绿：{green_before or '（无）'}")
    if not green_before:
        # 没有基线绿 ⇒ pass_to_pass 是空判定 ⇒ 任何只让目标测试变绿的运行都会"通过"，
        # 包括把 tests/ 改坏的那种。这不是难度问题，是判分失效。
        print("!! 一个基线绿文件都没拿到：pytest 可能跑不起来（解释器/依赖/路径问题）。\n"
              "   此时 pass_to_pass 形同虚设，判分不可信，本批不跑。\n"
              f"   自查：{sys.executable} -m pytest -q tests/test_stable.py\n"
              f"   在 {fix_root} 下执行。")
        return
    if power == "BATTERY":
        # 第四十五轮：电池 + 合盖睡眠，best 有一局跑了 26983 秒（7.5 小时），
        # 单轮 1124 秒。耗时列被彻底伪造，而那一整批 20 局换了 105 分钟的估时。
        # 只在屏幕上警告是没有用的 —— 要让它跑不起来。
        if not getattr(args, "force_battery", False):
            print("✗ 电池供电，本批不跑。\n"
                  "  GPU 被限速 3-4 倍；合盖/睡眠还会把单局耗时伪造成几小时，"
                  "耗时类判据（secs/轮、secs）全部作废。\n"
                  "  插上电源，或用 `caffeinate -dimsu` 包住命令避免睡眠；\n"
                  "  确认这批只要通过率、不要耗时，再加 --force-battery。")
            return 2
    print()

    FP = code_fp()             # 整批共用一个指纹，写进每一行
    print(f"harness 指纹 {FP}（lab/*.py 内容哈希；混版本的行不能在同一个臂里比较）")

    arm_name = getattr(args, "arm", "") or "default"
    ov = trace_overwrites([t["id"] for t in tasks], arm_name, args.runs,
                          int(getattr(args, "run_base", 0) or 0))
    if ov and not getattr(args, "force_overwrite", False):
        print(f"\n✗ 这批会覆盖 {len(ov)} 个已存在的轨迹文件：")
        for x in ov[:6]:
            print(f"    {x}")
        if len(ov) > 6:
            print(f"    ……还有 {len(ov) - 6} 个")
        print("  轨迹重跑得到的是另一局，不是这一局 —— 覆盖不可恢复。")
        print("  要么换 --run-base 开新一批，要么确认这些旧局已经不需要了再加 --force-overwrite。")
        print("  整批 0 秒损失，什么都没跑。")
        return 4

    rows = []
    excep_streak = 0          # 连续"模型调用异常"次数
    for task in tasks:
        others = [t for t in green_before if t != task["test"]]
        base = int(getattr(args, "run_base", 0) or 0)
        for _i in range(args.runs):
            i = base + _i                      # 对外可见的轮次编号
            work = HERE.parent / "sandbox" / f"{task['id']}_r{i}"
            shutil.rmtree(work, ignore_errors=True)
            shutil.copytree(fix_root, work, ignore=COPY_IGNORE)

            t0 = time.time()
            ag = Agent(root=work, model=args.model, base_url=args.base_url,
                       api_key=args.api_key, max_turns=args.max_turns,
                       verbose=args.verbose, target_test=task["test"], num_ctx=num_ctx,
                       native=getattr(args, "native", False),
                       repo_map=getattr(args, "repo_map", False),
                       stack=getattr(args, "stack", False),
                       exec_trace=getattr(args, "exec_trace", False),
                       read_gate=getattr(args, "read_gate", True),
                       offpath=getattr(args, "offpath", True),
                       exec_first=getattr(args, "exec_first", False),
                       noop_gate=getattr(args, "noop_gate", True),
                       anchor=getattr(args, "anchor", True),
                       single_judge=getattr(args, "single_judge", False),
                       aware=getattr(args, "aware", False),
                       path_gate=getattr(args, "path_gate", False))
            try:
                res = ag.run(task["prompt"])
            except Exception as e:      # 模型没起、网络断了，别让整轮崩掉
                res = {"ok": False, "turns": 0,
                       "final": f"EXCEPTION {type(e).__name__}: {e}"}

            try:
                ok_fail, ok_reg, detail = score(work, task["test"], others)
            except (OSError, shutil.Error) as e:
                # 磁盘满是最常见的一种，而且它和实验完全无关。
                # 原来它会一路抛到 main 外面，把整批打成"退出码 1"，
                # 而归因表照样拿着旧行出表 —— 这是最坏的一种失败：看起来有数据。
                print(f"\n!!! 判分阶段写盘失败：{e}")
                print("   多半是磁盘满了。清一下再来：")
                print("     du -sh sandbox traces")
                print("     rm -rf sandbox/* && find . -name __pycache__ -prune -exec rm -rf {} +")
                print("   ★ 本批不算数：同一臂里的行现在混着两个版本，别拿去比较。")
                return 3
            passed = ok_fail and ok_reg
            # 每轮耗时单独记一条：总时长没法区分"轮数多"和"每轮变慢"，
            # 而这两件事的修法完全不同（压缩上下文 vs 换机器/换模型）。
            dts = [t.get("dt", 0) for t in ag.trace if t.get("dt")]
            row = {
                "task": task["id"], "run": i, "passed": passed,
                "probe": bool(task.get("probe")), "power": power,
                "native": bool(getattr(args, "native", False)),
                "repo_map": bool(getattr(args, "repo_map", False)),
                "stack": bool(getattr(args, "stack", False)),
                "exec_trace": bool(getattr(args, "exec_trace", False)),
                "read_gate": bool(getattr(args, "read_gate", True)),
                "offpath": bool(getattr(args, "offpath", True)),
                "exec_first": bool(getattr(args, "exec_first", False)),
                "noop_gate": bool(getattr(args, "noop_gate", True)),
                "anchor": bool(getattr(args, "anchor", True)),
                "single_judge": bool(getattr(args, "single_judge", False)),
                "aware": bool(getattr(args, "aware", False)),
                "path_gate": bool(getattr(args, "path_gate", False)),
                "path_block": getattr(ag.tools, "path_block", 0),
                "code": FP,
                "num_ctx": num_ctx,
                "compact": sum(1 for t in ag.trace if t.get("type") == "compact"),
                # 裁判唯一化拒绝了几次。跑错的调用被拒之后不该再算"跑错"，
                # 所以这两个数要分开看：一个是"它想去哪"，一个是"它被拦住几次"。
                "judge_refused": getattr(ag.tools, "judge_refused", 0),
                "aware_reports": getattr(ag.tools, "aware_reports", 0),
                "arm": getattr(args, "arm", ""),
                "fail_to_pass": ok_fail, "pass_to_pass": ok_reg,
                "turns": res["turns"], "agent_final": res["final"],
                "secs": round(time.time() - t0, 1),
                "turn_secs": dts,
                "secs_per_turn": round(sum(dts) / len(dts), 1) if dts else None,
                # 单轮中位 >60 秒基本只有一个解释：机器在限速或睡过去了。
                # 这不是"模型变慢"，是"这一行的时间数字不能用"——标出来，别默默用。
                "suspect": bool(dts and (sum(dts) / len(dts)) > 60),
                "detail": "" if passed else detail,
            }
            (work / "trace.json").write_text(
                json.dumps(ag.trace, ensure_ascii=False, indent=1))
            st = _trace_stats(ag.trace, task.get("test") or "")
            row.update(st)
            ARCHIVE.mkdir(parents=True, exist_ok=True)
            arm = getattr(args, "arm", "") or "default"
            (ARCHIVE / f"{task['id']}__{arm}__r{i}.json").write_text(
                json.dumps(ag.trace, ensure_ascii=False, indent=1))
            RESULTS.parent.mkdir(parents=True, exist_ok=True)
            with RESULTS.open("a") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
            rows.append(row)
            if str(row.get("agent_final", "")).startswith("EXCEPTION"):
                excep_streak += 1
                print(f"    ⚠ 模型调用异常（连续 {excep_streak} 次）："
                      f"{str(row['agent_final'])[:120]}")
                if excep_streak >= 2:
                    # 连续两次异常 = 端点/模型/网络的问题，不是任务的问题。
                    # 继续跑只会把剩下几个小时全部烧成同样的异常行。
                    print("\n!! 连续两次模型调用异常，判定为端点或模型不可用，"
                          "本批提前中止（已写下的行保留）。\n"
                          "   先查：ollama list / curl -s $LLM_BASE_URL/models\n"
                          "   再跑：python lab/check_llm.py")
                    flag = ""
                    break
            else:
                excep_streak = 0
            flag = "PASS" if passed else "FAIL"
            sp = f"{row['secs_per_turn']}s/轮" if row["secs_per_turn"] else ""
            tag = "PROBE" if row["probe"] else flag
            if flag:
                print(f"[{tag}] {task['id']}#{i}  turns={row['turns']}  {row['secs']}s  "
                      f"{sp}  f2p={ok_fail} p2p={ok_reg}")
        if excep_streak >= 2:
            break

    if not rows:
        return
    print("\n" + "=" * 56)
    for r in rows:
        print(f"{r['task']:<16} {'PASS' if r['passed'] else 'FAIL':<5} "
              f"turns={r['turns']:<3} {r['secs']}s")

    # 工程基准和能力探针分开算。
    # 混在一起算总分，会让「7B 缺某条领域直觉」看起来像「harness 有 bug」，
    # 后面做消融时这个噪声会盖住真实信号。
    eng = [r for r in rows if not r["probe"]]
    prb = [r for r in rows if r["probe"]]
    if eng:
        ok = sum(r["passed"] for r in eng)
        print(f"\n工程基准：{ok}/{len(eng)} = {ok / len(eng):.0%}")
    else:
        print("\n工程基准：（本轮没有跑）")
    if prb:
        by: dict[str, list[bool]] = {}
        for r in prb:
            by.setdefault(r["task"], []).append(r["passed"])
        print("能力探针（不计入基准分，0 分是读数不是缺陷）：")
        for tid, res in by.items():
            print(f"  {tid:<16} {sum(res)}/{len(res)}")
    print(f"\n明细已追加到 {RESULTS}")


if __name__ == "__main__":
    main()
