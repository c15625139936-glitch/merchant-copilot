#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cloudmall-pm / scripts/ci_assert.py
把 03-checks.sql 从「打印给人看」变成「能被 CI 判定的断言」。

规则只有一条：
    以 `=== R` 开头的段落是**断言**，结果必须 0 行；有行 = 违规 = 退出码 1。
    以 `=== B` 开头的段落是**看板**，只打印行数，不判定。

为什么不用 grep：grep 只能看"输出里有没有 ERROR"，
而红线的失败形态恰恰是"没有 ERROR，但结果里有行"。
"""
import io
import os
import re
import sys

import pymysql
import sqlglot
import sqlglot.expressions as exp

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CHECKS = os.path.join(ROOT, "sql", "03-checks.sql")

DB = dict(
    host=os.getenv("CM_HOST", "127.0.0.1"),
    port=int(os.getenv("CM_PORT", "3306")),
    user=os.getenv("CM_USER", "root"),
    password=os.getenv("CM_PASS", ""),
    database=os.getenv("CM_DB", "cloudmall"),
    charset="utf8mb4",
    autocommit=True,
)


def header_text(node):
    """识别 `SELECT '=== R1 ...' AS red_line` 这种段落标题。"""
    if not isinstance(node, exp.Select) or len(node.expressions) != 1:
        return None
    e = node.expressions[0]
    if not isinstance(e, exp.Alias):
        return None
    if e.alias.lower() not in ("red_line", "dashboard"):
        return None
    lit = e.this
    if isinstance(lit, exp.Literal) and lit.is_string:
        return lit.this
    return None


def main():
    raw = io.open(CHECKS, encoding="utf-8").read()
    nodes = [n for n in sqlglot.parse(raw, read="mysql") if n is not None]

    c = pymysql.connect(**DB)
    cur = c.cursor()

    header, fails, judged = None, [], 0
    for n in nodes:
        h = header_text(n)
        if h:
            header = h
            continue
        sql_render = n.sql(dialect="mysql")
        cur.execute(sql_render)
        rows = cur.fetchall()
        if header and header.startswith("=== R"):
            judged += 1
            if rows:
                fails.append((header, len(rows), rows[:3]))
        elif header:
            print(f"[看板] {header[4:40]:38s} → {len(rows)} 行")
    c.close()

    print("-" * 72)
    print(f"断言 {judged} 条，违规 {len(fails)} 条")
    if fails:
        for h, n, sample in fails:
            print(f"\n✗ {h}\n  命中 {n} 行，样例：{sample}")
        sys.exit(1)
    print("✓ 全部断言为空（R 段无违规行）")


if __name__ == "__main__":
    main()