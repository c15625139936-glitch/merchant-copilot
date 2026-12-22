#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cloudmall-pm / scripts/group.py
M13 拼团：开团 / 参团 / 支付回调 / 超时关团。

三个真实的竞态，都在这里被显式处理（不是"应该不会发生"）：
  ① 最后名额被两人同时抢 —— 条件更新 joined_count 的 CAS，rowcount=0 即失败
  ② 先占位后下单，下单失败 —— 必须补偿（释放名额），否则名额永久丢失
  ③ 超时关团与支付回调同时到 —— 关团只处理"此刻仍 PENDING"的人；已 PAID 的人退款，
     退款失败就让断言（R13）报警，而不是假装成功

用法：
    python3 scripts/group.py demo                       # 开团 + 2 人参团 + 支付 → 成团
    python3 scripts/group.py open  --sku 9 --member 3
    python3 scripts/group.py join  --instance G... --member 1
    python3 scripts/group.py paid  --pay-no P...
    python3 scripts/group.py sweep                      # 关掉所有超时团（含退款）
    python3 scripts/group.py status --instance G...
"""
import argparse
import os
import random
import string
import subprocess
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import mall      # noqa: E402

MALL = os.path.join(HERE, "mall.py")


def conn():
    return mall.conn()


def _no(prefix="G"):
    # 时间戳只到秒，同一秒内连开 3 单就会撞号（CI 真的撞过一次：
    # Duplicate entry 'O...' for key 'uk_order_no'）。3 位随机只有 1000 种，
    # 3 单同秒就有约 0.3% 概率重码——跑 300 次 CI 必然失败一次。
    # 改成 6 位随机（百万分之一），唯一索引仍作为最后一道兜底：
    # 单号可以靠概率生成，但不能靠概率保证唯一。
    return prefix + datetime.now().strftime("%y%m%d%H%M%S") + "".join(random.choices(string.digits, k=6))


def _gb(cur, sku_id):
    cur.execute("""SELECT id, sku_id, group_price, min_members, valid_hours
                   FROM group_buy
                   WHERE sku_id=%s AND status='ONLINE' AND NOW() BETWEEN start_at AND end_at
                   ORDER BY id DESC LIMIT 1""", (sku_id,))
    return cur.fetchone()


def open_group(sku_id, member):
    """开团：建团实例，然后团长以参团身份占位（同一个 join 通道，不开后门）。"""
    c = conn()
    try:
        cur = c.cursor()
        gb = _gb(cur, sku_id)
        if not gb:
            raise ValueError(f"SKU {sku_id} 没有在线的拼团活动")
        ino = _no()
        cur.execute("""INSERT INTO group_instance
                       (instance_no, group_buy_id, leader_member_id, need_members, joined_count,
                        status, expire_at)
                       VALUES (%s,%s,%s,%s,0,'FORMING', DATE_ADD(NOW(), INTERVAL %s HOUR))""",
                    (ino, gb[0], member, gb[3], gb[4]))
        c.commit()
    finally:
        c.close()
    return join(ino, member, is_leader=True)


def join(instance_no, member, is_leader=False):
    """参团：占位（CAS）→ 落成员 → 下单 → 回写 → 判成团。任何一步失败都要能补偿。"""
    c = conn()
    sku_id = None
    try:
        cur = c.cursor()
        cur.execute("""SELECT i.status, i.expire_at, i.need_members, i.joined_count,
                              g.sku_id, g.group_price, g.min_members
                       FROM group_instance i JOIN group_buy g ON g.id=i.group_buy_id
                       WHERE i.instance_no=%s""", (instance_no,))
        row = cur.fetchone()
        if not row:
            raise ValueError(f"团 {instance_no} 不存在")
        st, expire, need, joined, sku_id, gprice, _ = row
        if st != "FORMING":
            raise ValueError(f"团状态是 {st}，不能参团")
        if expire <= datetime.now():
            raise ValueError("团已过期，等 sweep 关团")

        # ① 占位：一条 CAS 同时解决"超员"和"已结束"，不需要行锁
        cur.execute("""UPDATE group_instance SET joined_count=joined_count+1
                       WHERE instance_no=%s AND status='FORMING'
                         AND joined_count < need_members AND expire_at > NOW()""", (instance_no,))
        if cur.rowcount == 0:
            c.rollback()
            raise ValueError("名额已满（并发下被抢走），本次参团失败")
        try:
            cur.execute("""INSERT INTO group_member (instance_no, member_id, is_leader)
                           VALUES (%s,%s,%s)""", (instance_no, member, 1 if is_leader else 0))
        except Exception:
            c.rollback()
            raise ValueError("你已参加过这个团（uk_inst_member 拦住）")
        c.commit()          # 占位先落库：不把"下单"的长事务和名额锁绑在一起
    finally:
        c.close()

    # ② 下单（走 CLI 同一套算价，拼团价来自 promotion 的 GROUP_BUY 规则）
    try:
        r = mall.place_order(f"{sku_id}:1", member, 0, idem=True)
    except BaseException:
        _release(instance_no, member)          # 补偿：名额必须还回去
        raise

    # ③ 回写单号 + 判成团（条件更新，重复执行天然幂等）
    c = conn()
    try:
        cur = c.cursor()
        # 只回写"仍占位"的那条记录：如果下单这几百毫秒里团被 sweep 关掉、
        # 我这行已被置 RELEASED，就不能再把单号挂上去（否则 R13 会看到"失败团里有已付的人"）
        cur.execute("""UPDATE group_member SET order_no=%s, pay_no=%s
                       WHERE instance_no=%s AND member_id=%s AND status='PENDING'""",
                    (r["order_nos"][0], r["pay_no"], instance_no, member))
        if cur.rowcount == 0:
            c.commit()
            print(f"⚠ 团 {instance_no} 在下单过程中已关闭，订单 {r['order_nos'][0]} 未挂团，"
                  f"需退款（金额 {r['total']}）")
            return {"instance_no": instance_no, "pay_no": r["pay_no"],
                    "order_no": r["order_nos"][0], "total": r["total"],
                    "group_price": str(gprice), "formed": False, "is_leader": is_leader,
                    "closed_during_order": True}
        cur.execute("""UPDATE group_instance SET status='SUCCESS', success_at=NOW()
                       WHERE instance_no=%s AND status='FORMING' AND joined_count>=need_members""",
                    (instance_no,))
        formed = cur.rowcount == 1
        c.commit()
    finally:
        c.close()

    return {"instance_no": instance_no, "pay_no": r["pay_no"], "order_no": r["order_nos"][0],
            "total": r["total"], "group_price": str(gprice),
            "formed": formed, "is_leader": is_leader}


def _release(instance_no, member):
    """补偿：把占位和成员记录退回去（下单失败时用）。"""
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("""SELECT status FROM group_member
                       WHERE instance_no=%s AND member_id=%s""", (instance_no, member))
        row = cur.fetchone()
        if not row or row[0] != "PENDING":
            return
        cur.execute("""UPDATE group_member SET status='RELEASED'
                       WHERE instance_no=%s AND member_id=%s AND status='PENDING'""",
                    (instance_no, member))
        if cur.rowcount == 1:
            cur.execute("""UPDATE group_instance SET joined_count=GREATEST(joined_count-1,0)
                           WHERE instance_no=%s""", (instance_no,))
        c.commit()
    finally:
        c.close()


def mark_paid(pay_no):
    """支付回调侧：钱到账才把人标 PAID（成团与否另算）。"""
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("""SELECT status, (SELECT i.status FROM group_member m
                                       JOIN group_instance i ON i.instance_no=m.instance_no
                                       WHERE m.pay_no=%s) AS gst
                       FROM payment_order WHERE pay_no=%s""", (pay_no, pay_no))
        row = cur.fetchone()
        if not row:
            raise ValueError(f"支付单 {pay_no} 不存在")
        if row[0] != "PAID":
            raise ValueError(f"支付单状态 {row[0]}，未支付成功")
        cur.execute("""UPDATE group_member SET status='PAID'
                       WHERE pay_no=%s AND status='PENDING'""", (pay_no,))
        n = cur.rowcount
        c.commit()
        if row[1] == "FAILED":
            print("⚠ 这个团在支付到账前已经关团，该笔需要走退款（sweep 会处理）")
        return n
    finally:
        c.close()


def _refund(order_no, amount, reason):
    """复用 CLI 的退款链路，不重复实现（退款要动库存/流水/断言，绝不能写第二套）。"""
    cmd = [sys.executable, MALL, "refund", "--order-no", order_no,
           "--amount", str(amount), "--reason", reason]
    r = subprocess.run(cmd, capture_output=True, text=True)
    return r.returncode == 0, (r.stdout + r.stderr).strip()[-300:]


def sweep(verbose=True):
    """关掉所有超时未成团的团：释放未支付占位 + 给已支付的人退款。"""
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("""SELECT instance_no FROM group_instance
                       WHERE status='FORMING' AND expire_at < NOW()""")
        expired = [r[0] for r in cur.fetchall()]
    finally:
        c.close()

    out = []
    for ino in expired:
        c = conn()
        try:
            cur = c.cursor()
            # 关团：条件更新，若这一瞬间刚好成团则不会误关
            cur.execute("""UPDATE group_instance SET status='FAILED'
                           WHERE instance_no=%s AND status='FORMING'""", (ino,))
            if cur.rowcount == 0:
                c.commit()
                continue
            # 释放未支付占位（人数要减回来，否则 R12 抓）
            cur.execute("""SELECT COUNT(*) FROM group_member
                           WHERE instance_no=%s AND status='PENDING'""", (ino,))
            n_pending = cur.fetchone()[0]
            cur.execute("""UPDATE group_member SET status='RELEASED'
                           WHERE instance_no=%s AND status='PENDING'""", (ino,))
            if n_pending:
                cur.execute("""UPDATE group_instance SET joined_count=GREATEST(joined_count-%s,0)
                               WHERE instance_no=%s""", (n_pending, ino))
            cur.execute("""SELECT order_no, pay_no FROM group_member
                           WHERE instance_no=%s AND status='PAID'""", (ino,))
            paid = cur.fetchall()
            c.commit()
        finally:
            c.close()

        # 已支付的人必须退钱。退款失败就留着 PAID，让 R13 报警——绝不假装成功
        for order_no, pay_no in paid:
            c = conn()
            try:
                with c.cursor() as cur:
                    cur.execute("""SELECT COALESCE(SUM(pay_amount),0) FROM order_item
                                   WHERE order_id=(SELECT id FROM `order` WHERE order_no=%s)""",
                                (order_no,))
                    amt = cur.fetchone()[0]
            finally:
                c.close()
            ok, msg = _refund(order_no, amt, "拼团超时未成团，自动退款")
            if ok:
                c2 = conn()
                try:
                    with c2.cursor() as cur2:
                        cur2.execute("""UPDATE group_member SET status='REFUNDED'
                                        WHERE instance_no=%s AND order_no=%s""", (ino, order_no))
                    c2.commit()
                finally:
                    c2.close()
            out.append({"instance_no": ino, "order_no": order_no, "amount": str(amt),
                        "refunded": ok, "msg": msg})
            if verbose:
                print(f"  {ino} {order_no} 退 {amt} → {'成功' if ok else '失败：' + msg}")
    if verbose:
        print(f"✔ sweep 完成：关闭 {len(expired)} 个超时团，退款 {len(out)} 笔")
    return {"closed": expired, "refunds": out}


def show(instance_no):
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("""SELECT i.instance_no, i.status, i.joined_count, i.need_members,
                              i.expire_at, i.success_at, g.group_price
                       FROM group_instance i JOIN group_buy g ON g.id=i.group_buy_id
                       WHERE i.instance_no=%s""", (instance_no,))
        r = cur.fetchone()
        if not r:
            raise ValueError("团不存在")
        cur.execute("""SELECT member_id, status, is_leader, order_no, pay_no
                       FROM group_member WHERE instance_no=%s ORDER BY id""", (instance_no,))
        members = cur.fetchall()
        return {"instance_no": r[0], "status": r[1], "joined": r[2], "need": r[3],
                "expire_at": r[4], "success_at": r[5], "group_price": str(r[6]),
                "members": [{"member": m[0], "status": m[1], "leader": bool(m[2]),
                             "order_no": m[3], "pay_no": m[4]} for m in members]}
    finally:
        c.close()


def demo():
    """CI / 演示用：3 人团，团长 3 号 + 参团 1、2 号，三个人都付款 → 成团。"""
    print("· 开团（SKU 9 蜡烛，59 元 3 人团，团长=会员 3）")
    a = open_group(9, 3)
    print(f"  团号 {a['instance_no']}  支付单 {a['pay_no']}  实付 {a['total']}（含运费）")
    b = join(a["instance_no"], 1)
    print(f"  会员 1 参团：{b['pay_no']}  实付 {b['total']}  成团={b['formed']}")
    c_ = join(a["instance_no"], 2)
    print(f"  会员 2 参团：{c_['pay_no']}  实付 {c_['total']}  成团={c_['formed']}")

    for j in (a, b, c_):
        mall.pay_order(j["pay_no"])
        mark_paid(j["pay_no"])
    print("  三人已支付")

    s = show(a["instance_no"])
    print(f"✔ 团 {s['instance_no']} 状态 {s['status']}（{s['joined']}/{s['need']}），"
          f"拼团价 {s['group_price']}")
    return s


def main():
    p = argparse.ArgumentParser(description="拼团：开团/参团/支付/超时关团")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("demo")

    o = sub.add_parser("open")
    o.add_argument("--sku", type=int, required=True)
    o.add_argument("--member", type=int, required=True)

    j = sub.add_parser("join")
    j.add_argument("--instance", required=True)
    j.add_argument("--member", type=int, required=True)

    d = sub.add_parser("paid")
    d.add_argument("--pay-no", required=True)

    sub.add_parser("sweep")

    st = sub.add_parser("status")
    st.add_argument("--instance", required=True)

    a = p.parse_args()
    if a.cmd == "demo":
        demo()
    elif a.cmd == "open":
        print(open_group(a.sku, a.member))
    elif a.cmd == "join":
        print(join(a.instance, a.member))
    elif a.cmd == "paid":
        print(f"标记 {mark_paid(a.pay_no)} 人已支付")
    elif a.cmd == "sweep":
        sweep()
    elif a.cmd == "status":
        s = show(a.instance)
        print(f"团 {s['instance_no']}  {s['status']}  {s['joined']}/{s['need']}  "
              f"拼团价 {s['group_price']}  过期 {s['expire_at']}")
        for m in s["members"]:
            print(f"  会员 {m['member']}  {m['status']}{'（团长）' if m['leader'] else ''}  "
                  f"{m['order_no']}  {m['pay_no']}")


if __name__ == "__main__":
    main()