#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Redis 三个经典问题的对照实验：穿透 / 击穿 / 雪崩

不需要 MySQL —— 后端用「模拟 150ms 查询」代替，实验要的是缓存层的行为差异，
不是数据库本身。想接真库，把 fake_db_query() 换成你的 SQL 即可。

用法（需要能连到云数据库 Redis 的机器）：
  pip install redis

  python3 scripts/cache_demo.py --host 10.x.x.x --password '***' --mode all

  # 单独跑某一项
  python3 scripts/cache_demo.py --host 10.x.x.x --password '***' --mode penetration
  python3 scripts/cache_demo.py --host 10.x.x.x --password '***' --mode breakdown
  python3 scripts/cache_demo.py --host 10.x.x.x --password '***' --mode avalanche

报告写到 assets/07-缓存三兄弟实验.md。
"""

from __future__ import annotations

import argparse
import os
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import redis  # pip install redis

DB_LATENCY_MS = 150
HOT_KEY = "sku:detail:SUP-0101"


class FakeDB:
    """模拟数据库：延时 + 调用计数。真库就把 query() 换成 SELECT。"""

    def __init__(self, latency_ms=DB_LATENCY_MS):
        self.latency = latency_ms / 1000
        self.calls = 0
        self.lock = threading.Lock()

    def query(self, sku_id):
        with self.lock:
            self.calls += 1
        time.sleep(self.latency)
        if sku_id.endswith("9999"):     # 不存在的商品
            return None
        return {"sku_id": sku_id, "title": f"{sku_id} 训练装备", "price": 1899}

    def reset(self):
        with self.lock:
            self.calls = 0


# ---------- 穿透：查一个根本不存在的东西 ----------

def penetration(r, db, n=300):
    db.reset()
    missing = "DIVE-999999"

    t0 = time.time()
    for _ in range(n):
        row = db.query(missing)          # 缓存没命中，每次都打到库
        if row is None:
            pass
    no_cache = time.time() - t0
    no_cache_calls = db.calls

    # 空值缓存：查不到也缓存一个短 TTL 的占位符
    r.delete(f"sku:{missing}")
    db.reset()
    t0 = time.time()
    for _ in range(n):
        v = r.get(f"sku:{missing}")
        if v is None:
            row = db.query(missing)
            if row is None:
                r.setex(f"sku:{missing}", 60, "__NULL__")   # 关键：60 秒的短 TTL
    with_cache = time.time() - t0
    with_cache_calls = db.calls

    return {
        "title": "缓存穿透：查不存在的 key",
        "n": n,
        "without": (no_cache, no_cache_calls),
        "with": (with_cache, with_cache_calls),
        "fix": "空值也缓存，TTL 给短（30–60 秒）。别用长 TTL —— 商品真上架了会被脏空值挡住。",
    }


# ---------- 击穿：热点 key 恰好过期 ----------

def breakdown(r, db, workers=50):
    r.set(HOT_KEY, "cached", ex=1)
    time.sleep(1.05)                     # 让它刚好过期
    db.reset()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        t0 = time.time()
        list(pool.map(lambda _: db.query("SUP-0101"), range(workers)))
        raw = time.time() - t0
    raw_calls = db.calls

    # 互斥锁重建：只让一个人回源，其他人等
    r.delete(HOT_KEY)
    r.delete("lock:" + HOT_KEY)
    db.reset()

    def guarded(_):
        v = r.get(HOT_KEY)
        if v is not None:
            return v
        if r.set("lock:" + HOT_KEY, "1", nx=True, ex=5):
            try:
                row = db.query("SUP-0101")
                r.setex(HOT_KEY, 300, "rebuilt")
                return row
            finally:
                r.delete("lock:" + HOT_KEY)
        time.sleep(0.02)                 # 没抢到锁，短暂等待后读缓存
        return r.get(HOT_KEY)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        t0 = time.time()
        list(pool.map(guarded, range(workers)))
        locked = time.time() - t0
    locked_calls = db.calls

    return {
        "title": "缓存击穿：热点 key 过期瞬间的并发回源",
        "n": workers,
        "without": (raw, raw_calls),
        "with": (locked, locked_calls),
        "fix": "互斥锁重建（SET NX + 短 TTL）+ 逻辑过期。抢不到锁的请求别原地自旋，睡 20ms 再读。",
    }


# ---------- 雪崩：大批 key 同时过期（实测，不是推算） ----------

def avalanche(r, n=500, wait=2.2):
    """两组 key 都用 2 秒级的短 TTL，等 2.2 秒后再并发读，
    数「有多少个读到了空」——那就是这一刻会打到后端的请求数。"""
    key_a = "sku:avalanche:%d"
    key_b = "sku:rand:%d"

    # A 组：统一 TTL=2 秒，到点一起失效
    pipe = r.pipeline()
    for i in range(n):
        pipe.setex(key_a % i, 2, "v")
    for i in range(n):
        pipe.setex(key_b % i, random.randint(2, 240), "v")   # B 组：TTL 打散 2–240 秒
    pipe.execute()

    print(f"  等 {wait}s 让短 TTL 的 key 到期 ...")
    time.sleep(wait)

    def miss(key):
        return 0 if r.get(key) is not None else 1

    with ThreadPoolExecutor(max_workers=50) as pool:
        t0 = time.time()
        miss_a = sum(pool.map(lambda i: miss(key_a % i), range(n)))
        cost_a = time.time() - t0
        t0 = time.time()
        miss_b = sum(pool.map(lambda i: miss(key_b % i), range(n)))
        cost_b = time.time() - t0

    r.delete(*[key_a % i for i in range(n)], *[key_b % i for i in range(n)])

    return {
        "title": "缓存雪崩：同一时刻有多少 key 失效",
        "n": n,
        "without": (cost_a, miss_a),
        "with": (cost_b, miss_b),
        "fix": "TTL 加随机抖动（基准 + 0~120 秒），让失效点错开；再叠加多级缓存与熔断降级。"
               f"实测：统一 TTL 时 {miss_a}/{n} 个 key 在同一刻失效；打散后只有 {miss_b}/{n} 个。",
    }


def md(results) -> str:
    lines = [
        "# Redis 三兄弟实验记录",
        "",
        f"- 后端模拟延时：{DB_LATENCY_MS} ms",
        f"- 时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        "- 三组数字都是实测：穿透/击穿数的是「模拟后端的调用次数」，雪崩数的是「同一时刻读到空的 key 个数」",
        "",
        "| 问题 | 并发/请求量 | 无防护耗时 | 无防护回源次数 | 有防护耗时 | 有防护回源次数 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for x in results:
        lines.append(
            f"| {x['title']} | {x['n']} | {x['without'][0]:.2f} | {x['without'][1]} "
            f"| {x['with'][0]:.2f} | {x['with'][1]} |"
        )
    lines += ["", "## 每条对应的做法", ""]
    for x in results:
        lines += [f"### {x['title']}", "", f"- 现象：{x['fix']}", ""]
    lines += [
        "## 面试口径（三句话说清）",
        "",
        "1. **穿透**是查不存在的数据，缓存永远不命中 → 空值缓存 + 布隆过滤器。",
        "2. **击穿**是单个热点 key 过期瞬间被打穿 → 互斥锁重建 / 逻辑过期。",
        "3. **雪崩**是大量 key 同时过期或 Redis 整体挂了 → TTL 打散 + 多级缓存 + 熔断降级。",
        "",
        "区别的关键：穿透是「数据不存在」，击穿是「一个热点 key 到期」，雪崩是「一片 key 到期或整层不可用」。",
        "",
    ]
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=6379)
    ap.add_argument("--password", default="")
    ap.add_argument("--unix-socket", default="", help="走 unix socket 连（绕开 TCP，本地调试用）")
    ap.add_argument("--mode", choices=["all", "penetration", "breakdown", "avalanche"], default="all")
    ap.add_argument("--out", default="assets/07-缓存三兄弟实验.md")
    args = ap.parse_args()

    if args.unix_socket:
        r = redis.Redis(unix_socket_path=args.unix_socket, socket_timeout=5, decode_responses=True)
        where = f"unix:{args.unix_socket}"
    else:
        r = redis.Redis(host=args.host, port=args.port, password=args.password or None,
                        socket_timeout=5, decode_responses=True)
        where = f"{args.host}:{args.port}"
    r.ping()
    print(f"Redis 已连接 {where}")

    db = FakeDB()
    results = []
    if args.mode in ("all", "penetration"):
        print("跑穿透实验 ...")
        results.append(penetration(r, db))
    if args.mode in ("all", "breakdown"):
        print("跑击穿实验 ...")
        results.append(breakdown(r, db))
    if args.mode in ("all", "avalanche"):
        print("跑雪崩实验 ...")
        results.append(avalanche(r))

    for x in results:
        print(f"  {x['title']}: 回源 {x['without'][1]} → {x['with'][1]}")

    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(md(results))
    print(f"报告已写：{args.out}")


if __name__ == "__main__":
    main()