#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cloudmall-pm / scripts/reconcile.py
M15 对账单比对：生成模拟渠道账单 → 比对 → 差异归类 → 指派处理动作。

四类差异不是"可能出现的几种情况"，而是**穷举**：
    AMOUNT  金额不符    他说的钱和我不一样
    STATUS  状态不符    他说失败我说成功（钱可能没到，最危险）
    SHORT   我方有他无   我记成功、账单里没有（短款）
    LONG    他有我无     账单里有、我库里没有（长款/漏单）

用法：
    python3 scripts/reconcile.py gen   --batch B1 --inject   # 造账单（注入四类差异）
    python3 scripts/reconcile.py check --batch B1            # 比对，产出差异
    python3 scripts/reconcile.py handle --batch B1           # 按规则指派处理动作
    python3 scripts/reconcile.py report --batch B1           # 四类统计
    python3 scripts/reconcile.py demo                        # 三件事一次跑完

为什么"只比对不处理"是错的：
    每天生成 30 条红字、没人认领，两周后整个对账模块就没人看了。
    差异表里 handle_action 默认 NONE，R19 会把 NONE 当成违规 —— 结构上不允许"挂着不管"。
"""
import argparse
import os
import random
import string
import sys
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import mall      # noqa: E402

PAID_STATUS = ("PAID", "REFUNDED", "PARTIAL_REFUND")


def conn():
    return mall.conn()


def _no(prefix):
    return prefix + datetime.now().strftime("%y%m%d%H%M%S") + "".join(random.choices(string.digits, k=3))


def _d(x):
    return Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


# ------------------------------------------------------------
# 1. 生成模拟渠道账单（默认干净，--inject 注入四类差异）
# ------------------------------------------------------------

def gen(batch_no, channel_no="CH-MOCK", inject=False):
    c = conn()
    try:
        cur = c.cursor()
        # 我方"支付尝试"清单：账单本来就该覆盖尝试（含失败），不只是成功
        cur.execute("""SELECT pay_no, total_amount, status, created_at
                       FROM payment_order ORDER BY id""")
        rows = cur.fetchall()
        if not rows:
            raise SystemExit("没有支付单可对账（先跑 ci_flow）")

        bill = []
        for pay_no, amt, st, ts in rows:
            bill.append({"trade": pay_no, "pay_no": pay_no, "amount": _d(amt),
                         "status": st, "ts": ts})

        note = []
        if inject:
            paid_idx = [i for i, b in enumerate(bill) if b["status"] in PAID_STATUS]
            # ① 金额不符：渠道多写了 1.00（手续费/汇率/四舍五入差异的经典形态）
            if len(paid_idx) >= 1:
                i = paid_idx[0]
                bill[i]["amount"] = _d(bill[i]["amount"] + Decimal("1.00"))
                note.append(f"① 金额不符：{bill[i]['trade']} 渠道 +1.00")
            # ② 状态不符：渠道说失败、我说成功
            if len(paid_idx) >= 2:
                i = paid_idx[1]
                bill[i]["status"] = "FAILED"
                note.append(f"② 状态不符：{bill[i]['trade']} 渠道 FAILED / 我方 PAID")
            # ③ 短款：我方有、账单漏了整行
            if len(paid_idx) >= 3:
                i = paid_idx[2]
                short = bill.pop(i)
                note.append(f"③ 短款：{short['trade']} 账单里没有（我方 {short['amount']}）")
            # ④ 长款：账单里多一笔我们库里没有的
            bill.append({"trade": "MOCK-EXTRA-0001", "pay_no": None,
                         "amount": Decimal("88.88"), "status": "PAID",
                         "ts": datetime.now()})
            note.append("④ 长款：MOCK-EXTRA-0001 渠道 88.88，我方无此单")

        total = sum((b["amount"] for b in bill), Decimal("0.00"))
        cur.execute("DELETE FROM recon_diff WHERE batch_no=%s", (batch_no,))
        cur.execute("DELETE FROM recon_bill_row WHERE batch_no=%s", (batch_no,))
        cur.execute("DELETE FROM recon_batch WHERE batch_no=%s", (batch_no,))
        cur.execute("""INSERT INTO recon_batch (batch_no, channel_no, bill_date, total_amount, row_count, status)
                       VALUES (%s,%s,CURDATE(),%s,%s,'LOADED')""",
                    (batch_no, channel_no, _d(total), len(bill)))
        for b in bill:
            cur.execute("""INSERT INTO recon_bill_row
                           (batch_no, channel_trade_no, our_pay_no, amount, channel_status, trade_time)
                           VALUES (%s,%s,%s,%s,%s,%s)""",
                        (batch_no, b["trade"], b["pay_no"], b["amount"], b["status"], b["ts"]))
        c.commit()
    finally:
        c.close()

    print(f"✔ 账单 {batch_no}：{len(bill)} 行，总额 {_d(total)}（渠道 {channel_no}）")
    for n in note:
        print(f"  {n}")
    return {"batch_no": batch_no, "rows": len(bill), "total": str(_d(total)), "injected": note}


# ------------------------------------------------------------
# 2. 比对：把"四类"落成具体行
# ------------------------------------------------------------

def check(batch_no):
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("SELECT channel_no FROM recon_batch WHERE batch_no=%s", (batch_no,))
        if not cur.fetchone():
            raise SystemExit(f"批次 {batch_no} 不存在")

        cur.execute("""SELECT id, channel_trade_no, our_pay_no, amount, channel_status
                       FROM recon_bill_row WHERE batch_no=%s ORDER BY id""", (batch_no,))
        bill = cur.fetchall()

        cur.execute("DELETE FROM recon_diff WHERE batch_no=%s", (batch_no,))
        counts = {"AMOUNT": 0, "STATUS": 0, "SHORT": 0, "LONG": 0}

        seen = set()
        for rid, trade, pay_no, amt, ch_st in bill:
            amt = _d(amt)
            if not pay_no:
                # 长款：账单有，我方无
                cur.execute("""UPDATE recon_bill_row SET our_amount=0, match_result='LONG' WHERE id=%s""",
                            (rid,))
                cur.execute("""INSERT INTO recon_diff
                               (batch_no, diff_type, channel_trade_no, pay_no, channel_amount,
                                our_amount, diff_amount, note)
                               VALUES (%s,'LONG',%s,NULL,%s,0,%s,%s)""",
                            (batch_no, trade, amt, amt, "账单有、我方无：需确认是我方漏单还是渠道脏数据"))
                counts["LONG"] += 1
                continue

            cur.execute("SELECT total_amount, status FROM payment_order WHERE pay_no=%s", (pay_no,))
            row = cur.fetchone()
            if not row:
                cur.execute("""UPDATE recon_bill_row SET our_amount=0, match_result='LONG' WHERE id=%s""",
                            (rid,))
                cur.execute("""INSERT INTO recon_diff
                               (batch_no, diff_type, channel_trade_no, pay_no, channel_amount,
                                our_amount, diff_amount, note)
                               VALUES (%s,'LONG',%s,%s,%s,0,%s,%s)""",
                            (batch_no, trade, pay_no, amt, amt, "账单指向我方不存在的支付单"))
                counts["LONG"] += 1
                continue

            our_amt, our_st = _d(row[0]), row[1]
            seen.add(pay_no)
            diffs = []
            if abs(amt - our_amt) > Decimal("0.005"):
                diffs.append(("AMOUNT", amt - our_amt,
                              f"金额不符：渠道 {amt} / 我方 {our_amt}"))
            if ch_st.upper() != our_st.upper():
                diffs.append(("STATUS", Decimal("0.00"),
                              f"状态不符：渠道 {ch_st} / 我方 {our_st}"))
            cur.execute("""UPDATE recon_bill_row SET our_amount=%s, our_status=%s, match_result=%s
                           WHERE id=%s""",
                        (our_amt, our_st, diffs[0][0] if diffs else "MATCH", rid))
            for dtype, delta, note in diffs:
                cur.execute("""INSERT INTO recon_diff
                               (batch_no, diff_type, channel_trade_no, pay_no, channel_amount,
                                our_amount, diff_amount, note)
                               VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                            (batch_no, dtype, trade, pay_no, amt, our_amt, _d(delta), note))
                counts[dtype] += 1

        # 短款：我方在账单覆盖范围内有、账单里没有
        cur.execute("""SELECT pay_no, total_amount, status FROM payment_order
                       WHERE status IN ('PAID','REFUNDED','PARTIAL_REFUND')""")
        for pay_no, amt, st in cur.fetchall():
            if pay_no in seen:
                continue
            amt = _d(amt)
            cur.execute("""INSERT INTO recon_diff
                           (batch_no, diff_type, channel_trade_no, pay_no, channel_amount,
                            our_amount, diff_amount, note)
                           VALUES (%s,'SHORT',NULL,%s,0,%s,%s,%s)""",
                        (batch_no, pay_no, amt, -amt,
                         "我方有、账单无：渠道漏记或我们多发了一笔成功（先别放行发货）"))
            counts["SHORT"] += 1

        cur.execute("UPDATE recon_batch SET status='CHECKED' WHERE batch_no=%s", (batch_no,))
        c.commit()
    finally:
        c.close()

    print(f"✔ 比对完成 {batch_no}：金额不符 {counts['AMOUNT']} / 状态不符 {counts['STATUS']} / "
          f"短款 {counts['SHORT']} / 长款 {counts['LONG']}")
    return counts


# ------------------------------------------------------------
# 3. 指派处理动作（四类差异 → 四种动作，规则写死）
# ------------------------------------------------------------

RULES = {
    "AMOUNT": ("ALERT", "挂账待查：先按我方金额入账，差额进「待查差异」科目，不冲收入"),
    "STATUS": ("HOLD", "冻结发货：状态不一致期间不允许履约，等渠道补回调或人工核"),
    "SHORT":  ("ALERT", "预警 + 暂缓结算：我方记成功但渠道没有，最可能是渠道掉单"),
    "LONG":   ("POST_FIX", "补单/退款二选一：先确认渠道是否真的收了这笔钱，再决定补还是退"),
}


def handle(batch_no):
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("""SELECT diff_type, COUNT(*) FROM recon_diff
                       WHERE batch_no=%s AND handle_action='NONE' GROUP BY diff_type""", (batch_no,))
        pending = cur.fetchall()
        if not pending:
            print(f"· 批次 {batch_no} 没有待处理差异")
            return {}
        out = {}
        for dtype, n in pending:
            action, note = RULES[dtype]
            cur.execute("""UPDATE recon_diff
                           SET handle_action=%s, status='HANDLED', handled_at=NOW(),
                               note=CONCAT(COALESCE(note,''), ' → ', %s)
                           WHERE batch_no=%s AND diff_type=%s AND handle_action='NONE'""",
                        (action, note, batch_no, dtype))
            out[dtype] = {"action": action, "count": n}
            print(f"  {dtype:6s} × {n} → {action}（{note[:28]}…）")
        c.commit()
    finally:
        c.close()
    print(f"✔ 处理动作已指派：{sum(v['count'] for v in out.values())} 条")
    return out


# ------------------------------------------------------------
# 4. 报表
# ------------------------------------------------------------

def report(batch_no):
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("""SELECT b.batch_no, b.channel_no, b.bill_date, b.total_amount, b.row_count
                       FROM recon_batch b WHERE b.batch_no=%s""", (batch_no,))
        head = cur.fetchone()
        if not head:
            raise SystemExit(f"批次 {batch_no} 不存在")
        cur.execute("""SELECT diff_type, COUNT(*), COALESCE(SUM(diff_amount),0),
                              GROUP_CONCAT(DISTINCT handle_action)
                       FROM recon_diff WHERE batch_no=%s GROUP BY diff_type
                       ORDER BY FIELD(diff_type,'AMOUNT','STATUS','SHORT','LONG')""", (batch_no,))
        rows = cur.fetchall()
    finally:
        c.close()

    print(f"\n批次 {head[0]}  渠道 {head[1]}  账期 {head[2]}  账单 {head[3]}（{head[4]} 行）")
    print("-" * 66)
    print(f"{'类型':8s}{'笔数':>6s}{'差额合计':>14s}   动作")
    for t, n, amt, acts in rows:
        print(f"{t:8s}{n:>6d}{str(amt):>14s}   {acts}")
    print("-" * 66)
    print("读法：差额为正=渠道比我们多；为负=渠道比我们少。金额不符与状态不符要分开看，\n"
          "      因为它们对应两种完全不同的处置：一个是钱多钱少，一个是钱有没有到。")
    return rows


def demo():
    b = _no("B")
    gen(b, inject=True)
    check(b)
    handle(b)
    report(b)
    print(f"✔ 对账链路跑通：批次 {b}")
    return b


def main():
    p = argparse.ArgumentParser(description="对账单比对：生成/比对/处理/报表")
    sub = p.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("gen")
    g.add_argument("--batch", required=True)
    g.add_argument("--channel", default="CH-MOCK")
    g.add_argument("--inject", action="store_true")

    for name in ("check", "handle", "report"):
        s = sub.add_parser(name)
        s.add_argument("--batch", required=True)

    sub.add_parser("demo")

    a = p.parse_args()
    if a.cmd == "gen":
        gen(a.batch, a.channel, a.inject)
    elif a.cmd == "check":
        check(a.batch)
    elif a.cmd == "handle":
        handle(a.batch)
    elif a.cmd == "report":
        report(a.batch)
    elif a.cmd == "demo":
        demo()


if __name__ == "__main__":
    main()