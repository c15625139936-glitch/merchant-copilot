#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""库内最小权限实测：建四个分级账号，然后逐个尝试越权，看数据库怎么拒

用法：

  python3 scripts/rbac_demo.py --host 127.0.0.1 --user root --password ''

对应 docs/04-安全与合规.md 的「库内四个账号」：
  app_rw      应用账号：增删改查，不能改结构、不能授权
  bi_ro       只读账号：给报表和巡检
  ops_ddl     运维账号：能改结构，但只能在本库
  analyst_ro  分析账号：只有列级权限（traffic_daily 的五个列），看不到明细表

被测对象全是 `_` 开头的临时表，不会碰到业务数据（越权语句即使意外成功也只影响临时表）。

报告写到 assets/05-安全配置.md。
"""

from __future__ import annotations

import argparse
import os
import sys
import time

HOST = "127.0.0.1"
PWD = {
    "app_rw": "App_rw#2026",
    "bi_ro": "Bi_ro#2026",
    "ops_ddl": "Ops_ddl#2026",
    "analyst_ro": "Analyst#2026",
}

SETUP = [
    "DROP TABLE IF EXISTS _rbac_probe",
    "CREATE TABLE _rbac_probe (id INT AUTO_INCREMENT PRIMARY KEY, note VARCHAR(32)) ENGINE=InnoDB",
    "DROP TABLE IF EXISTS _rbac_should_fail",
    "DROP USER IF EXISTS 'app_rw'@'127.0.0.1'",
    "DROP USER IF EXISTS 'bi_ro'@'127.0.0.1'",
    "DROP USER IF EXISTS 'ops_ddl'@'127.0.0.1'",
    "DROP USER IF EXISTS 'analyst_ro'@'127.0.0.1'",
    "CREATE USER 'app_rw'@'127.0.0.1' IDENTIFIED BY 'App_rw#2026'",
    "CREATE USER 'bi_ro'@'127.0.0.1' IDENTIFIED BY 'Bi_ro#2026'",
    "CREATE USER 'ops_ddl'@'127.0.0.1' IDENTIFIED BY 'Ops_ddl#2026'",
    "CREATE USER 'analyst_ro'@'127.0.0.1' IDENTIFIED BY 'Analyst#2026'",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON merchant_ops.* TO 'app_rw'@'127.0.0.1'",
    "GRANT SELECT ON merchant_ops.* TO 'bi_ro'@'127.0.0.1'",
    "GRANT ALL PRIVILEGES ON merchant_ops.* TO 'ops_ddl'@'127.0.0.1'",
    "GRANT SELECT (shop_id, stat_date, uv, pv, gmv_cents) ON merchant_ops.traffic_daily "
    "TO 'analyst_ro'@'127.0.0.1'",
    "FLUSH PRIVILEGES",
]

# (账号, 说明, SQL, 期望：{"ok"} 或 允许的错误码集合, 这条证明了什么)
TESTS = [
    ("app_rw", "读业务表", "SELECT COUNT(*) FROM orders", {"ok"}, "应用要能读"),
    ("app_rw", "写业务表 INSERT", "INSERT INTO _rbac_probe(note) VALUES ('rw')", {"ok"}, "应用要能写"),
    ("app_rw", "删业务表 DELETE", "DELETE FROM _rbac_probe WHERE note='rw'", {"ok"}, "应用要能删"),
    ("app_rw", "建表 CREATE TABLE", "CREATE TABLE _rbac_should_fail(id INT)", {1142}, "应用不能造表"),
    ("app_rw", "改结构 DROP TABLE", "DROP TABLE _rbac_probe", {1142}, "应用不能删表"),
    ("app_rw", "授权 GRANT", "GRANT SELECT ON merchant_ops.* TO 'bi_ro'@'127.0.0.1'", {1044, 1142},
     "应用不能自己扩权"),
    ("bi_ro", "读业务表", "SELECT COUNT(*) FROM orders", {"ok"}, "报表要能读"),
    ("bi_ro", "写 INSERT", "INSERT INTO _rbac_probe(note) VALUES ('ro')", {1142}, "只读账号真的只读"),
    ("bi_ro", "改 UPDATE", "UPDATE _rbac_probe SET note='x' WHERE 1=1", {1142}, "只读账号不能改"),
    ("bi_ro", "删 DELETE", "DELETE FROM _rbac_probe WHERE 1=1", {1142}, "只读账号不能删"),
    ("ops_ddl", "加列 ALTER ADD", "ALTER TABLE _rbac_probe ADD COLUMN c2 INT NULL", {"ok"},
     "运维要能改结构"),
    ("ops_ddl", "删列 ALTER DROP", "ALTER TABLE _rbac_probe DROP COLUMN c2", {"ok"}, "运维要能改结构"),
    ("ops_ddl", "跨库读 mysql.user", "SELECT user FROM mysql.user", {1142, 1044},
     "运维账号也只在授权库内有效"),
    ("analyst_ro", "读白名单列", "SELECT shop_id, stat_date, uv FROM traffic_daily LIMIT 1", {"ok"},
     "列级权限放行的列可读"),
    ("analyst_ro", "读未授权表 orders", "SELECT buyer_id FROM orders LIMIT 1", {1142},
     "列级权限不给的表完全不可见"),
    ("analyst_ro", "SELECT * 扩大范围", "SELECT * FROM traffic_daily LIMIT 1", {1142},
     "列级权限下 SELECT * 会被拒（这正是脱敏的效果）"),
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=3306)
    ap.add_argument("--user", default="root")
    ap.add_argument("--password", default="")
    ap.add_argument("--db", default="merchant_ops")
    ap.add_argument("--out", default="assets/05-安全配置.md")
    args = ap.parse_args()

    try:
        import pymysql
    except ImportError:
        sys.exit("缺 pymysql：pip install pymysql")

    def conn(user, password):
        return pymysql.connect(host=args.host, port=args.port, user=user, password=password,
                               database=args.db, charset="utf8mb4", autocommit=True,
                               connect_timeout=10)

    root = conn(args.user, args.password)
    print("建账号 ...")
    with root.cursor() as cur:
        for sql in SETUP:
            cur.execute(sql)
    print(f"  {len(PWD)} 个账号就绪：{' / '.join(PWD)}")

    results = []
    print("逐个试越权 ...")
    for user, label, sql, expect, why in TESTS:
        try:
            c = conn(user, PWD[user])
        except pymysql.MySQLError as e:
            results.append((user, label, sql, expect, f"连不上({e.args[0]})", False, why))
            continue
        got_ok, got_code, got_msg = False, None, ""
        try:
            with c.cursor() as cur:
                cur.execute(sql)
                cur.fetchall()
            got_ok = True
        except pymysql.MySQLError as e:
            got_code = e.args[0]
            got_msg = str(e.args[1])[:60]
        finally:
            c.close()
        passed = (got_ok and "ok" in expect) or (got_code in expect)
        actual = "成功" if got_ok else f"拒绝 {got_code}"
        results.append((user, label, sql, expect, actual, passed, why))
        print(f"  {user:<10} {label:<22} {actual:<12} {'✓' if passed else '✗ 与预期不符'}")

    # 清理临时表（账号保留，它们本身就是产出）
    with root.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS _rbac_probe")
        cur.execute("DROP TABLE IF EXISTS _rbac_should_fail")
    root.close()

    n_pass = sum(1 for r in results if r[5])
    lines = [
        "# 安全配置 · 库内最小权限实测", "",
        f"- 实例：`{args.host}:{args.port}`　库：`{args.db}`",
        f"- 实测时间：{time.strftime('%Y-%m-%d %H:%M')}",
        f"- 结果：**{n_pass}/{len(results)} 条与预期一致**", "",
        "## 一、四个账号的权限设计", "",
        "| 账号 | 用途 | 授权 | 密码策略 |",
        "| --- | --- | --- | --- |",
        "| `app_rw` | 应用读写 | `SELECT, INSERT, UPDATE, DELETE ON merchant_ops.*` | 90 天轮转，用完即换 |",
        "| `bi_ro` | 报表、巡检 | `SELECT ON merchant_ops.*` | 90 天轮转 |",
        "| `ops_ddl` | 运维改结构 | `ALL ON merchant_ops.*`（**仅本库**） | 双人复核 + 跳板机 IP 限制 |",
        "| `analyst_ro` | 分析/脱敏 | `SELECT (shop_id, stat_date, uv, pv, gmv_cents) ON traffic_daily` 列级 | 按项目临时发放 |",
        "",
        "本机为了省事把 host 写成 `127.0.0.1`；生产上这是**比 `%` 更严的第一步**——`app_rw@'%'` 已经算宽容，"
        "`ops_ddl@'%'` 直接就是事故。", "",
        "## 二、越权测试结果", "",
        "| 账号 | 操作 | 期望 | 实际 | 结论 | 这条证明了什么 |",
        "| --- | --- | --- | --- | :---: | --- |",
    ]
    for user, label, sql, expect, actual, passed, why in results:
        exp = "成功" if "ok" in expect else "拒绝 " + "/".join(str(x) for x in sorted(expect))
        lines.append(f"| `{user}` | {label} | {exp} | {actual} | {'✅' if passed else '❌'} | {why} |")

    lines += [
        "",
        "## 三、从这几条里能讲出的四个要点", "",
        "1. **`1142` 和 `1044` 是两种拒绝**。`1142` 是「命令/表级权限不足」，`1044` 是「连这个库都不许访问」。"
        "排查报错时先分清楚，否则会往错的方向改 GRANT。",
        "2. **只读账号的价值在于兜住代码 bug**，不是防黑客。应用配置写错连了 `bi_ro`，写操作会直接报错而不是悄悄写脏数据。",
        "3. **`ops_ddl` 只能是 `ALL ON merchant_ops.*`，不能是 `ALL ON *.*`**。跨库读 `mysql.user` 被拒这条，"
        "就是「DBA 权限不能随手给」的实证：能读 `mysql.user` 就能撞库。",
        "4. **列级权限是库内脱敏的最轻手段**：`analyst_ro` 读得到五个列，读不到 `SELECT *`。"
        "真实场景里比这更常用的是视图（把手机号打码后再暴露），但原理相同——**让不该看的列根本不在授权范围里**。", "",
        "## 四、这一层之上还有两层（云上补做）", "",
        "| 层 | 控制什么 | 本地已做 | 云上待做 |",
        "| --- | --- | --- | --- |",
        "| CAM 子账号 | 谁能开/删实例、看慢日志、改参数 | ❌ 无对应物 | 建只读子账号 + 自定义 `cdb:Describe*` 策略 |",
        "| 库内账号 | 谁能读哪张表、哪一列 | ✅ 本文 | 同步建到云实例 |",
        "| 传输与存储加密 | 数据在路上/盘上是否明文 | ❌ | 开 SSL 下载证书；确认 TDE 状态 |",
        "| 审计 | 谁在什么时候动了什么 | 部分（`general_log` 默认关） | 云审计/数据库审计，留存 ≥ 6 个月（等保 2.0） |", "",
        "## 五、清理", "",
        "账号保留（它们就是这份记录的产出）。想撤掉：", "",
        "```sql",
        "\n".join(f"DROP USER '{u}'@'127.0.0.1';" for u in PWD),
        "```", "",
    ]

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"报告已写：{args.out}　（{n_pass}/{len(results)} 条符合预期）")
    if n_pass != len(results):
        sys.exit(1)


if __name__ == "__main__":
    main()