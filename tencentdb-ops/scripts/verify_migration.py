#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DTS 迁移后的一致性校验：三层比对 + 出报告

三层比对的道理：只看行数会漏掉「行数对、内容错」；只看校验和又定位不到是哪几行错。
所以按 行数 → 汇总指纹 → 抽样逐字段 三层往下钻。

源端两种接法（任选其一）：

  # A. 源端是本机 MySQL（DTS 的老家）
  pip install pymysql
  python3 scripts/verify_migration.py --src-host 127.0.0.1 --src-user root --src-password '***' \
      --dst-host 10.x.x.x --dst-user dbadmin --dst-password '***'

  # B. 源端只有 gen_data.py 造出来的 CSV（没装本地 MySQL 时用这个）
  python3 scripts/verify_migration.py --src-csv /tmp/gd \
      --dst-host 10.x.x.x --dst-user dbadmin --dst-password '***'

报告写到 assets/08-迁移一致性校验.md。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import os
import sys

# 每张表：主键（单列写字符串，复合主键写列表，与 DDL 保持一致）
TABLES = {
    "shops": {"pk": "shop_id", "cols": ["shop_id", "shop_name", "region", "category", "open_date"]},
    "skus": {"pk": "sku_id", "cols": ["sku_id", "shop_id", "category", "price_cents", "stock"]},
    "orders": {"pk": "order_id", "cols": ["order_id", "shop_id", "buyer_id", "status", "pay_amount_cents", "created_at"]},
    "order_items": {"pk": "item_id", "cols": ["item_id", "order_id", "sku_id", "qty", "unit_price_cents"]},
    "refunds": {"pk": "refund_id", "cols": ["refund_id", "order_id", "sku_id", "reason_code", "amount_cents", "created_at"]},
    # 流量日表是复合主键（日期×店铺×SKU）。写成 stat_date 单列会把不同店铺的行混成一行，
    # 抽样必然误报——这是本脚本自己踩过的坑，别再改回去。
    "traffic_daily": {"pk": ["stat_date", "shop_id", "sku_id"],
                      "cols": ["stat_date", "shop_id", "sku_id", "uv", "pv", "gmv_cents"]},
}


def pk_cols(spec):
    """主键列：单列写字符串，复合主键写列表，这里统一成列表。"""
    pk = spec["pk"]
    return list(pk) if isinstance(pk, (list, tuple)) else [pk]


def norm(v):
    if v is None:
        return ""
    s = str(v)
    return s[:-2] if s.endswith(".0") else s


def row_key(row, pkcols):
    """一行的主键值（规范化成字符串元组），复合主键也不会串行。"""
    return tuple(norm(row.get(c)) for c in pkcols)


def key_str(key):
    return "/".join(key)


def digest(rows, cols):
    """对若干行做顺序无关的指纹：每行算 md5 再排序拼接。"""
    h = hashlib.md5()
    per_row = sorted(hashlib.md5("|".join(norm(r[c]) for c in cols).encode()).hexdigest() for r in rows)
    for x in per_row:
        h.update(x.encode())
    return h.hexdigest()[:16]


def read_csv_table(path, table, limit=None):
    fp = os.path.join(path, f"{table}.csv")
    if not os.path.exists(fp):
        return []
    with open(fp, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    return rows[:limit] if limit else rows


def mysql_rows(conn, table, cols, pkcols, sample_rows=None):
    """读整表（按主键排序，保证每次顺序一致）或按主键抽样读。

    复合主键用行构造器 IN ((a,b,c),(d,e,f))，MySQL 8 支持且能走索引。
    """
    sel, order = ",".join(cols), ",".join(pkcols)
    cur = conn.cursor()
    if sample_rows:
        keys = [tuple(r[c] for c in pkcols) for r in sample_rows]
        params = tuple(v for k in keys for v in k)
        if len(pkcols) == 1:
            ph = ",".join(["%s"] * len(keys))
            cur.execute(f"SELECT {sel} FROM {table} WHERE {order} IN ({ph}) ORDER BY {order}", params)
        else:
            rowph = "(" + ",".join(["%s"] * len(pkcols)) + ")"
            ph = ",".join([rowph] * len(keys))
            cur.execute(f"SELECT {sel} FROM {table} WHERE ({order}) IN ({ph}) ORDER BY {order}", params)
    else:
        cur.execute(f"SELECT {sel} FROM {table} ORDER BY {order}")
    names = [d[0] for d in cur.description]
    out = [dict(zip(names, r)) for r in cur.fetchall()]
    cur.close()
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src-csv")
    ap.add_argument("--src-host"); ap.add_argument("--src-user"); ap.add_argument("--src-password", default="")
    ap.add_argument("--src-db", default="merchant_ops"); ap.add_argument("--src-port", type=int, default=3306)
    ap.add_argument("--dst-host", required=True); ap.add_argument("--dst-user", required=True)
    ap.add_argument("--dst-password", default=""); ap.add_argument("--dst-db", default="merchant_ops")
    ap.add_argument("--dst-port", type=int, default=3306)
    ap.add_argument("--sample", type=int, default=20)
    ap.add_argument("--out", default="assets/08-迁移一致性校验.md")
    args = ap.parse_args()

    if not args.src_csv and not args.src_host:
        sys.exit("源端二选一：--src-csv <目录> 或 --src-host <地址>")

    try:
        import pymysql
    except ImportError:
        sys.exit("缺 pymysql：pip install pymysql")

    dst = pymysql.connect(host=args.dst_host, port=args.dst_port, user=args.dst_user,
                          password=args.dst_password, database=args.dst_db, charset="utf8mb4",
                          connect_timeout=10)
    src = None
    if args.src_host:
        src = pymysql.connect(host=args.src_host, port=args.src_port, user=args.src_user,
                              password=args.src_password, database=args.src_db, charset="utf8mb4",
                              connect_timeout=10)

    lines = ["# 迁移一致性校验报告", "",
             f"- 源端：{'CSV 目录 ' + str(args.src_csv) if args.src_csv else args.src_host + '/' + args.src_db}",
             f"- 目标端：{args.dst_host}/{args.dst_db}",
             f"- 抽样行数：每表 {args.sample} 行", "",
             "| 表 | 源行数 | 目标行数 | 行数一致 | 全量指纹 | 指纹一致 | 抽样是否全等 |",
             "| --- | ---: | ---: | :---: | --- | :---: | :---: |"]

    all_ok = True
    details = []
    for table, spec in TABLES.items():
        cols, pks = spec["cols"], pk_cols(spec)
        src_rows = read_csv_table(args.src_csv, table) if args.src_csv else mysql_rows(src, table, cols, pks)
        dst_rows = mysql_rows(dst, table, cols, pks)

        src_n, dst_n = len(src_rows), len(dst_rows)
        count_ok = src_n == dst_n
        fp_src = digest(src_rows, cols) if src_rows else "-"
        fp_dst = digest(dst_rows, cols) if dst_rows else "-"
        fp_ok = fp_src == fp_dst

        # 抽样：源端前 sample 行，按（可能是复合的）主键去目标端逐字段比
        sample_src = src_rows[: args.sample]
        dst_sample = {row_key(r, pks): r
                      for r in mysql_rows(dst, table, cols, pks, sample_src)} if sample_src else {}
        src_sample = {row_key(r, pks): r for r in sample_src}
        diffs = []
        for k, srow in src_sample.items():
            drow = dst_sample.get(k)
            if drow is None:
                diffs.append(f"{key_str(k)}: 目标端缺行")
                continue
            for c in cols:
                if norm(srow.get(c)) != norm(drow.get(c)):
                    diffs.append(f"{key_str(k)}.{c}: 源 {norm(srow.get(c))!r} ≠ 目标 {norm(drow.get(c))!r}")
        # 自检：抽 sample 行却凑不出 sample 个唯一主键，说明主键定义漏了列（复合主键被当成单列）
        if len(src_sample) < len(sample_src):
            diffs.append(f"源端抽样内主键重复：{len(sample_src)} 行只得到 {len(src_sample)} 个唯一主键，"
                         f"检查 TABLES 里的主键是否漏了复合列")
        sample_ok = not diffs
        ok = count_ok and fp_ok and sample_ok
        all_ok &= ok
        lines.append(f"| {table} | {src_n:,} | {dst_n:,} | {'✅' if count_ok else '❌'} | {fp_src} / {fp_dst} "
                     f"| {'✅' if fp_ok else '❌'} | {'✅' if sample_ok else '❌'} |")
        if diffs:
            details += [f"### {table}：{len(diffs)} 处不一致（只列前 20 条）", ""] + \
                       [f"- {d}" for d in diffs[:20]] + [""]
        print(f"  {table:<14} 源 {src_n:>8,} / 目标 {dst_n:>8,}  指纹{'一致' if fp_ok else '不一致'}  抽样{'通过' if sample_ok else '不通过'}")

    lines += ["", f"**结论：{'全部一致，可以割接' if all_ok else '存在不一致，先查原因再割接'}**", ""]
    lines += details
    lines += [
        "## 不一致时按这个顺序查",
        "",
        "1. **只见于行数**：增量同步窗口没停干净——DTS 停增量后源端还在写。停写再比一次。",
        "2. **行数对、指纹不对**：类型或字符集问题，常见是 `datetime` 时区、`varchar` 结尾空格、`decimal` 精度。",
        "3. **抽样个别行差**：源端在同步开始前有过 UPDATE，而 DTS 只同步了 INSERT（一致性快照点设置问题）。",
        "4. **某表整表缺失**：对象没选进迁移任务，或表名大小写敏感（Linux 下默认区分）。",
        "",
        "## 割接前的三件事",
        "",
        "1. 停业务写 → 等复制延迟归零 → 再跑一次本脚本。",
        "2. 记录最后一次校验的时间戳，写进割接单。",
        "3. 保留源库只读一周，别急着释放。",
        "",
    ]
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"报告已写：{args.out}  →  {'全部一致' if all_ok else '有不一致，看报告'}")
    if src:
        src.close()
    dst.close()


if __name__ == "__main__":
    main()