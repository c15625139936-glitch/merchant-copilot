#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cloudmall-pm / scripts/paygate.py
M16 下半场：支付协议仿真（mock 渠道网关 + 回调验签 + 幂等入账）。

没有商户号，发不出真请求；但**协议本身可以跑得一模一样**：
    待签名串（字段排序 + 剔除空值与 sign）→ HMAC-SHA256 → 下发
    回调：验签 → 时间窗 → 金额核对 → 幂等入账

四个必讲的知识点，都在 demo 里各演一遍：
    ① 验签失败 = 报文不是渠道发的（伪造）        → BAD_SIGN，绝不入账
    ② 验签通过 ≠ 金额对（渠道自己发错也可能）     → AMOUNT_MISMATCH，绝不入账
    ③ 报文超时 = 可能是重放攻击                   → EXPIRED
    ④ 同一笔单的第二次通知 = 正常现象（渠道重发） → DUPLICATE/no-op，不是错误

幂等的锚点是 **pay_no（我方订单号）**，不是 notify_no：
渠道重发时可能换个报文号，但它描述的一定是同一笔单。这一点搞反，就会"重发一次入账一次"。

用法：
    python3 scripts/paygate.py create --pay-no P...
    python3 scripts/paygate.py notify --pay-no P... [--amount 88.00] [--bad-sign] [--replay]
    python3 scripts/paygate.py demo
"""
import argparse
import hashlib
import hmac
import json
import os
import random
import string
import sys
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import mall      # noqa: E402

SECRET_FILE = os.path.join(os.path.dirname(HERE), "secrets", "paygate.key")  # 落在已被 .gitignore 挡住的 secrets/
WINDOW_SEC = 300


# ------------------------------------------------------------
# 密钥与签名
# ------------------------------------------------------------

def secret():
    """密钥只存本地文件，且放在 secrets/ 目录（根 .gitignore 已挡 secrets/ 与 *.key）。"""
    os.makedirs(os.path.dirname(SECRET_FILE), exist_ok=True)
    if os.path.exists(SECRET_FILE):
        return open(SECRET_FILE).read().strip()
    s = "".join(random.choices(string.hexdigits.lower(), k=40))
    with open(SECRET_FILE, "w") as f:
        f.write(s + "\n")
    os.chmod(SECRET_FILE, 0o600)
    return s


def string_to_sign(params):
    """待签名串：只取非空字段、排除 sign、按 key 字典序、k=v 用 & 连接。

    为什么必须"排序 + 剔除空值"：签名是双方各自算一遍再比。
    只要有一边把空字符串算进去、或顺序不同，就会一直验不过，
    而线上排查这种问题只能靠一行行 diff 报文——所以协议要写死。
    """
    items = sorted((k, str(v)) for k, v in params.items()
                   if k != "sign" and v not in (None, ""))
    return "&".join(f"{k}={v}" for k, v in items)


def sign(params):
    return hmac.new(secret().encode(), string_to_sign(params).encode(),
                    hashlib.sha256).hexdigest()


def verify(params):
    return hmac.compare_digest(sign(params), str(params.get("sign", "")))


# ------------------------------------------------------------
# 模拟渠道：下单 + 发通知
# ------------------------------------------------------------

def create(pay_no):
    """渠道侧"下单"：返回渠道交易号（真实场景是调 /v3/pay/transactions/jsapi）。"""
    return {"channel_trade_no": "CT" + pay_no}


def build_notify(pay_no, amount=None, notify_no=None, ts=None):
    c = mall.conn()
    try:
        with c.cursor() as cur:
            cur.execute("SELECT total_amount FROM payment_order WHERE pay_no=%s", (pay_no,))
            row = cur.fetchone()
            if not row:
                raise SystemExit(f"支付单 {pay_no} 不存在")
            real = Decimal(str(row[0]))
    finally:
        c.close()
    amt = Decimal(str(amount)) if amount is not None else real
    p = {
        "notify_no": notify_no or ("N" + datetime.now().strftime("%y%m%d%H%M%S") + "".join(random.choices(string.digits, k=4))),
        "channel_trade_no": "CT" + pay_no,
        "pay_no": pay_no,
        "amount": f"{amt:.2f}",
        "nonce": "".join(random.choices(string.ascii_lowercase + string.digits, k=16)),
        "ts": (ts or datetime.now()).strftime("%Y-%m-%d %H:%M:%S"),
    }
    p["sign"] = sign(p)
    return p


# ------------------------------------------------------------
# 我方：收报文 → 验签 → 时间窗 → 金额 → 幂等入账
# ------------------------------------------------------------

def recv(p, bad_sign=False, force_handled=False):
    c = mall.conn()
    try:
        cur = c.cursor()
        sign_ok = False if bad_sign else verify(p)

        # ① 重放/重复：同一 notify_no 已收过
        cur.execute("SELECT COUNT(*) FROM pay_notify WHERE notify_no=%s", (p["notify_no"],))
        dup = cur.fetchone()[0] > 0

        # ② 时间窗
        try:
            ts = datetime.strptime(p["ts"], "%Y-%m-%d %H:%M:%S")
        except Exception:
            ts = datetime.now()
        expired = (datetime.now() - ts).total_seconds() > WINDOW_SEC

        # ③ 金额核对（验签通过之后才轮到它）
        cur.execute("SELECT total_amount, status FROM payment_order WHERE pay_no=%s", (p["pay_no"],))
        row = cur.fetchone()
        if not row:
            raise SystemExit(f"回调指向不存在的支付单 {p['pay_no']}")
        real, pay_status = Decimal(str(row[0])), row[1]
        amt = Decimal(str(p["amount"]))

        if not sign_ok:
            result, note = "BAD_SIGN", "验签失败：报文不是渠道发的（或密钥不对）"
        elif expired:
            result, note = "EXPIRED", f"报文时间戳超出 {WINDOW_SEC}s 窗口，按重放处理"
        elif abs(amt - real) > Decimal("0.005"):
            result, note = "AMOUNT_MISMATCH", f"验签通过但金额不符：报文 {amt} / 本地 {real}"
        elif dup:
            result, note = "DUPLICATE", "同一报文号重复通知（渠道重发），幂等丢弃"
        else:
            result, note = "OK", "验签通过、金额一致"

        cur.execute("""INSERT INTO pay_notify
                       (notify_no, channel_trade_no, pay_no, amount, sign, nonce,
                        notify_ts, verify_result, handled, note)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,0,%s)""",
                    (p["notify_no"], p["channel_trade_no"], p["pay_no"], amt,
                     p["sign"], p["nonce"], ts, result, note))
        c.commit()
        rid = cur.lastrowid
    finally:
        c.close()

    handled = False
    if result == "OK":
        # 先落库再入账：入账失败时，库里会留下一条 OK/handled=0 的报文，
        # 这正是 R28 要抓的"验签过了却没入账"——比悄悄吞掉强一万倍。
        if pay_status == "INIT":
            mall.pay_order(p["pay_no"])
            c2 = mall.conn()
            try:
                with c2.cursor() as cur2:
                    cur2.execute("UPDATE pay_notify SET handled=1 WHERE id=%s", (rid,))
                c2.commit()
            finally:
                c2.close()
            handled = True
        else:
            result = "DUPLICATE"
            note = f"同一笔单已处于 {pay_status}，重复通知不再入账"
            c2 = mall.conn()
            try:
                with c2.cursor() as cur2:
                    cur2.execute("UPDATE pay_notify SET verify_result='DUPLICATE', note=%s WHERE id=%s",
                                 (note, rid))
                c2.commit()
            finally:
                c2.close()
    return {"notify_no": p["notify_no"], "pay_no": p["pay_no"], "result": result,
            "handled": handled, "note": note, "row_id": rid}


def demo():
    print("· 造一条待支付的单：帆布包 1 件（79.00 + 运费 8.00）会员 2")
    o = mall.place_order("1:1", 2, 0, idem=True)
    pay_no, total = o["pay_no"], o["total"]
    print(f"  支付单 {pay_no}，应付 {total}，状态 INIT")

    print("\n① 正常通知：验签通过 + 金额一致 → 入账")
    n1 = build_notify(pay_no)
    r1 = recv(n1)
    print(f"   {r1['result']}  handled={r1['handled']}  {r1['note']}")

    print("\n② 伪造签名：报文被改过（签名对不上）→ 拒绝入账")
    n2 = build_notify(pay_no)      # 先按真实金额签好
    n2["amount"] = "0.01"          # 再把金额改掉、不重签 = 伪造（签名对不上了）
    r2 = recv(n2)
    print(f"   {r2['result']}  handled={r2['handled']}  {r2['note']}")

    print("\n③ 渠道自己签错金额：验签通过，但金额与本地不符 → 拒绝入账")
    n3 = build_notify(pay_no, amount=str(Decimal(total) + Decimal("1.00")))
    r3 = recv(n3)
    print(f"   {r3['result']}  handled={r3['handled']}  {r3['note']}")

    print("\n④ 重放同一条通知：报文号相同 → 幂等丢弃")
    r4 = recv(n1)
    print(f"   {r4['result']}  handled={r4['handled']}  {r4['note']}")

    c = mall.conn()
    try:
        with c.cursor() as cur:
            cur.execute("SELECT status FROM payment_order WHERE pay_no=%s", (pay_no,))
            st = cur.fetchone()[0]
    finally:
        c.close()
    print(f"\n✔ 支付协议链路：支付单 {pay_no} 终态 {st}（只有 ① 真的入了账）")
    return {"pay_no": pay_no, "total": total, "status": st,
            "results": [r1["result"], r2["result"], r3["result"], r4["result"]]}


def main():
    p = argparse.ArgumentParser(description="支付协议仿真：签名/验签/回调/幂等")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("create")
    a.add_argument("--pay-no", required=True)

    b = sub.add_parser("notify")
    b.add_argument("--pay-no", required=True)
    b.add_argument("--amount")
    b.add_argument("--bad-sign", action="store_true")
    b.add_argument("--replay", action="store_true")
    b.add_argument("--notify-no")

    c1 = sub.add_parser("sign")
    c1.add_argument("--pay-no", required=True)

    sub.add_parser("demo")

    args = p.parse_args()
    if args.cmd == "create":
        print(create(args.pay_no))
    elif args.cmd == "notify":
        if args.replay:
            # 找一个已存在的报文号重放
            c = mall.conn()
            try:
                with c.cursor() as cur:
                    cur.execute("SELECT notify_no FROM pay_notify WHERE pay_no=%s ORDER BY id LIMIT 1",
                                (args.pay_no,))
                    row = cur.fetchone()
            finally:
                c.close()
            if not row:
                raise SystemExit("没有可重放的报文")
            n = build_notify(args.pay_no, args.amount, notify_no=row[0])
        else:
            n = build_notify(args.pay_no, args.amount, notify_no=args.notify_no)
        print(json.dumps(recv(n, bad_sign=args.bad_sign), ensure_ascii=False))
    elif args.cmd == "sign":
        n = build_notify(args.pay_no)
        print(json.dumps(n, ensure_ascii=False, indent=1))
    elif args.cmd == "demo":
        demo()


if __name__ == "__main__":
    main()