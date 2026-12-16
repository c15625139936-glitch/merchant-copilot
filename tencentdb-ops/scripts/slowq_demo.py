#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""慢查询实验：五条 SQL，改前改后各跑一次，自动出对比报告

用法（在能连到云数据库 MySQL 的机器上执行）：

  pip install pymysql

  # 只看现状（索引还没加）
  python3 scripts/slowq_demo.py --host 10.x.x.x --user dbadmin --password '***'

  # 一条命令跑完：测改前 → 自动加索引 → 测改后 → 写报告
  python3 scripts/slowq_demo.py --host 10.x.x.x --user dbadmin --password '***' --mode both

  # 想回到初始状态（删掉本脚本加的索引，方便重跑）
  python3 scripts/slowq_demo.py --host ... --mode drop

报告写到 assets/06-慢查询前后对比.md，可直接贴进交付文档。
"""

from __future__ import annotations

import argparse
import os
import statistics
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 本脚本会创建的索引：(表, 索引名, 定义)
FIXES = [
    ("orders", "idx_buyer_created", "ALTER TABLE orders ADD INDEX idx_buyer_created (buyer_id, created_at)"),
    ("orders", "idx_created", "ALTER TABLE orders ADD INDEX idx_created (created_at)"),
    ("refunds", "idx_refunds_created", "ALTER TABLE refunds ADD INDEX idx_refunds_created (created_at, sku_id)"),
]

DAY = "2026-12-01"


def cases(offset: int, buyer_id: int) -> list[dict]:
    """返回五组对照。每组：标题 / 病灶 / 改前 SQL / 改后 SQL / 改法说明"""
    d0 = datetime.strptime(DAY, "%Y-%m-%d")
    d1 = d0 + timedelta(days=1)
    return [
        {
            "no": 1,
            "title": "列上套函数，索引直接失效",
            "sql_before": "SELECT COUNT(*) AS c, SUM(pay_amount_cents)/100 AS gmv FROM orders WHERE DATE(created_at) = %s",
            "params_before": (DAY,),
            "sql_after": "SELECT COUNT(*) AS c, SUM(pay_amount_cents)/100 AS gmv FROM orders WHERE created_at >= %s AND created_at < %s",
            "params_after": (d0.strftime("%Y-%m-%d %H:%M:%S"), d1.strftime("%Y-%m-%d %H:%M:%S")),
            "fix": "不改表结构。把 `DATE(created_at) = '2026-12-01'` 改写成左闭右开区间，让 created_at 上的索引可用。**这是 DBbrain 提不出来的那类问题——它只会告诉你慢，不会替你改写法。**",
            "expect": "range",
        },
        {
            "no": 2,
            "title": "缺索引：按买家查历史订单",
            "sql_before": "SELECT order_id, created_at, pay_amount_cents FROM orders WHERE buyer_id = %s ORDER BY created_at DESC LIMIT 20",
            "params_before": (buyer_id,),
            "sql_after": "SELECT order_id, created_at, pay_amount_cents FROM orders WHERE buyer_id = %s ORDER BY created_at DESC LIMIT 20",
            "params_after": (buyer_id,),
            "fix": "加联合索引 `(buyer_id, created_at)`：等值列在前、排序列在后，过滤和排序一次走完，不再 Using filesort。",
            "expect": "ref",
        },
        {
            "no": 3,
            "title": "深分页 LIMIT offset 越翻越慢",
            "sql_before": f"SELECT * FROM orders ORDER BY created_at DESC LIMIT {offset}, 20",
            "params_before": None,
            "sql_after": (
                "SELECT o.* FROM orders o JOIN ("
                f"  SELECT order_id FROM orders ORDER BY created_at DESC LIMIT {offset}, 20"
                ") t ON o.order_id = t.order_id"
            ),
            "params_after": None,
            "fix": "延迟关联：先在覆盖索引上翻页拿到 20 个主键，再回表取整行。翻到第 10 万行时，改前要读 10 万行再丢掉，改后只读索引。",
            "expect": "index",
        },
        {
            "no": 4,
            "title": "隐式类型转换，字符串列传了数字",
            "sql_before": "SELECT COUNT(*) FROM order_items WHERE sku_id = %s",
            "params_before": (1001,),  # 故意传 int
            "sql_after": "SELECT COUNT(*) FROM order_items WHERE sku_id = %s",
            "params_after": ("SUP-0101",),  # 正确写法：字符串
            "fix": "同样不加任何索引。sku_id 是 varchar，传数字会触发逐行隐式转换，索引失效。**这条是排查顺序里的第一问：先看类型对不对，再看索引有没有。**注意本脚本的「改后」用的真实 SKU 编码 `SUP-0101`，与改前的 `1001` 不是同一个值，所以提速里混入了选择性差异；严格的 A/B 应固定同一个值（`sku_id = 1001` vs `sku_id = '1001'`）。",
            "expect": "ALL 或 range",
        },
        {
            "no": 5,
            "title": "范围过滤 + 分组，没有覆盖索引",
            "sql_before": "SELECT sku_id, COUNT(*) AS refund_cnt FROM refunds WHERE created_at >= %s GROUP BY sku_id HAVING COUNT(*) > 2 ORDER BY refund_cnt DESC LIMIT 20",
            "params_before": (d0.strftime("%Y-%m-%d %H:%M:%S"),),
            "sql_after": "SELECT sku_id, COUNT(*) AS refund_cnt FROM refunds WHERE created_at >= %s GROUP BY sku_id HAVING COUNT(*) > 2 ORDER BY refund_cnt DESC LIMIT 20",
            "params_after": (d0.strftime("%Y-%m-%d %H:%M:%S"),),
            "fix": "原索引是 `(sku_id, created_at)`，前导列是 sku_id，按时间过滤用不上。加 `(created_at, sku_id)` 后是覆盖索引，Extra 应出现 `Using index`，不回表。",
            "expect": "range",
        },
    ]


def connect(args):
    try:
        import pymysql
    except ImportError:
        sys.exit("缺 pymysql：pip install pymysql")
    return pymysql.connect(
        host=args.host, port=args.port, user=args.user, password=args.password,
        database=args.db, charset="utf8mb4", autocommit=True, connect_timeout=10,
    )


def timeit(cur, sql, params, reps=3):
    times = []
    for _ in range(reps):
        t0 = datetime.now()
        cur.execute(sql, params)
        cur.fetchall()
        times.append((datetime.now() - t0).total_seconds() * 1000)
    return statistics.median(times), times


def explain(cur, sql, params):
    cur.execute("EXPLAIN " + sql, params)
    rows = cur.fetchall()
    if not rows:
        return "-", "-", "-"
    return rows[0][4], rows[0][9], (rows[0][11] or "")


def apply_fixes(conn):
    with conn.cursor() as cur:
        for table, name, ddl in FIXES:
            cur.execute(
                "SELECT COUNT(*) FROM information_schema.statistics "
                "WHERE table_schema = DATABASE() AND table_name = %s AND index_name = %s",
                (table, name),
            )
            if cur.fetchone()[0]:
                print(f"  已存在 {table}.{name}，跳过")
                continue
            print(f"  建索引 {table}.{name} ...", end="")
            cur.execute(ddl)
            print(" ok")


def drop_fixes(conn):
    with conn.cursor() as cur:
        for table, name, _ in FIXES:
            try:
                cur.execute(f"ALTER TABLE {table} DROP INDEX {name}")
                print(f"  已删除 {table}.{name}")
            except Exception as e:  # noqa: BLE001
                print(f"  跳过 {table}.{name}（{str(e)[:60]}）")


def measure(conn, cs, phase):
    out = []
    with conn.cursor() as cur:
        for c in cs:
            sql = c[f"sql_{phase}"]
            params = c[f"params_{phase}"]
            ms, raw = timeit(cur, sql, params)
            typ, rows, extra = explain(cur, sql, params)
            cur.execute(sql, params)
            got = cur.fetchall()
            out.append({"ms": ms, "raw": raw, "type": typ, "rows": rows,
                        "extra": extra, "result_rows": len(got)})
            print(f"  #{c['no']} {phase:<6} {ms:>8.1f} ms   type={typ:<8} rows={rows:<8} {extra}")
    return out


def to_md(cs, before, after, meta) -> str:
    lines = [
        "# 慢查询实验：改前 / 改后对比",
        "",
        f"- 实例：`{meta['host']}` / 库 `{meta['db']}`",
        f"- 时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 计时方式：同一 SQL 跑 3 次取中位数（首次含冷缓存，故意保留）",
        f"- 本次范围：{'只跑了改前（--mode before），「改后」列为空' if not after else '改前 + 改后'}",
        *([f"- ⚠️ **基线已被污染**：本次「改前」在 `{'、'.join(meta['dirty'])}` 已存在的库上测得，"
           f"不是真正的无索引状态。要干净对比先跑 `--mode drop` 再 `--mode both`。"]
          if meta.get("dirty") and before else []),
        "",
        "| # | 场景 | 改前(ms) | 改后(ms) | 提速 | 改前 type | 改后 type | 改后 Extra |",
        "| --- | --- | ---: | ---: | ---: | --- | --- | --- |",
    ]
    for i, c in enumerate(cs):
        b = before[i]
        if after:
            a = after[i]
            ms_after = f"{a['ms']:.1f}"
            speed = f"{b['ms'] / a['ms']:.1f}×" if a["ms"] > 0 else "-"
            type_after, extra_after = a["type"], (a["extra"] or "-")
        else:
            ms_after, speed, type_after, extra_after = "-", "-", "-", "-"
        lines.append(
            f"| {c['no']} | {c['title']} | {b['ms']:.1f} | {ms_after} | {speed} "
            f"| {b['type']} | {type_after} | {extra_after} |"
        )
    lines += ["", "## 逐条病灶与改法", ""]
    for i, c in enumerate(cs):
        lines += [
            f"### {c['no']}. {c['title']}",
            "",
            f"- 改前 type：`{before[i]['type']}`（期望修正后为 `{c['expect']}`）",
            f"- 改法：{c['fix']}",
            "",
            "```sql",
            "-- 改前",
            c["sql_before"].strip(),
            "",
            "-- 改后",
            c["sql_after"].strip(),
            "```",
            "",
        ]
    lines += [
        "## 写进交付文档的三句话",
        "",
        "1. 五条对应五种手段：**列上套函数 → 改写区间**（`DATE()` 改左闭右开）、"
        "**缺索引 → 联合索引**（等值列在前、排序列在后）、**深分页 → 延迟关联**、"
        "**隐式转换 → 类型对齐**、**聚合 → 覆盖索引**。只有一条半是「加索引」能解决的，"
        "其余都得改 SQL 或改传参——所以 DBbrain 的索引建议要逐条判断，不能一键全接受。",
        "2. 提速倍数不重要，**type 从 ALL 变 ref/range 才是硬结论**。耗时受脏页刷盘、"
        "Buffer Pool 命中、统计信息缓存影响，同一计划下 20%–40% 的波动是常态，"
        "单次数字别过度解读（本脚本刻意只跑 3 次取中位数，够看趋势，不够做基准）。",
        "3. 加索引有代价：写入变慢、占用空间、可能被优化器忽略。这里加的三个索引都是"
        "「高频只读查询」换来的，写多读少的表不要照抄；`rows` 估算不准时优化器宁可全表扫描，"
        "所以加完索引记得 `ANALYZE TABLE` 刷新统计信息。",
        "",
    ]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", required=True)
    ap.add_argument("--port", type=int, default=3306)
    ap.add_argument("--user", required=True)
    ap.add_argument("--password", default="")
    ap.add_argument("--db", default="merchant_ops")
    ap.add_argument("--mode", choices=["before", "after", "both", "drop"], default="both")
    ap.add_argument("--out", default="assets/06-慢查询前后对比.md")
    args = ap.parse_args()

    conn = connect(args)

    if args.mode == "drop":
        drop_fixes(conn)
        return

    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM orders")
        total = cur.fetchone()[0]
        cur.execute("SELECT buyer_id FROM orders LIMIT 1")
        buyer = cur.fetchone()[0]
    offset = min(100000, max(1000, int(total * 0.8)))
    print(f"orders {total:,} 行，深分页 offset={offset:,}，买家取样 buyer_id={buyer}")

    cs = cases(offset, buyer)

    # 「改前」基线是否干净：本脚本要加的索引如果已经在库里，before 就是被优化过的状态
    dirty = []
    with conn.cursor() as cur:
        for table, name, _ in FIXES:
            cur.execute("SELECT COUNT(*) FROM information_schema.statistics "
                        "WHERE table_schema = DATABASE() AND table_name = %s AND index_name = %s",
                        (table, name))
            if cur.fetchone()[0]:
                dirty.append(f"{table}.{name}")
    if dirty and args.mode in ("before", "both"):
        print(f"  ⚠️ 库里已有 {', '.join(dirty)}，本次「改前」不是干净基线"
              f"（想要干净对比先跑 --mode drop）")

    before = measure(conn, cs, "before")
    after = None
    if args.mode in ("both", "after"):
        if args.mode == "both":
            print("加索引：")
            apply_fixes(conn)
            print("等索引生效（innodb 统计信息刷新约 10s）...")
            import time
            time.sleep(10)
        after = measure(conn, cs, "after")

    md = to_md(cs, before, after, {"host": args.host, "db": args.db, "dirty": dirty})
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(md)
    print(f"报告已写：{args.out}")
    conn.close()


if __name__ == "__main__":
    main()