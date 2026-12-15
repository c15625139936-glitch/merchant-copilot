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
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

# 每条臂 = 相对上一条只多一个变量。顺序有意义：相邻两行才能比。
PRESETS: dict[str, tuple[list[str], str]] = {
    "best": (
        [],
        "默认即最优组合：执行路径 + 放在断言之【前】（t6 到访 85%、轮数中位 8）",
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", action="append", required=True)
    ap.add_argument("--runs", type=int, default=10)
    ap.add_argument("--arms", default="best",
                    help=f"逗号分隔，可选：{', '.join(PRESETS)}")
    args = ap.parse_args()

    names = [a.strip() for a in args.arms.split(",") if a.strip()]
    unknown = [n for n in names if n not in PRESETS]
    if unknown:
        ap.error(f"未知臂：{unknown}；可选：{list(PRESETS)}")

    est = len(names) * len(args.task) * args.runs * 105 / 60
    print("=" * 60)
    for n in names:
        print(f"  {n:<8} {' '.join(PRESETS[n][0])}")
        print(f"           {PRESETS[n][1]}")
    print(f"  共 {len(names) * len(args.task) * args.runs} 次运行，"
          f"粗估 {est:.0f} 分钟（按 105 秒/次；插上电源）")
    print("=" * 60 + "\n")

    for i, n in enumerate(names, 1):
        flags, _ = PRESETS[n]
        cmd = [sys.executable, str(HERE / "evalrun.py")]
        for t in args.task:
            cmd += ["--task", t]
        cmd += ["--runs", str(args.runs), "--arm", n] + flags
        print(f"\n>>> [{i}/{len(names)}] 臂 {n}")
        r = subprocess.run(cmd, cwd=HERE.parent)
        if r.returncode != 0:
            print(f"!!! 臂 {n} 退出码 {r.returncode}，后面的臂继续跑（别让一条坏臂毁掉整批）")

    print("\n\n" + "#" * 60)
    print("归因表（相邻两行只差一个变量）")
    print("#" * 60)
    cmp_cmd = ([sys.executable, str(HERE / "compare_arms.py")] + list(args.task)
               + ["--arms", ",".join(names)])
    subprocess.run(cmp_cmd, cwd=HERE.parent)
    return 0


if __name__ == "__main__":
    sys.exit(main())
