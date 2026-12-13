#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""查看应用 2 的 API 取数结果 eval/app2_api_raw.csv

用法（仓库根目录）：
    python3 eval/show_app2_result.py           # 摘要表
    python3 eval/show_app2_result.py 1         # 第 1 条全文
    python3 eval/show_app2_result.py --all     # 全部 10 条全文
"""

import csv
import io
import os
import sys

SECTIONS = ["一、", "二、", "三、", "四、", "五、"]


def load():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    path = os.path.join(root, "eval", "app2_api_raw.csv")
    if not os.path.exists(path):
        sys.exit("找不到 %s，先跑 python3 eval/run_app2_via_api.py" % path)
    return list(csv.DictReader(io.open(path, encoding="utf-8-sig")))


def strip_fence(t):
    """去掉模型自己加的 ``` 围栏，方便阅读与复制。"""
    lines = t.strip().split("\n")
    if lines and lines[0].strip().startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines).strip()


def main():
    rows = load()
    arg = sys.argv[1] if len(sys.argv) > 1 else ""

    if arg == "--all":
        for i, r in enumerate(rows, 1):
            print("=" * 60)
            print("A2%02d  %d 字" % (i, len(r["response"])))
            print("=" * 60)
            print(strip_fence(r["response"]))
            print()
        return

    if arg:
        i = int(arg) - 1
        r = rows[i]
        print("A2%02d  %d 字" % (i + 1, len(r["response"])))
        print("-" * 60)
        print(strip_fence(r["response"]))
        return

    print("%-5s %6s %8s" % ("用例", "字数", "五节"))
    for i, r in enumerate(rows, 1):
        rp = r["response"]
        hit = sum(1 for s in SECTIONS if s in rp)
        print("A2%02d %6d %8s" % (i, len(rp), "%d/5" % hit))


if __name__ == "__main__":
    main()