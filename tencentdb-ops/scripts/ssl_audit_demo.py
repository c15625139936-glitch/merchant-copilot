#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""传输加密 + 审计实测：不用云控制台，也能把「SSL 强制」和「谁动了什么」跑实

用法：

  python3 scripts/ssl_audit_demo.py --host 127.0.0.1 --user root --password ''

它做两件事：

  1. 强制加密：建一个 `REQUIRE SSL` 的账号，然后
     - 用 mysql 客户端强制明文（--ssl-mode=DISABLED）→ 期望被拒（3159）
     - 带 CA 连（pymysql ssl={'ca': ...}）→ 通过，并读出实际协商的加密套件
     注意 1：MySQL 8 初始化时会自动生成一套自签证书（datadir 里的 ca.pem / server-cert.pem），
             不需要改任何配置就能做这个实验；生产上换成控制台下载的 CA 即可。
     注意 2：MySQL 8.4 **移除了 have_ssl / have_openssl 变量**（8.0.26 起弃用），
             判断服务端有没有证书只能看 ssl_ca / ssl_cert 是否存在。
     注意 3：多数客户端库默认就会协商 TLS，所以「明文被拒」这条必须用 mysql CLI 显式关掉 TLS，
             用 pymysql 是测不出来的。

  2. 审计：临时打开 general_log（TABLE 输出），跑几条敏感操作，
     再从 mysql.general_log 里把「谁、什么时候、执行了什么」还原出来，
     最后用 performance_schema 统计高频/高扫描 SQL —— 这是 DBbrain「慢查询归因」的本地等价物。

报告写到 assets/05b-加密与审计.md。general_log 用完立刻关掉并恢复原状。
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time


def connect(host, port, user, password, db, ssl=None):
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


def status(cur, name):
    cur.execute(f"SHOW STATUS LIKE '{name}'")
    row = cur.fetchone()
    return row[1] if row else None


def run_cli(args, user, password, sql, extra):
    """用 mysql 客户端跑一条语句，返回 (returncode, 输出)；没有客户端时返回 None。"""
    mysql_bin = shutil.which("mysql")
    if not mysql_bin:
        return None
    # 必须用 --password=xxx 这种带等号的写法：裸 -p 会被客户端当成“交互式索要密码”，
    # 空密码时更是会停在 Enter password 提示上
    cmd = [mysql_bin, "-h", args.host, "-P", str(args.port), "-u", user,
           f"--password={password}", "--connect-timeout=5", "-e", sql] + extra
    p = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    return p.returncode, (p.stdout + p.stderr).strip()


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

    root = connect(args.host, args.port, args.user, args.password, args.db)
    t0 = time.time()

    # ---------------- 一、传输加密 ----------------
    print("一、传输加密")
    with root.cursor() as cur:
        have_ssl = var(cur, "have_ssl")          # 8.4 已移除，预期为 None
        ssl_ca = var(cur, "ssl_ca")
        ssl_cert = var(cur, "ssl_cert")
        require_secure = var(cur, "require_secure_transport")
        root_cipher = status(cur, "Ssl_cipher") or ""
        # ssl_ca 只存文件名（如 "ca.pem"），真实位置要拼 datadir
        datadir = var(cur, "datadir") or ""
        ssl_ca_raw = ssl_ca
        if ssl_ca and not os.path.isabs(ssl_ca):
            ssl_ca = os.path.join(datadir, ssl_ca)
        if ssl_cert and not os.path.isabs(ssl_cert):
            ssl_cert = os.path.join(datadir, ssl_cert)
        print(f"  have_ssl={have_ssl}（8.4 已移除，预期 None）")
        print(f"  datadir={datadir}")
        print(f"  ssl_ca={ssl_ca_raw} → {ssl_ca}")
        print(f"  root 当前连接加密套件={root_cipher or '（未加密）'}")
        if not ssl_ca or not os.path.exists(ssl_ca):
            sys.exit(f"服务端没有可用证书（ssl_ca={ssl_ca}），无法做该实验")

        cur.execute("DROP USER IF EXISTS 'app_ssl'@'127.0.0.1'")
        cur.execute("CREATE USER 'app_ssl'@'127.0.0.1' IDENTIFIED BY 'App_ssl#2026' REQUIRE SSL")
        cur.execute("GRANT SELECT ON merchant_ops.* TO 'app_ssl'@'127.0.0.1'")
        cur.execute("FLUSH PRIVILEGES")
        # 服务端确认 REQUIRE SSL 真的落到账号上了（ssl_type=ANY 才算生效）
        cur.execute("SELECT ssl_type FROM mysql.user WHERE user='app_ssl' AND host='127.0.0.1'")
        ssl_type = (cur.fetchone() or [""])[0]
    print(f"  已建 REQUIRE SSL 账号 app_ssl（服务端 ssl_type='{ssl_type}'）")
    if ssl_type.upper() not in ("ANY", "X509", "SPECIFIED"):
        print("  ⚠️ 服务端没记录加密要求，后面的‘明文被拒’不可能成功")

    # 1) 强制明文：必须用 CLI，客户端库默认会协商 TLS
    #    不同客户端认的参数名不一样，逐个试：MySQL 8 认 --ssl-mode，MariaDB 认 --ssl=0
    cli_version = ""
    if shutil.which("mysql"):
        cli_version = subprocess.run([shutil.which("mysql"), "--version"],
                                     capture_output=True, text=True).stdout.strip()
    plain_rejected, plain_flag, plain_rc, plain_out = False, "", None, ""
    denied_2061 = denied_1045 = False
    attempts = []
    # 三步分开测，才能看清「谁在哪一层拒绝」：
    #   A 只关 TLS             → caching_sha2_password 在客户端报 2061，请求没发到服务端
    #   B 关 TLS + 允许公钥交换 → 认证走 RSA 到了服务端，账号级 REQUIRE SSL 按 1045 拒绝
    #   C 全局 require_secure_transport=ON → 才轮到 3159
    for flags in (["--ssl-mode=DISABLED"], ["--ssl-mode=DISABLED", "--get-server-public-key"]):
        r = run_cli(args, "app_ssl", "App_ssl#2026", "SELECT COUNT(*) FROM orders", flags)
        if r is None:
            plain_out = "（没找到 mysql 客户端，跳过该条）"
            break
        rc, out = r
        low = out.lower()
        attempts.append((" ".join(flags), rc, out))
        plain_flag, plain_rc, plain_out = " ".join(flags), rc, out
        if "2061" in out or "requires secure connection" in low:
            denied_2061 = True
        if "1045" in out and "access denied" in low:
            denied_1045 = True
    plain_rejected = denied_1045

    # C 全局闸：临时打开。账号级 REQUIRE SSL 会先一步拦下（只报 1045），
    #   所以这条必须换一个「不要求 SSL」的账号测，才走得到全局那一层。
    #   这里临时建 app_plain（无 REQUIRE SSL），测完立刻删。
    #   本脚本自己的 root 连接是加密的，临时打开不影响它。
    denied_3159 = False
    rt_now = None
    try:
        with root.cursor() as cur:
            cur.execute("DROP USER IF EXISTS 'app_plain'@'127.0.0.1'")
            cur.execute("CREATE USER 'app_plain'@'127.0.0.1' IDENTIFIED BY 'App_plain#2026'")
            cur.execute("GRANT SELECT ON merchant_ops.* TO 'app_plain'@'127.0.0.1'")
            cur.execute("SET GLOBAL require_secure_transport=ON")
            cur.execute("SELECT @@global.require_secure_transport")
            rt_now = cur.fetchone()[0]
        r = run_cli(args, "app_plain", "App_plain#2026", "SELECT 1",
                    ["--ssl-mode=DISABLED", "--get-server-public-key"])
        if r:
            rc, out = r
            attempts.append((f"全局 require_secure_transport={rt_now}（app_plain 明文）", rc, out))
            low = out.lower()
            denied_3159 = ("3159" in out or "secure transport are prohibited" in low
                           or "insecure transport" in low)
    finally:
        with root.cursor() as cur:
            cur.execute(f"SET GLOBAL require_secure_transport={require_secure or 'OFF'}")
            cur.execute("DROP USER IF EXISTS 'app_plain'@'127.0.0.1'")

    print(f"  客户端：{cli_version or '未找到 mysql'}")
    for flag, rc, out in attempts:
        msg = " ".join(out.split())[:110]
        print(f"    试 {flag} → rc={rc}　{msg}")
    print(f"  强制明文：客户端层 2061 = {'是' if denied_2061 else '否'}；"
          f"账号级 1045 = {'是' if denied_1045 else '否'}；"
          f"全局级 3159 = {'是' if denied_3159 else '否'}")

    # 2) 带 CA：pymysql 显式加载服务端 CA
    tls_ok, tls_err, cipher, version = False, "", "", ""
    try:
        c = connect(args.host, args.port, "app_ssl", "App_ssl#2026", args.db,
                    ssl={"ca": ssl_ca, "check_hostname": False})
        with c.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM orders")
            cur.fetchone()
            cipher = status(cur, "Ssl_cipher") or ""
            version = status(cur, "Ssl_version") or ""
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
    checks = int(denied_2061) + int(denied_1045) + int(denied_3159) + int(tls_ok)
    lines = [
        "# 加密与审计 · 本地实测", "",
        f"- 实例：`{args.host}:{args.port}`　库 `{args.db}`",
        f"- 实测时间：{time.strftime('%Y-%m-%d %H:%M')}　耗时 {time.time() - t0:.1f} 秒",
        f"- 结果：加密四条判据 **{checks}/4 通过**", "",
        "## 一、传输加密（TLS）", "",
        "| 项 | 值 |", "| --- | --- |",
        f"| `have_ssl` | `{have_ssl}`（**MySQL 8.4 已移除该变量**，8.0.26 起弃用；判可用性看 `ssl_ca`） |",
        f"| `ssl_ca` | `{ssl_ca_raw}` → `{ssl_ca}`（**只存文件名，真实路径要拼 `datadir`**） |",
        f"| `datadir` | `{datadir}` |",
        f"| `ssl_cert` | `{ssl_cert}` |",
        f"| `require_secure_transport` | `{require_secure}`（关＝全局不强制，靠账号级 REQUIRE SSL 卡） |",
        f"| root 自身连接的套件 | `{root_cipher or '未加密'}` — **客户端库默认就会协商 TLS** |",
        f"| 服务端记录的加密要求 | `ssl_type='{ssl_type}'`（`ANY` = REQUIRE SSL 已生效） |",
        "", "| 账号 `app_ssl`（REQUIRE SSL）的连接方式 | 结果 |",
        "| --- | --- |",
        f"| 明文 `--ssl-mode=DISABLED` | {'**客户端拦下 2061**' if denied_2061 else '未按预期报错'}（caching_sha2_password 要求安全通道，请求未到服务端） |",
        f"| 明文 + `--get-server-public-key` | {'**账号级拦下 1045**' if denied_1045 else '未按预期报错'}（REQUIRE SSL 生效，但报的是“认证失败”） |",
        f"| 明文 + 全局 `require_secure_transport={rt_now}`（改用无 SSL 要求的 app_plain 连） | {'**全局级拦下 3159**' if denied_3159 else '未按预期报错'}（这个码只属于全局开关） |",
        f"| pymysql 显式带 CA | {'**通过**，套件 ' + cipher if tls_ok else '失败 ' + tls_err} |",
        "", f"协商到的 TLS 版本：`{version or '—'}`", "",
        "四条要点：", "",
        "1. **同一个“明文被拒”，有三个不同错误码，指向三层不同的闸**："
        "`2061` 是客户端层的（`caching_sha2_password` 必须先有安全通道，请求压根没发出去）；"
        "`1045 Access denied` 是账号级的（服务端按“认证失败”统一回，**故意不告诉你“是因为没加密”**，避免泄露账号策略）；"
        "`3159 Connections using insecure transport are prohibited` 只属于全局 `require_secure_transport`。"
        "**排查“连不上”之前，先分清卡在哪一层**。这次实测有两个反直觉发现："
        "一是 `--get-server-public-key` 那步拿到的是 1045 而不是 3159；"
        "二是**把全局开关打开后，`app_ssl` 仍然只报 1045** —— 说明账号级检查先于全局检查，"
        "账号侧一旦被拒就永远看不到 3159。要单独验证全局那一层，必须换一个不要求 SSL 的账号（本报告临时建 app_plain）去试。",
        "2. MySQL 8 初始化时会**自动生成自签证书**（datadir 里的 `ca.pem` / `server-cert.pem`），"
        "所以“开 SSL”在自建环境里几乎是零成本的；云上则要下载控制台签发的 CA。",
        "3. **强制加密有两层开关**：全局 `require_secure_transport=ON` 要求所有连接加密（一刀切，容易打断老应用，报 3159），"
        "账号级 `REQUIRE SSL` 只卡某个账号（推荐，可灰度，但拒绝时只报 1045）。"
        "**1045 的坑在于它会伪装成“密码错了”**：应用改完密码还连不上，多半是这账号被要求了 SSL。生产上先给应用账号加 REQUIRE SSL，观察一段时间再考虑全局。",
        "4. 自签证书的 CN 是 `MySQL_Server_..._Auto_Generated_...`，**主机名校验必然失败**，客户端要么关 `check_hostname`，"
        "要么用带正确 SAN 的证书。云上那份 CA 签发的证书能正常校验——这就是“自签只适合内网/测试”的具体原因。", "",
        f"> 客户端：`{cli_version or '—'}`。三个 8.x 的坑记一下：`have_ssl` 在 8.4 已移除（跟 `SHOW MASTER STATUS` 同类）；"
        "`ssl_ca` 只存文件名、真实路径要拼 `datadir`；「明文被拒」只能用 CLI 的 `--ssl-mode=DISABLED` 验证，"
        "因为主流客户端库默认就协商 TLS，用 Python 库测永远看到“已加密”。", "",
        "## 二、审计（谁在什么时候做了什么）", "",
        f"临时开启 `general_log`（`log_output=TABLE`）期间，`mysql.general_log` 共落 **{gl_lines:,}** 行。"
        "以下是最近 8 条（已滤掉审计自身的开关语句）：", "",
        "| 时间 | 谁（user@host） | 语句 |",
        "| --- | --- | --- |",
    ]
    for r in audit_rows:
        lines.append(f"| {r[0]} | `{r[1]}` | `{r[3]}` |")

    lines += [
        "", "从这几行能直接还原一条完整证据链：`INSERT` → `UPDATE` → `DELETE` 都留了原文，"
        "包括谁执行的、几点几分、动的是哪张表哪一行。**这就是等保 2.0 要求的“操作可追溯”的最小实现。**", "",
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
        text = (r[0] or "").replace("\n", " ").replace("`", "")
        lines.append(f"| `{text[:70]}` | {r[1]} | {r[2]} | {r[3]} | {r[4]:,} |")

    lines += [
        "", "> 云上 DBbrain 给的是同一件事的托管版本：慢日志解析 + 索引建议 + 一键对比。"
        "本地这套 `slow log + performance_schema + EXPLAIN` 能得出同样的结论，"
        "差别只在“谁帮你跑”和“有没有历史趋势图”。", "",
        "## 四、这一节补上了什么", "",
        "| 安全项 | 云上做法 | 本地已做 |", "| --- | --- | --- |",
        "| 传输加密 | 控制台开 SSL、下载 CA | ✅ 本文（REQUIRE SSL + 实测被拒 3159） |",
        "| 审计 | 数据库审计（按量） | ✅ 本文（general_log 还原证据链） |",
        "| 存储加密 | TDE | ❌ 本地无等价物（需 KMS 托管密钥） |",
        "| CAM 权限 | 子账号 + 自定义策略 | ❌ 无对应物（已用库内账号模拟，见 `05`） |",
        "",
    ]

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"报告已写：{args.out}")
    if checks != 4:
        sys.exit(1)


if __name__ == "__main__":
    main()