#!/usr/bin/env python3
"""交互式人工标注：逐条显示问题/裁判分/裁判理由/应用回复，输入 1 / 0.5 / 0。

用法：python3 eval/annotate.py
可随时 Ctrl+C 退出，已填的会保存，下次接着填。
"""
import csv, sys, textwrap
from pathlib import Path

BLIND = "--blind" in sys.argv      # 盲标模式：不显示裁判分与理由
RESET = "--reset" in sys.argv      # 清空已填的人工分

CSV = Path("eval/annotation.csv")
VALID = {"1": "1", "0.5": "0.5", "0": "0", ".5": "0.5", "05": "0.5"}


def load():
    rows = list(csv.DictReader(CSV.open(encoding="utf-8-sig")))
    return rows, list(rows[0].keys())


def save(rows, fields):
    with CSV.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def main():
    rows, fields = load()
    if RESET:
        for r in rows:
            r["human_score"] = ""
            r["human_note"] = ""
        save(rows, fields)
        print("已清空人工分，重新开始。\n")
    if BLIND:
        print("盲标模式：不显示裁判分数与理由，先自己判断，避免被带跑。\n")
    todo = [r for r in rows if not r["human_score"].strip()]
    if not todo:
        print("全部填完了，跑 python3 eval/agreement.py")
        return
    print(f"还有 {len(todo)}/{len(rows)} 条待标注。输入 1 / 0.5 / 0，回车跳到下一条；输入 s 跳过，q 退出。\n")

    for idx, r in enumerate(todo, 1):
        print("=" * 72)
        head = f"[{idx}/{len(todo)}] {r['id']}"
        print(head if BLIND else f"{head}  裁判分 {r['judge_score']}")
        print(f"问题：{r['query']}")
        print("-" * 72)
        if r.get("reference"):
            print("参考答案（评分依据）：")
            for line in textwrap.wrap(r["reference"], 74):
                print("  " + line)
            if not BLIND:
            print("-" * 72)
            print("裁判理由：" + textwrap.shorten(r["judge_reason"], 260))
        print("-" * 72)
        print("应用回复：")
        for line in textwrap.wrap(r["reply"], 74)[:26]:
            print("  " + line)
        print("-" * 72)

        while True:
            ans = input("你的打分 (1 / 0.5 / 0 / s / q): ").strip()
            if ans in ("q", "quit"):
                save(rows, fields)
                print("已保存，退出。")
                return
            if ans in ("s", "skip"):
                break
            if ans in VALID:
                r["human_score"] = VALID[ans]
                note = input("备注（可空，回车跳过）: ").strip()
                if note:
                    r["human_note"] = note
                save(rows, fields)
                break
            print("只接受 1、0.5、0，或 s / q")

    save(rows, fields)
    left = sum(1 for r in rows if not r["human_score"].strip())
    print(f"\n完成。剩余未填 {left} 条。填完跑 python3 eval/agreement.py")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\n已中断，已填内容已保存。")
