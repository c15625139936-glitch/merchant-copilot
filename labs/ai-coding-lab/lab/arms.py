"""一次跑完一组对照，出归因表。

为什么要有它
-----------
前面的节奏是「改一个变量 → 用户跑 10 次 20 分钟 → 贴输出 → 我分析 → 改下一个」。
一轮 20 分钟只回答一个问题，而且好几次答案是"测不出效果"。时间全花在
往返上，不在实验上。

但把五个改动一起塞进去又会让数字无法归因——那等于放弃测量。
折中是：**一次跑多条臂，每条臂仍然只差一个变量，但一批跑完**。
用户下一条命令就可以走开，回来拿到一张能逐行对比的表。

臂的定义放在 PRESETS 里，每条都写明"它比上一条多什么"。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent

# 每条臂 = 相对上一条只多一个变量。顺序有意义：相邻两行才能比。
PRESETS: dict[str, tuple[list[str], str]] = {
    "best": (
        [],
        "默认即最优组合：执行路径 + 放在断言之【前】（t6 到访 85%、轮数中位 8）",
    ),
    "judge": (
        ["--single-judge"],
        "比 best 多一个：非目标 run_tests 直接拒绝执行（裁判唯一化）",
    ),
    "pathgate": (
        ["--path-gate"],
        "比 best 多一个：只许改最近一次失败执行路径里的文件（不在路径上的改动不落地）",
    ),
    "judge_aware": (
        ["--single-judge", "--aware"],
        "比 judge 多一个：拒绝时附带「你改过的文件还有哪些测试在测它」（只报有没有弄坏）",
    ),
    "noanchor": (
        ["--no-anchor"],
        "−anchor（比 best 少：跑错测试文件时照样把别人的红灯算成你的失败）——上一批的行为",
    ),
    "nonoop": (
        ["--no-noop-gate"],
        "−noop（比 best 少：允许只改引号的编辑落地）——它等价于上一批的 first 臂",
    ),
    "nofirst": (
        ["--no-exec-first"],
        "−first（比 best 少：执行路径退回断言下面）——测「位置」值多少",
    ),
    "notrace": (
        ["--no-exec-trace", "--no-exec-first"],
        "−trace（比 nofirst 少：压根不给执行路径）",
    ),
    "gate": (
        ["--read-gate"],
        "+gate（比 best 多：读后改闸，已知无差别，留着备查）",
    ),
    "offpath": (
        ["--offpath"],
        "+offpath（比 best 多：负向提醒，已知无效，留着备查）",
    ),
}


def preflight(base_url: str, model: str) -> list[str]:
    """跑之前先把"整批会一秒不剩地死掉"的原因排掉。

    这一层不是洁癖。2026-12-16 那批 20 次运行，因为 help 里两个百分号在
    Python 3.15 上注册期就抛异常，整批一次模型都没调。之后又出现过
    "模型没起" / "磁盘满" / "电池供电慢 3 倍"。这些错误的共同点是：
    **它们与实验本身无关，但会吃掉用户一个晚上的时间。**
    """
    bad: list[str] = []

    r = subprocess.run([sys.executable, str(HERE / "selftest.py")],
                       capture_output=True, text=True)
    if r.returncode != 0:
        bad.append("自检未通过（零件坏了，先修再跑）：\n" + (r.stdout + r.stderr)[-1200:])

    url = base_url.rstrip("/") + "/models"
    try:
        with urllib.request.urlopen(url, timeout=8) as resp:
            body = json.loads(resp.read().decode())
        ids = [m.get("id") for m in (body.get("data") or [])]
        if ids and model not in ids:
            bad.append(f"端点可用，但里面没有 {model}；现有：{', '.join(ids[:6])}")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        bad.append(f"连不上模型端点 {url}：{e}\n"
                   "   → Ollama 没起？试 `ollama serve` 或 `ollama list`")
    except json.JSONDecodeError:
        bad.append(f"端点 {url} 返回的不是 JSON（可能是代理/网关页）")

    # 3G 不是拍脑袋：2026-12-16 那批在 best 臂第 2 局写盘时磁盘变成 0 字节，
    # 报错是"复制 test_textstat.cpython-315.pyc 失败"。1G 的阈值没拦住它，
    # 因为 20 局 × 每局几个 pyc + trace 归档，一路上都在吃空间。
    free_gb = shutil.disk_usage(Path.home()).free / 2**30
    if free_gb < 3.0:
        bad.append(f"磁盘只剩 {free_gb:.1f}G（阈值 3G）。先清：\n"
                   f"     du -sh sandbox traces 2>/dev/null\n"
                   f"     rm -rf sandbox/* && find . -name __pycache__ -prune -exec rm -rf {{}} +")

    pyc = list((HERE.parent / "fixtures").rglob("__pycache__"))
    if pyc:
        bad.append(f"靶场被污染：fixtures 下有 {len(pyc)} 个 __pycache__。"
                   "先清掉（复制时也会忽略，但它说明有人在靶场里直接跑过测试）")

    return bad


def power_state() -> str:
    try:
        r = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True)
        out = r.stdout
        if "AC Power" in out:
            return "AC"
        if "Battery Power" in out:
            return "BATTERY"
    except Exception:
        pass
    return "?"


def stale_runs(tasks, arm, runs, path=None, base=0):
    """这一臂历史上有 run >= runs 的行吗？

    归因表按（任务, 臂, 轮次）只留最后一条，所以本次跑 run 0..N-1 会把它们全部覆盖。
    但只要旧文件里有 run>=N 的行，那几行就永远覆盖不到——跑完归因表发现
    同一臂混了两个指纹，直接拒表，整批 35 分钟白跑。这种事必须在开跑前问出来。
    """
    path = path or (HERE.parent / "results.jsonl")
    if not path.exists():
        return []
    import json
    worst = {}
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if r.get("task") not in tasks or (r.get("arm") or "") != arm:
            continue
        idx = r.get("run")
        if isinstance(idx, int) and idx >= base + runs:
            worst[r.get("code") or "（无指纹）"] = max(worst.get(r.get("code") or "（无指纹）", -1), idx)
    return sorted(worst.items(), key=lambda kv: -kv[1])


def eval_cmd(task_list: list[str], runs: int, arm: str, flags: list[str],
             base: int) -> list[str]:
    """唯一一处拼 evalrun 命令的地方。

    原来 dry 和执行各写一遍，于是 --run-base 只加进了"打印的那条"：
    表上写着 r10–r14，实际跑的是 r0–r4，覆盖了 5 个轨迹文件。
    同一件事写两遍就一定会分叉 —— 这类 bug 只有"两边必须逐字相等"的自检能拦住。
    """
    cmd = [sys.executable, str(HERE / "evalrun.py")]
    for t in task_list:
        cmd += ["--task", t]
    return cmd + ["--runs", str(runs), "--arm", arm,
                  "--run-base", str(base)] + flags


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", action="append", required=True)
    ap.add_argument("--runs", type=int, default=10)
    ap.add_argument("--run-base", type=int, default=0,
                    help="轮次编号从几开始（新一批避开旧归档用）。"
                         "traces/<task>__<arm>__r<n>.json 同名会被覆盖，这是唯一防它的东西。")
    ap.add_argument("--dry", action="store_true", help="只打印每臂的命令，不执行")
    ap.add_argument("--force-battery", action="store_true",
                    help="电池下也跑（默认拒绝：限速 + 睡眠会把耗时伪造成几小时）")
    ap.add_argument("--arms", default="best",
                    help=f"逗号分隔，可选：{', '.join(PRESETS)}")
    args = ap.parse_args()

    names = [a.strip() for a in args.arms.split(",") if a.strip()]
    unknown = [n for n in names if n not in PRESETS]
    if unknown:
        ap.error(f"未知臂：{unknown}；可选：{list(PRESETS)}")

    est = len(names) * len(args.task) * args.runs * 105 / 60
    est = est * (3.0 if power_state() == "BATTERY" else 1.0)
    print("=" * 60)
    for n in names:
        print(f"  {n:<8} {' '.join(PRESETS[n][0])}")
        print(f"           {PRESETS[n][1]}")
    print(f"  共 {len(names) * len(args.task) * args.runs} 次运行，"
          f"粗估 {est:.0f} 分钟（按 105 秒/次，电池下 ×3）")
    print("=" * 60 + "\n")

    battery = (not getattr(args, "force_battery", False)
               and power_state() == "BATTERY")
    if battery:
        print("✗ 电池供电，整批不跑（0 秒损失，一次模型都没调）。\n"
              "  第四十五轮的教训：电池 + 合盖睡眠，best 有一局 26983 秒（7.5 小时），\n"
              "  单轮 1124 秒 —— 耗时列全废，而这一批 20 局估时 105 分钟。\n"
              "  办法：插电；或用 `caffeinate -dimsu` 包住本命令防睡眠；\n"
              "  确认只要通过率、不要耗时，再加 --force-battery。")
        return 2

    if args.dry:
        print("--dry：只打印命令，不跑。")
        for n in names:
            flags, _ = PRESETS[n]
            cmd = eval_cmd(args.task, args.runs, n, flags,
                           getattr(args, "run_base", 0))
            print("  " + " ".join(cmd))
        return 0

    pw = power_state()
    if pw == "BATTERY":
        print("⚠ 电池供电：GPU 被限速，实际耗时约为标注的 3 倍。做对比实验请插电。\n")
    elif pw == "?":
        print("（电源状态未知，不影响轮数，只影响耗时读数）\n")

    base_url = os.getenv("LLM_BASE_URL", "http://127.0.0.1:11434/v1")
    model = os.getenv("LLM_MODEL", "qwen2.5-coder:7b-instruct")
    print(f"预检：端点 {base_url} / 模型 {model}")
    bad = preflight(base_url, model)
    if bad:
        for b in bad:
            print(f"  ✗ {b}")
        print("\n预检没过，什么都没跑。整批 0 秒损失。")
        return 2
    print("  ✓ 自检通过 / 端点与模型可用 / 磁盘够\n")

    # 开跑前查"跑完也读不出来的行"：老指纹的 run>=runs 永远不会被覆盖
    stale = []
    for n in names:
        for code, mx in stale_runs(args.task, n, args.runs,
                                   base=getattr(args, "run_base", 0)):
            stale.append((n, code, mx))
    if stale:
        print("✗ 这几臂的 results.jsonl 里有超出本次轮次范围的旧行，跑完归因表会拒表：")
        for n, code, mx in stale:
            b = getattr(args, "run_base", 0)
            print(f"    臂 {n}：{code} 到 run={mx}，本次只有 {b}..{b + args.runs - 1}")
        print(f"  办法一：把轮数抬到 {max(m for _, _, m in stale) - getattr(args, 'run_base', 0) + 1}"
              f"（--runs N）；或换一个 --run-base 开新一批。")
        print("  办法二：把 results.jsonl 里这些行挪走备份（别直接删，那是历史读数）。")
        print("  整批 0 秒损失，什么都没跑。")
        return 2

    extra = ["--force-battery"] if getattr(args, "force_battery", False) else []
    for i, n in enumerate(names, 1):
        flags, _ = PRESETS[n]
        cmd = eval_cmd(args.task, args.runs, n, flags,
                       getattr(args, "run_base", 0)) + extra
        print(f"\n>>> [{i}/{len(names)}] 臂 {n}")
        r = subprocess.run(cmd, cwd=HERE.parent)
        if r.returncode == 3:
            # 磁盘满 / 写盘失败：这不是"这一臂坏了"，是整台机器现在不能跑。
            # 继续跑下一臂只会把更多半截数据混进来。
            print(f"!!! 臂 {n} 因写盘失败中止（退出码 3）。整批停在这里，先清磁盘。")
            print("    已跑出的行会带上同一个指纹；清完重跑这一批，别拿去比较。")
            return 3
        if r.returncode == 4:
            # evalrun 的覆盖闸：这批会踩掉已存在的轨迹。这不是"这一臂坏了"，
            # 是编号算错了，继续跑只会把剩下的旧轨迹也覆盖掉。
            print(f"!!! 臂 {n} 会覆盖旧轨迹（退出码 4）。整批停在这里。")
            print("    换 --run-base 开新一批，或确认后加 --force-overwrite。")
            return 4
        if r.returncode != 0:
            print(f"!!! 臂 {n} 退出码 {r.returncode}，后面的臂继续跑（别让一条坏臂毁掉整批）")

    print("\n\n" + "#" * 60)
    print("归因表（相邻两行只差一个变量）")
    print("#" * 60)
    # 本批指纹：results.jsonl 里最后一行就是刚写下的那行
    try:
        import json as _json
        last = [x for x in (HERE.parent / "results.jsonl").read_text().splitlines() if x.strip()][-1]
        fp_now = _json.loads(last).get("code") or ""
    except (OSError, IndexError, ValueError):
        fp_now = ""
    cmd_fp = ["--code", fp_now] if fp_now else []
    cmp_cmd = ([sys.executable, str(HERE / "compare_arms.py")] + list(args.task)
               + ["--arms", ",".join(names)] + cmd_fp)
    subprocess.run(cmp_cmd, cwd=HERE.parent)
    return 0


if __name__ == "__main__":
    sys.exit(main())
