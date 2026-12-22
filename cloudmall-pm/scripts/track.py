#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cloudmall-pm / scripts/track.py
埋点上报器 + 数据合成器（M11）。

两个用途：
    report   真实上报一条事件（前端/脚本调用），event_no 由调用方给 → 天然幂等
    synth    按概率模型合成一批会话，让漏斗有真实分布可算（CI 也用这个造数）

为什么要有 synth：
    漏斗的口径（会话去重、跳出率、归因）在没有分布的数据上验不出来。
    手写 5 条事件只能验证"能跑"，验不出"一人看 10 次不该算 10 个 UV"。

用法：
    python3 scripts/track.py synth --sessions 120 --seed 42
    python3 scripts/track.py report --type item_view --session S001 --sku 5 --source search
"""
import argparse
import json
import os
import random
import string
import sys
from datetime import datetime, timedelta

import pymysql

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

DB = dict(host=os.getenv("CM_HOST", "127.0.0.1"), port=int(os.getenv("CM_PORT", "3306")),
          user=os.getenv("CM_USER", "root"), password=os.getenv("CM_PASS", ""),
          database=os.getenv("CM_DB", "cloudmall"), charset="utf8mb4", autocommit=True)

SOURCES = ["direct", "search", "search", "share", "cps_taobao", "cps_weibo"]
DEVICES = ["pc", "mobile", "mobile", "miniapp"]


def conn():
    c = pymysql.connect(**DB)
    if hasattr(c, "set_character_set"):
        c.set_character_set("utf8mb4")
    return c


def rid(prefix, n=8):
    return prefix + "".join(random.choices(string.ascii_uppercase + string.digits, k=n))


def ensure_table():
    sys.path.insert(0, HERE)
    from mall import _split_sql          # 复用同一套逐字符切分器，别另写一份
    sql_path = os.path.join(ROOT, "sql", "08-events.sql")
    text = open(sql_path, encoding="utf-8").read()
    c = conn()
    with c.cursor() as cur:
        for st in _split_sql(text):
            cur.execute(st)
    c.close()


def insert(cur, session_id, event_type, member_id=None, page=None, sku_id=None,
           biz_no=None, source=None, device="pc", ts=None, props=None, event_no=None):
    cur.execute("""INSERT IGNORE INTO event_log
        (event_no, session_id, member_id, event_type, page, sku_id, biz_no, source, device, ts, props)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (event_no or rid("EV"), session_id, member_id, event_type, page, sku_id,
         biz_no, source, device, ts or datetime.now(),
         json.dumps(props, ensure_ascii=False) if props else None))


def cmd_report(a):
    c = conn()
    with c.cursor() as cur:
        insert(cur, a.session, a.type, sku_id=a.sku, page=a.page, biz_no=a.biz_no,
               source=a.source, device=a.device, event_no=a.event_no)
    c.close()
    print(f"✔ {a.type} session={a.session}")


def cmd_synth(a):
    """按概率模型造会话：落地 → 详情 → 加购 → 下单 → 支付，各步按转化率衰减。

    两个刻意的设计，都是被第一次跑出来的数"打回来"才加的：
      1. 每个页面都要报 page_view（详情/购物车/订单/收银台）。
         只报落地页的 page_view 会让"跳出率"恒等于 100% —— 因为每个会话
         都只有 1 次 page_view。数算得对，数据模型是错的。
      2. 默认 TRUNCATE 再灌（合成数据必须可重放）。追加会让看板把两轮
         数据叠在一起，读数就废了。要追加用 --keep。
    """
    random.seed(a.seed)
    ensure_table()
    c = conn()
    with c.cursor() as cur:
        if not a.keep:
            cur.execute("TRUNCATE TABLE event_log")
        cur.execute("SELECT id FROM sku ORDER BY id")
        skus = [r[0] for r in cur.fetchall()]
        # biz_no 语义是"这张单据在各自表里的编号"，不是同一个东西：
        #   order_submit → order.order_no
        #   pay_success  → payment_order.pay_no
        # R9 就是按这个语义分别勾稽的，混用会被断言当场抓出来。
        cur.execute("""SELECT p.pay_no, o.order_no FROM payment_order p
                       JOIN `order` o ON o.payment_order_id = p.id
                       WHERE p.paid_at IS NOT NULL
                       ORDER BY p.id""")
        paid = [(r[0], r[1]) for r in cur.fetchall()]

        now = datetime.now()
        ev = 0
        sessions = pay_used = 0
        pay_broken = 0

        for i in range(a.sessions):
            sid = f"S{a.seed}{i:04d}"
            member = random.choice([None, 1, 2, 3]) if random.random() < 0.6 else None
            src = random.choice(SOURCES)
            dev = random.choice(DEVICES)
            t0 = now - timedelta(minutes=random.randint(1, 60 * 24 * 3))

            def emit(etype, page, sku=None, biz=None, sec=0, props=None):
                nonlocal ev
                insert(cur, sid, etype, member, page, sku, biz, src, dev,
                       t0 + timedelta(seconds=sec), props)
                ev += 1

            # ① 落地
            emit("page_view", "list")
            sessions += 1

            # 跳出：只看一页就走（约 42%）。注意此时会话只有 1 次 page_view，
            # 这才是"跳出率"的分子。
            if random.random() < 0.42:
                continue

            # ② 浏览若干商品详情（每次浏览 = 一次 page_view + 一次 item_view）
            picked = random.sample(skus, k=min(random.randint(1, 4), len(skus)))
            for k, sku in enumerate(picked):
                emit("page_view", "detail", sku, sec=20 * (k + 1))
                emit("item_view", "detail", sku, sec=20 * (k + 1) + 3)
            if random.random() >= 0.18:          # 详情→加购 18%
                continue

            sku = random.choice(picked)
            emit("add_cart", "cart", sku, sec=120)
            emit("page_view", "cart", sku, sec=118)
            emit("checkout", "order", sku, sec=180)
            emit("page_view", "order", sku, sec=179)

            if random.random() >= 0.55:          # 加购→下单 55%
                continue

            pay_no = order_no = None
            if pay_used < len(paid) and random.random() < 0.7:
                pay_no, order_no = paid[pay_used]
                pay_used += 1
            else:
                pay_broken += 1                   # 没有真实单号可挂，链就断在这
            emit("order_submit", "order", sku, order_no, sec=240)
            emit("page_view", "pay", sku, pay_no, sec=239)

            if pay_no and random.random() < 0.8:  # 下单→支付 80%
                emit("pay_success", "pay", sku, pay_no, sec=300)
            elif random.random() < 0.3:
                emit("pay_fail", "pay", sku, pay_no, sec=300,
                     props={"reason": "余额不足"})

    c.close()
    if pay_broken:
        print(f"⚠ 有 {pay_broken} 个会话走到下单却没有真实支付单可挂（库中已支付单只有 "
              f"{len(paid)} 个）——这些会话的「支付」环节会断，漏斗末端的样本被截断。")
    print(f"✔ 合成 {sessions} 个会话、{ev} 条事件；"
          f"其中 {pay_used} 个会话挂了真实订单号（重放：{'追加' if a.keep else '先清空'}）")


def main():
    p = argparse.ArgumentParser(description="埋点上报与合成")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("report")
    r.add_argument("--type", required=True,
                   choices=["page_view", "item_view", "add_cart", "checkout",
                            "order_submit", "pay_success", "pay_fail", "refund_apply"])
    r.add_argument("--session", required=True)
    r.add_argument("--member", type=int, default=None)
    r.add_argument("--page", default=None)
    r.add_argument("--sku", type=int, default=None)
    r.add_argument("--biz-no", default=None)
    r.add_argument("--source", default=None)
    r.add_argument("--device", default="pc", choices=["pc", "mobile", "miniapp"])
    r.add_argument("--event-no", default=None, help="幂等键，重复上报用同一个")
    r.set_defaults(func=cmd_report)

    s = sub.add_parser("synth")
    s.add_argument("--sessions", type=int, default=120)
    s.add_argument("--seed", type=int, default=42)
    s.add_argument("--keep", action="store_true", help="追加而不是先 TRUNCATE（默认清空）")
    s.set_defaults(func=cmd_synth)

    a = p.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()