#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""传输加密 + 审计实测：不用云控制台，也能把「SSL 强制」和「谁动了什么」跑实

用法：

  python3 scripts/ssl_audit_demo.py --host 127.0.0.1 --user root --password ''

它做两件事：

  1. 强制加密：建一个 `REQUIRE SSL` 的账号，然后
     - 不用 TLS 连（模拟老代码 / 忘了配证书）→ 期望被拒（3159）
     - 带 CA 连 → 通过，并读出实际协商的加密套件
     注意：MySQL 8 初始化时会自动生成一套自签证书（datadir 里的 ca.pem / server-cert.pem），
     所以不需要改任何配置就能做这个实验；生产上换成控制台下载的 CA 即可。

  2. 审计：临时打开 general_log（TABLE 输出），跑几条敏感操作，
     再从 mysql.general_log 里把「谁、什么时候、执行了什么」还原出来，
     最后用它统计高频 SQL —— 这是 DBbrain「慢查询归因」的本地等价物。

报告写到 assets/05b-加密与审计.md。general_log 用完立刻关掉。
"""

from __future__ import annotations

import argparse
import os
import sys
import time


def conn_factory(host, port, user, password, db, ssl=None):
    import pymysql
    kw = dict(host=host, port=port, user=user, password=password, database=db,
              charset="utf8mb4", autocommit=True, connect_timeout=10)
    if ssl:
        kw["ssl"] = ssl
    return pymysql.connect(**kw)


def var(cur, name):
    cur.execute(f"SHOW VARIABLES LIKE '{name}'")
    row = cur.fetchone()
    return row[1] if row else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=3306)
    ap.add_argument("--user", default="root")
    ap.add_argument("--password", default="")
    ap.add_argument("--db", default="merchant_ops")
    ap.add_argument("--out", default="assets/05b-加密与审计.md")
    args = ap.parse_args()

    try:
        import pymysql
    except ImportError:
        sys.exit("缺 pymysql：pip install pymysql")

    root = conn_factory(args.host, args.port, args.user, args.password, args.db)
    t0 = time.time()

    # ---------------- 一、传输加密 ----------------
    print("一、传输加密")
    with root.cursor() as cur:
        have_ssl = var(cur, "have_ssl")
        ssl_ca = var(cur, "ssl_ca")
        require_secure = var(cur, "require_secure_transport")
        cur.execute("SHOW STATUS LIKE 'Ssl_cipher'")
        root_cipher = (cur.fetchone() or [None, ""])[1]
        print(f"  have_ssl={have_ssl}　root 当前连接加密套件={root_cipher or '（未加密）'}")
        if have_ssl != "YES" or not ssl_ca:
            sys.exit("服务端没有可用证书（have_ssl != YES），无法做该实验")

        cur.execute("DROP USER IF EXISTS 'app_ssl'@'127.0.0.1'")
        cur.execute("CREATE USER 'app_ssl'@'127.0.0.1' IDENTIFIED BY 'App_ssl#2026' REQUIRE SSL")
        cur.execute("GRANT SELECT ON merchant_ops.* TO 'app_ssl'@'127.0.0.1'")
        cur.execute("FLUSH PRIVILEGES")
    print("  已建 REQUIRE SSL 账号 app_ssl")

    # 1) 不带 TLS
    plain_ok, plain_err, plain_code = False, "", None
    try:
        c = conn_factory(args.host, args.port, "app_ssl", "App_ssl#2026", args.db)
        with c.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM orders")
            cur.fetchone()
        plain_ok = True
        c.close()
    except pymysql.MySQLError as e:
        plain_code, plain_err = e.args[0], str(e.args[1])[:90]
    print(f"  明文连接：{'通过（不符合预期）' if plain_ok else f'被拒 {plain_code}'}")

    # 2) 带 CA
    tls_ok, tls_err, cipher, version = False, "", "", ""
    try:
        c = conn_factory(args.host, args.port, "app_ssl", "App_ssl#2026", args.db,
                         ssl={"ca": ssl_ca, "check_hostname": False})
        with c.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM orders")
            cur.fetchone()
            cur.execute("SHOW STATUS LIKE 'Ssl_cipher'")
            cipher = (cur.fetchone() or [None, ""])[1]
            cur.execute("SHOW STATUS LIKE 'Ssl_version'")
            version = (cur.fetchone() or [None, ""])[1]
        tls_ok = True
        c.close()
    except pymysql.MySQLError as e:
        tls_err = f"{e.args[0]} {str(e.args[1])[:90]}"
    print(f"  带 CA 连接：{'通过，套件 ' + cipher if tls_ok else '失败 ' + tls_err}")

    # ---------------- 二、审计 ----------------
    print("二、审计（general_log 临时开启）")
    audit_rows, digest_rows, gl_lines = [], [], 0
    old_output = old_on = None
    try:
        with root.cursor() as cur:
            old_output = var(cur, "log_output")
            old_on = var(cur, "general_log")
            cur.execute("SET GLOBAL log_output='TABLE'")
            cur.execute("SET GLOBAL general_log=ON")
            cur.execute("DROP TABLE IF EXISTS _audit_probe")
            cur.execute("CREATE TABLE _audit_probe (id INT PRIMARY KEY, note VARCHAR(32)) ENGINE=InnoDB")
            cur.execute("INSERT INTO _audit_probe VALUES (1,'before')")
            cur.execute("UPDATE _audit_probe SET note='after' WHERE id=1")
            cur.execute("DELETE FROM _audit_probe WHERE id=1")
            cur.execute("SELECT COUNT(*) FROM orders WHERE buyer_id = 11772")
            cur.fetchall()
            cur.execute("SELECT shop_id, COUNT(*) FROM orders GROUP BY shop_id ORDER BY 2 DESC LIMIT 3")
            cur.fetchall()
            cur.execute("SET GLOBAL general_log=OFF")

            cur.execute("SELECT COUNT(*) FROM mysql.general_log")
            gl_lines = cur.fetchone()[0]
            cur.execute("SELECT event_time, user_host, command_type, "
                        "LEFT(CONVERT(argument USING utf8mb4), 110) FROM mysql.general_log "
                        "WHERE command_type='Query' AND argument NOT LIKE '%general_log%' "
                        "AND argument NOT LIKE '%performance_schema%' ORDER BY event_time DESC LIMIT 8")
            audit_rows = list(cur.fetchall())

            cur.execute("SELECT DIGEST_TEXT, COUNT_STAR, ROUND(SUM_TIMER_WAIT/1e9,1) AS ms_total, "
                        "ROUND(AVG_TIMER_WAIT/1e9,2) AS ms_avg, SUM_ROWS_EXAMINED "
                        "FROM performance_schema.events_statements_summary_by_digest "
                        "WHERE SCHEMA_NAME=%s ORDER BY SUM_ROWS_EXAMINED DESC LIMIT 5", (args.db,))
            digest_rows = list(cur.fetchall())
    finally:
        with root.cursor() as cur:
            try:
                cur.execute("SET GLOBAL general_log=OFF")
                if old_output:
                    cur.execute(f"SET GLOBAL log_output='{old_output}'")
                cur.execute("DROP TABLE IF EXISTS _audit_probe")
                cur.execute("DROP USER IF EXISTS 'app_ssl'@'127.0.0.1'")
            except pymysql.MySQLError as e:
                print(f"  清理时出错（不影响结论）：{e}")
    print(f"  审计表记录 {gl_lines} 行；已恢复 general_log={old_on} / log_output={old_output}")
    root.close()

    # ---------------- 报告 ----------------
    n_ok = (not plain_ok) + tls_ok
    lines = [
        "# 加密与审计 · 本地实测", "",
        f"- 实例：`{args.host}:{args.port}`　库 `{args.db}`",
        f"- 实测时间：{time.strftime('%Y-%m-%d %H:%M')}　耗时 {int(time.time() - t0)} 秒",
        f"- 结果：加密两条判据 **{n_ok}/2 通过**", "",
        "## 一、传输加密（TLS）", "",
        "| 项 | 值 |", "| --- | --- |",
        f"| `have_ssl` | `{have_ssl}` |",
        f"| 服务端 CA（自动生成） | `{ssl_ca}` |",
        f"| `require_secure_transport` | `{require_secure}`（关：全局不强制，靠账号级 REQUIRE SSL 卡） |",
        f"| root 自身连接的套件 | `{root_cipher or '未加密'}` |",
        "", "| 账号 `app_ssl`（REQUIRE SSL）的连接方式 | 结果 |",
        "| --- | --- |",
        f"| 不带 TLS（老代码/忘配证书） | {'通过（异常）' if plain_ok else f'**被拒 {plain_code}**'} |",
        f"| 带 CA（`ssl={{ca: ...}}`） | {'**通过**，套件 ' + cipher if tls_ok else '失败 ' + tls_err} |",
        "", f"协商到的 TLS 版本：`{version or '—'}`", "",
        "三条要点：", "",
        "1. MySQL 8 初始化时会**自动生成自签证书**（datadir 里的 `ca.pem` / `server-cert.pem`），"
        "所以“开 SSL”在自建环境里几乎是零成本的；云上则要下载控制台签发的 CA。",
        "2. **强制加密有两层开关**：全局 `require_secure_transport=ON` 要求所有连接加密（一刀切，容易打断老应用），"
        "账号级 `REQUIRE SSL` 只卡某个账号（推荐，可灰度）。生产上先给应用账号加 REQUIRE SSL，观察一段时间再考虑全局。",
        "3. 自签证书的 CN 是 `MySQL_Server_..._Auto_Generated_...`，**主机名校验必然失败**，客户端要么关 `check_hostname`，"
        "要么用带正确 SAN 的证书。云上那份 CA 签发的证书是可以正常校验的——这就是“自签只适合内网/测试”的具体原因。", "",
        "## 二、审计（谁在什么时候做了什么）", "",
        f"临时开启 `general_log`（`log_output=TABLE`）期间，`mysql.general_log` 共落 **{gl_lines:,}** 行。"
        "以下是最近 8 条（已滤掉审计自身的开关语句）：", "",
        "| 时间 | 谁（user@host） | 语句 |",
        "| --- | --- | --- |",
    ]
    for r in audit_rows:
        lines.append(f"| {r[0]} | `{r[1]}` | `{r[3]}` |")

    lines += [
        "", "从这几行能直接还原出一条完整证据链：`INSERT` → `UPDATE` → `DELETE` 都留了原文，"
        "包括谁执行的、几点几分、删的是哪张表的哪一行。**这就是等保 2.0 要求的“操作可追溯”的最小实现。**", "",
        "### 代价与生产做法", "",
        "| 方案 | 记录范围 | 开销 | 适合 |",
        "| --- | --- | --- | --- |",
        "| `general_log=ON` | 全部语句（含 SELECT） | 大，落盘或落表都显著拖慢 | 临时排障、演练 |",
        "| 慢查询日志 | 只记超阈值的语句 | 小 | 常态开启 |",
        "| `performance_schema` 聚合 | 按 digest 汇总，不存原文 | 中 | 找“最贵的 SQL 形态” |",
        "| 数据库审计（云产品/插件） | 可配策略，留存 6 个月+ | 按量计费 | 等保合规的正解 |",
        "",
        "## 三、DBbrain 的本地等价物：按扫描行数排序", "",
        "`performance_schema.events_statements_summary_by_digest` 把同形态 SQL 聚合，"
        "按 `SUM_ROWS_EXAMINED` 排序就是“最该优化的查询”。本次前五：", "",
        "| SQL 形态（截断） | 次数 | 总耗时 ms | 平均 ms | 扫描行数 |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for r in digest_rows:
        text = (r[0] or "").replace("\n", " ")
        lines.append(f"| `{text[:70]}` | {r[1]} | {r[2]} | {r[3]} | {r[4]:,} |")

    lines += [
        "", "> 云上 DBbrain 给的是同一件事的托管版本：慢日志解析 + 索引建议 + 一键对比。"
        "本地这套 `slow log + performance_schema + EXPLAIN` 的组合，能得出同样的结论，"
        "差别只在“谁帮你跑”和“有没有历史趋势图”。", "",
        "## 四、这一节补上了什么", "",
        "| 安全项 | 云上做法 | 本地已做 |", "| --- | --- | --- |",
        "| 传输加密 | 控制台开 SSL、下载 CA | ✅ 本文（REQUIRE SSL + 实测拒绝） |",
        "| 审计 | 数据库审计（按量） | ✅ 本文（general_log 还原证据链） |",
        "| 存储加密 | TDE | ❌ 无法本地等价（需要 KMS 托管的密钥） |",
        "| CAM 权限 | 子账号 + 自定义策略 | ❌ 无对应物（已用库内账号模拟最小权限，见 `05`） |",
        "",
    ]

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"报告已写：{args.out}")
    if not (not plain_ok and tls_ok):
        sys.exit(1)


if __name__ == "__main__":
    main()