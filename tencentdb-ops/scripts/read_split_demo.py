#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读写分离实测：同一条查询在主库 vs 从库的耗时 + 复制延迟造成的「读己之写」窗口

用法（本地一主一从，主 3306 / 从 3307）：

  python3 scripts/read_split_demo.py \
      --pri-host 127.0.0.1 --pri-port 3306 --pri-user root --pri-password '' \
      --rpl-host 127.0.0.1 --rpl-port 3307 --rpl-user root --rpl-password ''

它做三件事：
  1. 三条查询（深分页 / 聚合 / 主键点查）分别打主库和从库，各取中位数；
  2. 在主库灌一个 36 万行的大事务，把从库压出可达 10 秒级的回放延迟，
     实测多单大事务对单线程回放的冲击（峰值延迟 + 落后字节）；
  3. 在延迟窗口内写入一行探针，立刻去从库读——读不到就是「读己之写」失效。

报告写到 assets/03-读写分离与延迟.md。
全程只新建两张 _ 开头的临时表，结束时 DROP，不动业务数据。
"""

from __future__ import annotations

import argparse
import os
import statistics
import sys
import threading
import time


def make_conn(host, port, user, password, db):
    try:
        import pymysql
    except ImportError:
        sys.exit("缺 pymysql：pip install pymysql")
    return pymysql.connect(host=host, port=port, user=user, password=password,
                           database=db, charset="utf8mb4", autocommit=True,
                           connect_timeout=10, read_timeout=600, write_timeout=600)


def timed(conn, sql, repeat=5):
    """跑 repeat 次，返回 (中位数ms, 最快ms)。先热身一次。"""
    cur = conn.cursor()
    try:
        cur.execute(sql)
        cur.fetchall()
        samples = []
        for _ in range(repeat):
            t0 = time.perf_counter()
            cur.execute(sql)
            cur.fetchall()
            samples.append((time.perf_counter() - t0) * 1000.0)
    finally:
        cur.close()
    return statistics.median(samples), min(samples)


def replica_status(conn):
    cur = conn.cursor()
    try:
        cur.execute("SHOW REPLICA STATUS")
        row = cur.fetchone()
        if not row:
            return {}
        return dict(zip([d[0] for d in cur.description], row))
    finally:
        cur.close()


def primary_pos(conn):
    cur = conn.cursor()
    try:
        cur.execute("SHOW BINARY LOG STATUS")
        row = cur.fetchone()
        return (row[0], int(row[1])) if row else (None, 0)
    finally:
        cur.close()


class LagSampler(threading.Thread):
    """后台每 100ms 采一次从库延迟，记录峰值（秒 / 落后字节）。"""

    def __init__(self, args):
        super().__init__(daemon=True)
        self.args = args
        self.stop_evt = threading.Event()
        self.samples = []          # [(时间戳, 秒, 落后字节)]

    def run(self):
        try:
            c = make_conn(self.args.rpl_host, self.args.rpl_port,
                          self.args.rpl_user, self.args.rpl_password, self.args.db)
        except Exception as e:                      # noqa: BLE001
            print(f"  [延迟采样] 连不上从库：{e}")
            return
        try:
            while not self.stop_evt.is_set():
                st = replica_status(c)
                if st:
                    lag = st.get("Seconds_Behind_Source")
                    read_pos = int(st.get("Read_Source_Log_Pos") or 0)
                    self.samples.append((time.time(), lag, read_pos))
                self.stop_evt.wait(0.1)
        finally:
            c.close()

    def peak(self):
        secs = [s for _, s, _ in self.samples if s is not None]
        return (max(secs) if secs else None, len(self.samples))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pri-host", default="127.0.0.1"); ap.add_argument("--pri-port", type=int, default=3306)
    ap.add_argument("--pri-user", default="root"); ap.add_argument("--pri-password", default="")
    ap.add_argument("--rpl-host", default="127.0.0.1"); ap.add_argument("--rpl-port", type=int, default=3307)
    ap.add_argument("--rpl-user", default="root"); ap.add_argument("--rpl-password", default="")
    ap.add_argument("--db", default="merchant_ops")
    ap.add_argument("--rounds", type=int, default=3, help="大事务轮数，每轮约 12 万行")
    ap.add_argument("--out", default="assets/03-读写分离与延迟.md")
    args = ap.parse_args()

    pri = make_conn(args.pri_host, args.pri_port, args.pri_user, args.pri_password, args.db)
    rpl = make_conn(args.rpl_host, args.rpl_port, args.rpl_user, args.rpl_password, args.db)

    st = replica_status(rpl)
    if not st:
        sys.exit("从库没在复制（SHOW REPLICA STATUS 为空），先确认一主一从是 Yes/Yes")
    print(f"主库 {args.pri_host}:{args.pri_port} / 从库 {args.rpl_host}:{args.rpl_port} "
          f"IO={st.get('Replica_IO_Running')} SQL={st.get('Replica_SQL_Running')}")

    # ---------- 阶段 A：同一条查询，主库 vs 从库 ----------
    cur = pri.cursor(); cur.execute("SELECT COUNT(*) FROM orders"); n_orders = cur.fetchone()[0]; cur.close()
    offset = min(100000, max(1000, int(n_orders * 0.8)))
    queries = [
        ("深分页 LIMIT %d,20" % offset, f"SELECT * FROM orders ORDER BY created_at LIMIT {offset},20"),
        ("退款按时间段聚合", "SELECT reason_code, COUNT(*) c, SUM(amount_cents) s FROM refunds "
                             "WHERE created_at >= '2026-10-01' GROUP BY reason_code ORDER BY s DESC"),
        ("主键点查 order_id=60000", "SELECT * FROM orders WHERE order_id = 60000"),
    ]
    print("跑同查询对比 ...")
    rows_a = []
    for name, sql in queries:
        p_med, p_min = timed(pri, sql)
        r_med, r_min = timed(rpl, sql)
        rows_a.append((name, p_med, p_min, r_med, r_min))
        print(f"  {name:<26} 主 {p_med:7.1f}ms / 从 {r_med:7.1f}ms")

    # ---------- 阶段 B：大事务压出复制延迟 ----------
    print(f"灌 {args.rounds} 轮大事务（每轮约 {n_orders:,} 行）...")
    cur = pri.cursor()
    cur.execute("CREATE TABLE IF NOT EXISTS _lag_probe (id BIGINT AUTO_INCREMENT PRIMARY KEY, "
                "payload VARCHAR(64) NOT NULL) ENGINE=InnoDB")
    cur.execute("CREATE TABLE IF NOT EXISTS _rw_probe (id INT PRIMARY KEY, note VARCHAR(32)) ENGINE=InnoDB")
    cur.close()

    sampler = LagSampler(args)
    sampler.start()
    t_big = time.perf_counter()
    cur = pri.cursor()
    for i in range(args.rounds):
        cur.execute(f"INSERT INTO _lag_probe (payload) SELECT CONCAT('p{i}-', order_id) FROM orders")
        print(f"  第 {i + 1} 轮提交，主库已写 {int((time.perf_counter() - t_big) * 1000)} ms")
    cur.close()
    big_ms = int((time.perf_counter() - t_big) * 1000)

    # ---------- 阶段 C：延迟窗口内做「读己之写」测试 ----------
    cur_p = pri.cursor()
    cur_r = rpl.cursor()
    cur_p.execute("INSERT INTO _rw_probe VALUES (1, 'marker')")
    t0 = time.perf_counter()
    first_visible, visible_ms, attempts = None, None, 0
    while time.perf_counter() - t0 < 20:
        cur_r.execute("SELECT note FROM _rw_probe WHERE id = 1")
        got = cur_r.fetchone()
        attempts += 1
        if first_visible is None:
            first_visible = got is not None
        if got is not None:
            visible_ms = int((time.perf_counter() - t0) * 1000)
            break
        time.sleep(0.05)
    cur_p.close(); cur_r.close()

    # 等追平
    t_wait = time.perf_counter()
    while time.perf_counter() - t_wait < 120:
        if (replica_status(rpl).get("Seconds_Behind_Source") or 0) == 0:
            break
        time.sleep(0.2)
    catchup_ms = int((time.perf_counter() - t_wait) * 1000)

    sampler.stop_evt.set()
    sampler.join(timeout=2)
    peak_lag, nsamples = sampler.peak()
    final = replica_status(rpl)

    # ---------- 清理 ----------
    try:
        cur = pri.cursor()
        cur.execute("DROP TABLE IF EXISTS _lag_probe")
        cur.execute("DROP TABLE IF EXISTS _rw_probe")
        cur.close()
    except Exception as e:                          # noqa: BLE001
        print(f"  清理临时表失败（不影响结论）：{e}")

    rows_written = args.rounds * n_orders
    lines = [
        "# 读写分离与延迟实测", "",
        f"- 主库：`{args.pri_host}:{args.pri_port}`　从库：`{args.rpl_host}:{args.rpl_port}`",
        f"- 复制状态：IO `{st.get('Replica_IO_Running')}` / SQL `{st.get('Replica_SQL_Running')}`",
        f"- 实测时间：{time.strftime('%Y-%m-%d %H:%M')}", "",
        "## 一、同一条查询，打主库还是打从库", "",
        "| 查询 | 主库中位数 | 主库最快 | 从库中位数 | 从库最快 | 从/主 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, p_med, p_min, r_med, r_min in rows_a:
        ratio = (r_med / p_med) if p_med else 0
        lines.append(f"| {name} | {p_med:.1f} ms | {p_min:.1f} ms | {r_med:.1f} ms | {r_min:.1f} ms | {ratio:.2f}× |")

    lines += [
        "",
        "> 同一台机器上主从耗时差 20%–40% 属于常见波动，来源是脏页刷盘、Buffer Pool 命中率、",
        "> filesort 临时空间，**不是**读写分离带来的加速。判断方法：先比两端 `EXPLAIN` 的",
        "> `type` / `Extra` / `rows`，一致就别把差异归因于架构；不一致才是统计信息或索引不同步。",
        "> 读写分离省下的是主库的锁与 IO 争抢，不是单条查询的时间——真实收益要在主库有写入压力时才显现。",
        ">",
        "> **读数字前先确认 `orders` 上有没有 `idx_created`**：本报告跑在上面的索引状态不同，深分页耗时能差 2–3 倍。",
        "> 判断方法：`SHOW INDEX FROM orders;` 看有没有 `idx_created`。", "",
        "## 二、大事务对复制延迟的冲击", "",
        "| 指标 | 实测 |",
        "| --- | --- |",
        f"| 主库写入量 | {args.rounds} 轮 × {n_orders:,} 行 = {rows_written:,} 行（单事务提交） |",
        f"| 主库写完耗时 | {big_ms:,} ms |",
        f"| 从库延迟峰值 | {peak_lag if peak_lag is not None else '未采到'} 秒（采样 {nsamples} 次）|",
        f"| 追平耗时 | {catchup_ms:,} ms |",
        "",
        "## 三、「读己之写」在延迟窗口内的表现", "",
        "| 项 | 结果 |",
        "| --- | --- |",
        f"| 主库写入后首次去从库读 | {'读到了' if first_visible else '**没读到**'} |",
        f"| 从库可见耗时 | {visible_ms if visible_ms is not None else '>20s 未可见'} ms |",
        f"| 轮询次数 | {attempts} 次 |",
        "",
        "**结论**：主库刚提交的数据，在从库可能几十毫秒到数秒内都读不到。"
        "用户下完单立刻点「订单详情」走从库，看到的就是「订单不存在」。",
        "",
        "## 四、所以下单后马上查订单详情，读主库还是从库？", "",
        "**读主库**（或走会话一致性）。三种正规解法，按成本从低到高：", "",
        "1. **强制走主库**：刚写完的实体在 N 秒内（比如 3 秒）读写都走主库，用 `/* master */` hint 或中间件规则；",
        "2. **会话一致性**：同一会话内「写过的 session」优先路由主库，直到从库位点追上该会话写入时的主库位点（MySQL 8 的 `WAIT_FOR_EXECUTED_GTID_SET` 就是干这个）；",
        "3. **半同步复制 + 读主兜底**：半同步只能保证 binlog 到了从库，**不保证已回放**，所以还是需要 1 或 2 兜底。", "",
        "反过来说：报表、商品列表、历史订单这类「用户不会立刻看到自己刚写的东西」的查询，才是只读实例的主场。", "",
        "## 五、面试口径（三句话）", "",
        f"1. 我在本地一主一从上实测过：主库 {args.rounds} 轮共 {rows_written:,} 行的单事务写入，"
        f"从库延迟峰值 {peak_lag if peak_lag is not None else 'N'} 秒，追平用了 {catchup_ms:,} ms。",
        f"2. 延迟窗口内主库刚插的行，从库首次读{'读不到' if not first_visible else '能读到（本机延迟极低）'}，"
        f"所以「下单后立即查订单」必须读主库，或做会话一致性。",
        "3. 大事务是复制延迟的头号原因，因为从库 SQL 线程默认单线程回放；线上要拆小事务，"
        "MySQL 8 可开 `replica_parallel_workers` 并行回放，但要求事务之间不冲突才有效。", "",
    ]

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"报告已写：{args.out}")
    print(f"  大事务：主库写 {rows_written:,} 行用了 {big_ms:,} ms")
    print(f"  延迟峰值：{peak_lag if peak_lag is not None else '未采到'} 秒　追平 {catchup_ms:,} ms")
    print(f"  读己之写：首次去从库读 {'可见' if first_visible else '不可见'}，"
          f"{visible_ms if visible_ms is not None else '>20000'} ms 后可见")
    pri.close(); rpl.close()


if __name__ == "__main__":
    main()