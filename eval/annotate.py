#!/usr/bin/env python3
"""交互式人工标注：逐条显示问题 / 参考答案 / 应用回复，输入 1 / 0.5 / 0。

用法：
  python3 eval/annotate.py                 # 正常模式（会显示裁判分与理由）
  python3 eval/annotate.py --blind         # 盲标模式（不显示裁判结果，避免被带跑）
  python3 eval/annotate.py --blind --reset # 先清空已填分数，再做盲标

随时 Ctrl+C 退出，已填内容自动保存。
"""
import csv, sys, textwrap
from pathlib import Path

CSV = Path("eval/annotation.csv")
VALID = {"1": "1", "0.5": "0.5", "0": "0", ".5": "0.5", "05": "0.5"}
BLIND = "--blind" in sys.argv
RESET = "--reset" in sys.argv
SET = next((a for a in sys.argv if a.startswith("--set=")), None)  # --set=E007=1


def load():
    rows = list(csv.DictReader(CSV.open(encoding="utf-8-sig")))
    return rows, list(rows[0].keys())


def save(rows, fields):
    with CSV.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def show(label, text, lines=24):
    print(label)
    for line in textwrap.wrap(text or "", 74)[:lines]:
        print("  " + line)


def main():
    rows, fields = load()
    if RESET:
        for r in rows:
            r["human_score"] = ""
            r["human_note"] = ""
        save(rows, fields)
        print("已清空人工分。\n")
    if SET:
        spec = SET.split("=", 1)[1]
        kw, val = spec.rsplit("=", 1)
        hit = [r for r in rows if r["id"] == kw.strip()]
        if not hit:
            sys.exit(f"没找到 {kw}")
        hit[0]["human_score"] = VALID.get(val.strip(), val.strip())
        save(rows, fields)
        print(f"已把 {kw} 的人工分改为 {hit[0]['human_score']}，跑 eval/agreement.py 看结果")
        return
    if BLIND:
        print("盲标模式：不显示裁判分数与理由，先自己判断。\n")

    todo = [r for r in rows if not r["human_score"].strip()]
    if not todo:
        print("全部填完，跑 python3 eval/agreement.py")
        return
    print(f"待标注 {len(todo)}/{len(rows)} 条。输入 1 / 0.5 / 0，s 跳过，q 退出。\n")

    for idx, r in enumerate(todo, 1):
        print("=" * 72)
        head = f"[{idx}/{len(todo)}] {r['id']}"
        print(head if BLIND else f"{head}  裁判分 {r['judge_score']}")
        print(f"问题：{r['query']}")
        if r.get("reference"):
            print("-" * 72)
            show("参考答案（评分依据）：", r["reference"], lines=6)
        if not BLIND:
            print("-" * 72)
            show("裁判理由：", r["judge_reason"], lines=4)
        print("-" * 72)
        show("应用回复：", r["reply"], lines=22)
        print("-" * 72)

        while True:
            ans = input("打分 (1 / 0.5 / 0)：").strip()
            if ans in ("q", "quit"):
                save(rows, fields)
                print("已保存，退出。")
                return
            if ans in ("s", "skip"):
                break
            if ans in VALID:
                r["human_score"] = VALID[ans]
                note = input("备注（可空）：").strip()
                if note:
                    r["human_note"] = note
                save(rows, fields)
                break
            print("只接受 1、0.5、0，或 s / q")

    save(rows, fields)
    left = sum(1 for r in rows if not r["human_score"].strip())
    print(f"\n完成，剩余未填 {left} 条。填完跑 python3 eval/agreement.py")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print("\n已中断，已填内容已保存。")
