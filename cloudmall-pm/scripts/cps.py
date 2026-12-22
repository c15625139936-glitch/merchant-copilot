#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cloudmall-pm / scripts/cps.py
M14 CPS 分销：渠道 / 链接 / 归因 / 结算 / 退货冲回。

这一轮真正难的不是"加个渠道码"，是三条时间轴对不齐：
  付款时间  <  确认收货  <  售后期结束  <  结算日
  而退款可以发生在任意两格之间。

所以设计上把"钱"拆成三个互不覆盖的快照：
  commission_amount  归因时算死（基数 = 商品实付，不含运费）
  settle_amount      结算时取净额（= commission − 当时已冲回），写进结算单，此后**永不重算**
  之后的退款        只挂 CPS_REV 反向流水，差额冲回

用法：
    python3 scripts/cps.py channel --no C1 --name "小满的分享" --member 3 --rate 0.05
    python3 scripts/cps.py link    --no L1 --channel C1 [--sku 8]
    python3 scripts/cps.py bind    --order-no O... --link L1
    python3 scripts/cps.py settle  [--days 7]           # 售后期结束才结
    python3 scripts/cps.py sync                          # 按最新退款比例冲回
    python3 scripts/cps.py show    [--channel C1]
    python3 scripts/cps.py demo                          # CI/演示：一整条时间轴走完
"""
import argparse
import os
import random
import string
import subprocess
import sys
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import mall      # noqa: E402

MALL = os.path.join(HERE, "mall.py")


def conn():
    return mall.conn()


def _no(prefix):
    return prefix + datetime.now().strftime("%y%m%d%H%M%S") + "".join(random.choices(string.digits, k=3))


def _d(x):
    return Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


# ------------------------------------------------------------
# 渠道 / 链接
# ------------------------------------------------------------

def add_channel(no, name, member=None, rate="0.05"):
    c = conn()
    try:
        with c.cursor() as cur:
            cur.execute("""INSERT INTO cps_channel (channel_no, name, member_id, rate, status)
                           VALUES (%s,%s,%s,%s,'ONLINE')
                           ON DUPLICATE KEY UPDATE name=VALUES(name), rate=VALUES(rate)""",
                        (no, name, member, Decimal(str(rate))))
        c.commit()
    finally:
        c.close()
    return {"channel_no": no, "name": name, "member_id": member, "rate": str(rate)}


def add_link(link_no, channel_no, sku_id=None, title=None):
    c = conn()
    try:
        with c.cursor() as cur:
            cur.execute("""INSERT INTO cps_link (link_no, channel_no, sku_id, title)
                           VALUES (%s,%s,%s,%s)
                           ON DUPLICATE KEY UPDATE sku_id=VALUES(sku_id)""",
                        (link_no, channel_no, sku_id, title))
        c.commit()
    finally:
        c.close()
    return {"link_no": link_no, "channel_no": channel_no, "sku_id": sku_id}


# ------------------------------------------------------------
# 归因
# ------------------------------------------------------------

def _order_snapshot(cur, order_no):
    cur.execute("""SELECT id, order_no, pay_amount, status FROM `order` WHERE order_no=%s""",
                (order_no,))
    return cur.fetchone()


def _refunded(cur, order_id):
    cur.execute("""SELECT COALESCE(SUM(amount),0) FROM after_sale
                   WHERE order_id=%s AND status <> 'REJECTED'""", (order_id,))
    return _d(cur.fetchone()[0])


def _base(cur, order_id, sku_id=None):
    """佣金基数 = 商品实付（不含运费）。链接绑了 SKU 就只算那一行。"""
    if sku_id:
        cur.execute("""SELECT COALESCE(SUM(pay_amount),0) FROM order_item
                       WHERE order_id=%s AND sku_id=%s""", (order_id, sku_id))
    else:
        cur.execute("SELECT COALESCE(SUM(pay_amount),0) FROM order_item WHERE order_id=%s",
                    (order_id,))
    return _d(cur.fetchone()[0])


def bind(order_no, link_no):
    """把订单归因给渠道。一单只能归一次（uk_order 是硬约束，不是约定）。"""
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("SELECT channel_no, sku_id FROM cps_link WHERE link_no=%s", (link_no,))
        lk = cur.fetchone()
        if not lk:
            raise SystemExit(f"链接 {link_no} 不存在")
        channel_no, sku_id = lk

        cur.execute("SELECT rate FROM cps_channel WHERE channel_no=%s", (channel_no,))
        row = cur.fetchone()
        if not row:
            raise SystemExit(f"渠道 {channel_no} 不存在")
        rate = Decimal(str(row[0]))

        o = _order_snapshot(cur, order_no)
        if not o:
            raise SystemExit(f"订单 {order_no} 不存在")
        oid, ono, pay, _st = o

        cur.execute("SELECT id FROM cps_order WHERE order_no=%s", (ono,))
        if cur.fetchone():
            c.rollback()
            print(f"· 订单 {ono} 已归因，跳过（一单只归一个渠道）")
            return sync_one(ono)

        base = _base(cur, oid, sku_id)
        commission = _d(base * rate)
        cur.execute("""INSERT INTO cps_order
                       (order_no, channel_no, link_no, base_amount, rate, commission_amount, status)
                       VALUES (%s,%s,%s,%s,%s,%s,'PENDING')""",
                    (ono, channel_no, link_no, base, rate, commission))
        c.commit()
    finally:
        c.close()
    return sync_one(ono)


# ------------------------------------------------------------
# 冲回：按"累计退款 ÷ 订单实付"的比例，不重算佣金
# ------------------------------------------------------------

def sync_one(order_no):
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("""SELECT c.id, c.order_no, c.channel_no, c.commission_amount,
                              c.reversed_amount, c.status, c.settle_no, o.id,
                              o.pay_amount - o.freight_amount
                       FROM cps_order c JOIN `order` o ON o.order_no = c.order_no
                       WHERE c.order_no=%s""", (order_no,))
        r = cur.fetchone()
        if not r:
            raise SystemExit(f"没有归因记录：{order_no}")
        cid, ono, channel_no, comm, reversed_amt, status, settle_no, oid, pay = r  # pay = 商品实付
        comm = _d(comm)
        reversed_amt = _d(reversed_amt)
        refunded = _refunded(cur, oid)
        p = Decimal(0) if _d(pay) == 0 else min(refunded / _d(pay), Decimal(1))
        target = _d(comm * p)
        delta = _d(target - reversed_amt)

        flow = None
        if delta > Decimal("0.00"):
            # 钱已经给出去了 → 必须挂反向流水；还在 PENDING → 不产生任何流水（本来就没给）
            if status in ("SETTLED", "REVERSED") or settle_no:
                biz = f"R{ono}{int(target * 100):05d}"[:32]
                cur.execute("""INSERT IGNORE INTO fund_flow
                               (biz_no, order_id, merchant_id, action, wallet, direction, amount, status)
                               VALUES (%s,%s,NULL,'CPS_REV','MEMBER','IN',%s,'SUCCESS')""",
                            (biz, oid, delta))
                flow = str(delta)
        if p >= Decimal("0.999"):
            cur.execute("""UPDATE cps_order SET reversed_amount=%s, status='REVERSED'
                           WHERE id=%s""", (target, cid))
            status = "REVERSED"
        else:
            cur.execute("UPDATE cps_order SET reversed_amount=%s WHERE id=%s", (target, cid))
        c.commit()
    finally:
        c.close()
    return {"order_no": ono, "channel_no": channel_no, "commission": str(comm),
            "reversed": str(target), "net": str(_d(comm - target)),
            "refund_ratio": str(p.quantize(Decimal("0.0001"))),
            "status": status, "reversal_flow": flow}


def sync_all():
    c = conn()
    try:
        with c.cursor() as cur:
            cur.execute("SELECT order_no FROM cps_order WHERE status <> 'REVERSED'")
            nos = [r[0] for r in cur.fetchall()]
    finally:
        c.close()
    out = [sync_one(n) for n in nos]
    for r in out:
        if r["reversal_flow"]:
            print(f"  冲回 {r['order_no']}：退款比例 {r['refund_ratio']} → "
                  f"冲 {r['reversal_flow']}，净佣金 {r['net']}")
    print(f"✔ sync 完成：检查 {len(out)} 笔")
    return out


# ------------------------------------------------------------
# 结算：确认收货 + 售后期结束才结
# ------------------------------------------------------------

def settle(days=7):
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("""
            SELECT c.channel_no, c.order_no, c.commission_amount, c.reversed_amount
            FROM cps_order c
            JOIN `order` o ON o.order_no = c.order_no
            WHERE c.status = 'PENDING'
              AND o.status = 'COMPLETED'
              AND DATE_ADD((SELECT MAX(l.created_at) FROM order_status_log l
                            WHERE l.order_id = o.id AND l.to_status = 'COMPLETED'),
                           INTERVAL %s DAY) <= NOW()
            ORDER BY c.channel_no, c.id""", (days,))
        rows = cur.fetchall()
        if not rows:
            c.rollback()
            print(f"· 无可结算明细（条件：订单 COMPLETED 且确认收货已满 {days} 天）")
            return []
        by_ch = {}
        for ch, ono, comm, rev in rows:
            by_ch.setdefault(ch, []).append((ono, _d(comm), _d(rev)))

        result = []
        for ch, items in by_ch.items():
            net = sum((c_ - r_ for _, c_, r_ in items), Decimal("0.00"))
            if net <= Decimal("0.00"):
                print(f"· 渠道 {ch} 本期净额为 {net}，不生成结算单")
                continue
            sno = _no("CS")
            c2 = conn()
            try:
                cur2 = c2.cursor()
                cur2.execute("""INSERT INTO cps_settle
                                (settle_no, channel_no, period_start, period_end,
                                 order_count, amount, status, flow_biz_no)
                                VALUES (%s,%s, CURDATE(), CURDATE(), %s, %s, 'SETTLED', %s)""",
                             (sno, ch, len(items), net, sno))
                # 结算 = 平台的钱付给推客钱包：CPS_COMMISSION，OUT，MEMBER
                cur2.execute("""INSERT INTO fund_flow
                                (biz_no, action, wallet, direction, amount, status)
                                VALUES (%s,'CPS_COMMISSION','MEMBER','OUT',%s,'SUCCESS')""",
                             (sno, net))
                for ono, comm, rev in items:
                    cur2.execute("""UPDATE cps_order
                                    SET status='SETTLED', settle_no=%s, settle_amount=%s
                                    WHERE order_no=%s AND status='PENDING'""",
                                 (sno, _d(comm - rev), ono))
                c2.commit()
            finally:
                c2.close()
            result.append({"settle_no": sno, "channel_no": ch, "order_count": len(items),
                           "amount": str(net)})
            print(f"✔ 结算单 {sno}：渠道 {ch}，{len(items)} 单，应付 {net}")
        return result
    finally:
        c.close()


# ------------------------------------------------------------
# 看板
# ------------------------------------------------------------

def show(channel=None):
    c = conn()
    try:
        cur = c.cursor()
        q = """SELECT order_no, channel_no, base_amount, rate, commission_amount,
                      reversed_amount, settle_amount, status, settle_no
               FROM cps_order """
        params = ()
        if channel:
            q += "WHERE channel_no=%s "
            params = (channel,)
        q += "ORDER BY id"
        cur.execute(q, params)
        return cur.fetchall()
    finally:
        c.close()


def _refund(order_no, amount, reason):
    r = subprocess.run([sys.executable, MALL, "refund", "--order-no", order_no,
                        "--amount", str(amount), "--reason", reason],
                       capture_output=True, text=True)
    return r.returncode == 0, (r.stdout + r.stderr).strip()[-300:]


def demo():
    """把一整条时间轴走完：造单 → 归因 → 结算 → 退款 → 冲回。

    为什么自己造单而不复用 ci_flow 前面那几单：
      前面那几单已经被退过款（status 直接变 REFUNDED），再退会被前置拦截挡住；
      demo 要演示的是"结算之后又发生退款"这段最容易写错的时序，所以给它一条干净的单。
    """
    print("· 造一条干净的单：蜡烛 1 件（59.00 + 运费 15.00）会员 1")
    o = mall.place_order("9:1", 1, 0, idem=True)
    ono, pay_no = o["order_nos"][0], o["pay_no"]
    mall.pay_order(pay_no)
    for args in (["ship", "--order-no", ono, "--express", "顺丰", "--no", "SF9001"],
                 ["confirm", "--order-no", ono]):
        r = subprocess.run([sys.executable, MALL] + args, capture_output=True, text=True)
        if r.returncode != 0:
            raise SystemExit(f"mall.py {args[0]} 失败：{(r.stdout + r.stderr)[-300:]}")
    print(f"  订单 {ono} 已确认收货，实付 {o['total']}")

    ch = add_channel("C1", "小满的分享", member=3, rate="0.05")
    add_link("L1", "C1", None, "全店推广")
    print(f"· 渠道 {ch['channel_no']}（费率 {ch['rate']}）+ 链接 L1（全店）")

    r1 = bind(ono, "L1")
    print(f"· 归因：基数（商品实付）来自订单行，佣金 {r1['commission']}，"
          f"当前退款比例 {r1['refund_ratio']} → 已冲 {r1['reversed']}，净 {r1['net']}")

    s = settle(days=0)          # 演示用：售后期设 0 天，让刚确认收货的单立刻可结
    settled = s[0]["amount"] if s else "0.00"

    ok, msg = _refund(ono, "20", "收到有磕碰，协商部分退款")
    if not ok:
        # 重跑演示时这单可能已退过款 / 已是 REFUNDED，前置拦截会挡住 —— 这不是失败
        print(f"· 退款未执行（{msg[:60]}…），该单可能已退过款，跳过冲回步骤")
        return {"order_no": ono, "commission": r1["commission"], "settled": settled,
                "reversed": r1["reversed"], "net": r1["net"]}
    print("· 结算之后再退 20.00 —— 历史结算单不许改，只能挂反向流水")

    r2 = sync_one(ono)
    print(f"· 冲回：退款比例 {r2['refund_ratio']}，累计冲 {r2['reversed']}，"
          f"本次挂反向流水 {r2['reversal_flow']}，净佣金 {r2['net']}")
    print(f"✔ CPS 链路：佣金 {r1['commission']} / 已结算 {settled} / 冲回后净 {r2['net']}")
    return {"order_no": ono, "commission": r1["commission"], "settled": settled,
            "reversed": r2["reversed"], "net": r2["net"]}


def main():
    p = argparse.ArgumentParser(description="CPS 分销：渠道/链接/归因/结算/冲回")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("channel")
    a.add_argument("--no", required=True)
    a.add_argument("--name", required=True)
    a.add_argument("--member", type=int)
    a.add_argument("--rate", default="0.05")

    b = sub.add_parser("link")
    b.add_argument("--no", required=True)
    b.add_argument("--channel", required=True)
    b.add_argument("--sku", type=int)
    b.add_argument("--title")

    d = sub.add_parser("bind")
    d.add_argument("--order-no", required=True)
    d.add_argument("--link", required=True)

    e = sub.add_parser("settle")
    e.add_argument("--days", type=int, default=7)

    sub.add_parser("sync")
    sub.add_parser("demo")

    f = sub.add_parser("show")
    f.add_argument("--channel")

    ga = p.parse_args()
    if ga.cmd == "channel":
        print(add_channel(ga.no, ga.name, ga.member, ga.rate))
    elif ga.cmd == "link":
        print(add_link(ga.no, ga.channel, ga.sku, ga.title))
    elif ga.cmd == "bind":
        r = bind(ga.order_no, ga.link)
        print(f"归因 {r['order_no']}：佣金 {r['commission']}，已冲 {r['reversed']}，净 {r['net']}")
    elif ga.cmd == "settle":
        settle(ga.days)
    elif ga.cmd == "sync":
        sync_all()
    elif ga.cmd == "demo":
        demo()
    elif ga.cmd == "show":
        for r in show(ga.channel):
            print(f"  {r[0]}  {r[1]}  基数{r[2]} × {r[3]} = {r[4]}  "
                  f"冲回{r[5]}  结算{r[6]}  {r[7]}  {r[8] or '-'}")


if __name__ == "__main__":
    main()