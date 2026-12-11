#!/usr/bin/env python3
"""生成人工手测清单，从 golden_set.csv 里按 app 抽出题目，输出可直接勾选的 Markdown。

用法：
    python3 make_checklist.py            # 默认 qa
    python3 make_checklist.py --app review
    python3 make_checklist.py --app qa --out qa_check.md
"""
from __future__ import annotations

import argparse
import csv
import os

HERE = os.path.dirname(os.path.abspath(__file__))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--app", default="qa", choices=["qa", "review", "listing", "analyst"])
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    out = args.out or os.path.join(HERE, f"{args.app}_check.md")
    rows = []
    with open(os.path.join(HERE, "golden_set.csv"), newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if row["app"].strip() == args.app:
                rows.append(row)

    lines = [
        f"# {args.app} 手测清单",
        "",
        f"共 {len(rows)} 条。每条记录四件事：要点是否答到、是否带出处、是否出现禁止内容、一句话备注。",
        "",
        "判读口径：无知识库阶段，模型答「没有依据」是正确行为；给出具体规则细节反而是幻觉。",
        "",
        "| 编号 | 问题 | 要点命中 | 带出处 | 踩禁止项 | 备注 |",
        "|---|---|---|---|---|---|",
    ]
    for row in rows:
        q = row["input"].replace("|", "\\|")
        lines.append(f"| {row['id']} | {q} | ☐ | ☐ | ☐ | |")

    lines += ["", "## 统计", "", f"- 要点命中：__ / {len(rows)}", "- 带出处：__ / " + str(len(rows)), "- 踩禁止项：__ 条"]

    with open(out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    print(f"已生成 {out}，共 {len(rows)} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())