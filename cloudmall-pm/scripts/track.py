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

M17 起，分工改了（这是这一轮最重要的一处）：
    synth 只造"逛"——落地 / 详情 / 加购 / 点结算，事件 is 合成（session_id 以 SYN 开头）；
    "下单 / 支付"两格**必须由业务自己打点**（mall.py 的 _track_biz），
    因为那两格一旦造假，漏斗末端的转化率就是编的。
    想看到真实下单进漏斗：python3 scripts/mall.py order --items 1:1 --member 2 --session <SYN...>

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
    # 前端上报一律 CLIENT（后端业务事件由 mall._track_biz 写成 SERVER）。
    # 有了这个标记，B23 才能把"没有来源的成交"拆成"后端链路"和"前端丢了 utm"两类。
    props = dict(props or {})
    props.setdefault("channel_kind", "CLIENT")
    cur.execute("""INSERT IGNORE INTO event_log
        (event_no, session_id, member_id, event_type, page, sku_id, biz_no, source, device, ts, props)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (event_no or rid("EV"), session_id, member_id, event_type, page, sku_id,
         biz_no, source, device, ts or datetime.now(),
         json.dumps(props, ensure_ascii=False)))


def cmd_report(a):
    c = conn()
    with c.cursor() as cur:
        insert(cur, a.session, a.type, sku_id=a.sku, page=a.page, biz_no=a.biz_no,
               source=a.source, device=a.device, event_no=a.event_no)
    c.close()
    print(f"✔ {a.type} session={a.session}")


def cmd_synth(a):
    """按概率模型造"逛"的会话：落地 → 详情 → 加购 → 点结算。

    三个刻意的设计，都是被真实跑出来的数"打回来"才加的：
      1. 每个页面都要报 page_view（详情/购物车/订单）。
         只报落地页的 page_view 会让"跳出率"恒等于 100% —— 因为每个会话
         都只有 1 次 page_view。数算得对，数据模型是错的。
      2. 只删自己造的会话（session_id LIKE 'SYN%'），不再 TRUNCATE 全表。
         以前 TRUNCATE 是"合成数据必须可重放"的办法，但 M17 之后表里还有
         业务自己写的事件——TRUNCATE 会把它们一起删掉，漏斗直接断成两截。
      3. **不造 order_submit / pay_success**。这两格交给业务（mall.py）。
         想造一个"真实下单"的会话，用 --pick 拿到会话号，再拿它去下单。
    """
    random.seed(a.seed)
    ensure_table()
    c = conn()
    with c.cursor() as cur:
        if not a.keep:
            cur.execute("DELETE FROM event_log WHERE session_id LIKE 'SYN%%'")
        cur.execute("SELECT id FROM sku ORDER BY id")
        skus = [r[0] for r in cur.fetchall()]

        now = datetime.now()
        ev = 0
        sessions = checkout_sids = 0
        picked = []

        for i in range(a.sessions):
            sid = "SYN%d-%04d" % (a.seed, i)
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

            # 跳出：只看一页就走（约 42%）。此时会话只有 1 次 page_view，
            # 这才是"跳出率"的分子。
            if random.random() < 0.42:
                continue

            # ② 浏览若干商品详情（每次浏览 = 一次 page_view + 一次 item_view）
            picked_sku = random.sample(skus, k=min(random.randint(1, 4), len(skus)))
            for k, sku in enumerate(picked_sku):
                emit("page_view", "detail", sku, sec=20 * (k + 1))
                emit("item_view", "detail", sku, sec=20 * (k + 1) + 3)
            if random.random() >= 0.18:          # 详情→加购 18%
                continue

            sku = random.choice(picked_sku)
            emit("add_cart", "cart", sku, sec=120)
            emit("page_view", "cart", sku, sec=118)

            if random.random() >= 0.55:          # 加购→点结算 55%
                continue

            emit("checkout", "order", sku, sec=180)
            emit("page_view", "order", sku, sec=179)
            checkout_sids += 1
            if len(picked) < a.pick:
                picked.append((sid, sku))

        # M25：被挑中"接真实业务"的会话，必须落在**刚刚**。
        # 不这么做的话，它会把 3 天前的浏览和今天的下单拼进同一个 session——
        # R47 抓到的就是这种拼接（跨度 1052 分钟）：判据没错，是这个 fixture 错了。
        # 做法是整段平移，保持会话内部相对顺序不变。
        for sid, _sku in picked:
            cur.execute("SELECT MIN(ts) FROM event_log WHERE session_id=%s", (sid,))
            first = cur.fetchone()[0]
            if first is None:
                continue
            delta = int((now - timedelta(minutes=8) - first).total_seconds())
            cur.execute("UPDATE event_log SET ts = ts + INTERVAL %s SECOND WHERE session_id=%s",
                        (delta, sid))

    c.close()
    print("✔ 合成 %d 个会话（前缀 SYN）、%d 条事件；其中 %d 个走到「结算」但没下单。"
          % (sessions, ev, checkout_sids))
    print("  下单/支付两格不在这里造 —— 要让真实业务进漏斗：")
    for sid, sku in picked:
        print("  PICK=%s sku=%s" % (sid, sku))
    print("  用法：python3 scripts/mall.py order --items %s:1 --member 2 --session %s"
          % (picked[0][1] if picked else 1, picked[0][0] if picked else "SYN0-0000"))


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
    s.add_argument("--keep", action="store_true", help="保留上一轮合成会话（默认只删 SYN%% 前缀）")
    s.add_argument("--pick", type=int, default=3, help="打印几个「可拿去真实下单」的会话号")
    s.set_defaults(func=cmd_synth)

    a = p.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()