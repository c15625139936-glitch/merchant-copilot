#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cloudmall-pm / scripts/mall.py
云Mall 对标商城 · 命令行演示器

它把课件第三章「平台电商」的四个动作做成能跑的东西：
    合单支付（一笔钱）→ 自动拆单（商家维度子订单）→ 商家发货履约 → 对账结算抽佣
品牌版只是 split_type=SINGLE 的特例（不拆单、无平台补贴）。

子命令：
    init      建库 + 建表 + 灌种子数据
    catalog   看货：商品 / SKU / 在售促销
    quote     试算：不落库，只算优惠与实付（结算页口径）
    order     下单：生成支付单 + 按商家拆单 + 锁库存
    pay       支付：写资金冻结（FREEZE）
    ship      发货：写发货单 + 状态流转
    confirm   确认收货：解冻 + 平台佣金 + 会员积分
    refund    售后退款：退款 + 库存回补 + 资金流水
    dash      七张看板取数
    check     七条质量红线校验
    demo      一键跑通品牌版 + 平台版两条链路

用法示例：
    python3 scripts/mall.py init
    python3 scripts/mall.py quote  --items 8:1,5:2,3:1 --member 1 --points 500
    python3 scripts/mall.py order  --items 8:1,5:2,3:1 --member 1 --points 500
"""
import argparse
import json
import os
import random
import string
import subprocess
import sys
from datetime import datetime
from decimal import Decimal

import pymysql

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from promo_engine import money, quote  # noqa: E402

DB = dict(
    host=os.getenv("CM_HOST", "127.0.0.1"),
    port=int(os.getenv("CM_PORT", "3306")),
    user=os.getenv("CM_USER", "root"),
    password=os.getenv("CM_PASS", ""),
    database=os.getenv("CM_DB", "cloudmall"),
    charset="utf8mb4",
    autocommit=False,
)


def conn():
    c = pymysql.connect(**DB)
    if hasattr(c, "set_character_set"):
        c.set_character_set("utf8mb4")      # pymysql >= 1.1
    else:
        c.set_charset("utf8mb4")           # 老版本兜底
    return c


def no(prefix):
    # 时间戳只到秒，同一秒内连开 3 单就会撞号（CI 真的撞过一次：
    # Duplicate entry 'O...' for key 'uk_order_no'）。3 位随机只有 1000 种，
    # 3 单同秒就有约 0.3% 概率重码——跑 300 次 CI 必然失败一次。
    # 改成 6 位随机（百万分之一），唯一索引仍作为最后一道兜底：
    # 单号可以靠概率生成，但不能靠概率保证唯一。
    return prefix + datetime.now().strftime("%y%m%d%H%M%S") + "".join(random.choices(string.digits, k=6))


# ============================================================
# 取数
# ============================================================
def load_cart(cur, spec):
    """'8:1,5:2' → [{sku_id,merchant_id,qty,unit_price}]"""
    lines = []
    for part in spec.split(","):
        sku_id, qty = part.split(":")
        cur.execute("""SELECT s.id, s.price, p.merchant_id, p.title, s.spec, p.limit_per_user
                       FROM sku s JOIN product p ON p.id = s.product_id
                       WHERE s.id = %s AND p.status = 'ON_SALE'""", (int(sku_id),))
        r = cur.fetchone()
        if not r:
            raise SystemExit(f"SKU {sku_id} 不存在或非在售")
        if r[5] and int(qty) > r[5]:
            raise SystemExit(f"SKU {sku_id} 限购 {r[5]} 件，本次 {qty} 件")
        lines.append({"sku_id": r[0], "unit_price": Decimal(str(r[1])),
                      "merchant_id": r[2], "qty": int(qty), "title": r[3]})
    return lines


def load_promos(cur):
    cur.execute("""SELECT id, merchant_id, type, rule_json, scope_json, priority, exclusive_group, stackable
                   FROM promotion
                   WHERE status='ONLINE' AND NOW() BETWEEN start_at AND end_at""")
    out = []
    for r in cur.fetchall():
        out.append({"id": r[0], "merchant_id": r[1], "type": r[2],
                    "rule": json.loads(r[3]), "scope": json.loads(r[4]) if r[4] else {},
                    "priority": r[5], "exclusive_group": r[6], "stackable": r[7]})
    return out


def member_state(cur, mid):
    cur.execute("SELECT id, nickname, points FROM `member` WHERE id=%s", (mid,))
    return cur.fetchone()


def usable_coupon(cur, mid, threshold_check=None):
    cur.execute("""SELECT id, template_id FROM user_coupon
                   WHERE member_id=%s AND status='UNUSED' AND expire_at > NOW()
                   ORDER BY id LIMIT 1""", (mid,))
    r = cur.fetchone()
    if not r:
        return None
    cur.execute("SELECT amount, threshold FROM coupon_template WHERE id=%s", (r[1],))
    t = cur.fetchone()
    return {"id": r[0], "amount": t[0], "threshold": t[1]}


# ============================================================
# 子命令
# ============================================================
def cmd_init(args):
    for f in ("01-schema.sql", "02-seed.sql", "08-events.sql",
              "10-idempotency.sql", "11-groupbuy.sql",
              "12-cps.sql", "13-reconcile.sql",
              "14-mch-apply.sql", "15-paygate.sql", "16-after-sale.sql", "17-after-sale-branches.sql",
              "18-event-open.sql", "19-board-snapshot.sql", "20-stock-flow.sql"):
        _run_sql_file(f, strict=True)
        print(f"✔ {f}")
    print("数据库 cloudmall 就绪")


def cmd_catalog(args):
    c = conn()
    with c.cursor() as cur:
        cur.execute("""SELECT p.title, s.id, s.price, s.stock, m.name, s.spec
                       FROM sku s JOIN product p ON p.id=s.product_id
                       JOIN merchant m ON m.id=p.merchant_id
                       WHERE p.status='ON_SALE' ORDER BY p.merchant_id, s.id""")
        print(f"{'SKU':>4}  {'商品':<20}{'价格':>9}{'库存':>7}  商家")
        for t, sid, price, stock, mname, spec in cur.fetchall():
            spec_txt = ""
            if spec:
                try:
                    spec_txt = " " + " / ".join(str(v) for v in json.loads(spec).values())
                except Exception:
                    spec_txt = ""
            print(f"{sid:>4}  {t + spec_txt:<24}{float(price):>9.2f}{stock:>7}  {mname}")
        print("\n在售促销：")
        cur.execute("""SELECT x.id, COALESCE(m.name,'平台'), x.type, x.name, x.rule_json,
                              x.priority, x.exclusive_group, x.stackable
                       FROM promotion x
                       LEFT JOIN merchant m ON m.id = x.merchant_id
                       WHERE x.status='ONLINE' AND NOW() BETWEEN x.start_at AND x.end_at
                       ORDER BY x.priority DESC""")
        for pid, mname, typ, name, rule, pri, grp, st in cur.fetchall():
            print(f"  #{pid} [{mname}] {typ:<14} {name:<26} 规则 {rule}  优先级 {pri} "
                  f"互斥组 {grp} {'可叠加' if st else '独占'}")
    c.close()


def cmd_quote(args):
    c = conn()
    with c.cursor() as cur:
        cart = load_cart(cur, args.items)
        promos = load_promos(cur)
        m = member_state(cur, args.member)
        cp = usable_coupon(cur, args.member)
        r = quote(cart, promos, coupon=cp, points_available=m[2], use_points=args.points)
    print(f"会员 {m[1]}（积分 {m[2]}）")
    for s in r["shops"]:
        print(f"  商家 {s['merchant_id']}: 商品 {s['goods_amount']}  优惠 {s['promo_amount']}  净额 {s['net']}")
        for l in s["lines"]:
            print(f"    - {l['title']} x{l['qty']}  {l['amount']}  单品优惠 {l['item_discount']}  分摊 {l['alloc']}")
    if r["platform_promo_id"]:
        print(f"  平台满减 #{r['platform_promo_id']}：{r['platform_amount']}，"
              f"按商家分摊 {[(k, str(v)) for k, v in r['platform_by_merchant'].items()]}")
    print(f"  券抵扣 {r['coupon_amount']}   积分抵扣 {r['points_amount']}（{r['points_used']} 分）")
    print(f"  ── 应付合计 {r['total']}")
    c.close()


# 售后状态机（M19 起，M20 按类型分叉）：只有这里列出来的迁移允许发生，R35 会扫 after_sale_log 对账。
# 代码和断言写两份白名单是刻意的——代码说"只能这样走"，断言说"你确实只这样走了"。
#
# 为什么要按 type 分叉：M19 的白名单只看 from/to，于是"换货单走到 REFUNDING"也全绿。
# 换货不产生资金流水，一旦进了 REFUNDING 就会写一条 REFUND——账上凭空多一笔退款。
# 白名单不看业务类型，等于允许了错的行为。
AS_TRANSITIONS = {
    "REFUND_ONLY": {                       # 仅退款：不退货，审核通过直接退钱
        "APPLY":     ("AUDITING", "CLOSED"),
        "AUDITING":  ("APPROVED", "REJECTED"),
        "APPROVED":  ("REFUNDING",),
        "REFUNDING": ("DONE", "CLOSED"),
        "REJECTED":  (), "DONE": (), "CLOSED": (),
    },
    "RETURN_REFUND": {                     # 退货退款：多一段"等买家寄回"
        "APPLY":     ("AUDITING", "CLOSED"),
        "AUDITING":  ("APPROVED", "REJECTED"),
        "APPROVED":  ("RETURNING",),
        "RETURNING": ("REFUNDING", "CLOSED"),
        "REFUNDING": ("DONE", "CLOSED"),
        "REJECTED":  (), "DONE": (), "CLOSED": (),
    },
    "EXCHANGE": {                          # 换货：到 RETURNING 之后再发出，然后直接 DONE
        "APPLY":     ("AUDITING", "CLOSED"),
        "AUDITING":  ("APPROVED", "REJECTED"),
        "APPROVED":  ("RETURNING",),
        "RETURNING": ("DONE", "CLOSED"),   # 注意：没有 REFUNDING 这一站
        "REJECTED":  (), "DONE": (), "CLOSED": (),
    },
}


def _as_move(cur, as_id, as_type, frm, to, operator, reason=None):
    """推进售后状态：先查该类型自己的白名单，再改状态、写日志。越权就整单回滚。"""
    table = AS_TRANSITIONS.get(as_type)
    if table is None:
        raise SystemExit(f"未知售后类型 {as_type}")
    if to not in table.get(frm, ()):
        raise SystemExit(f"{as_type} 不允许 {frm} → {to}（该类型的白名单里没有这条）")
    cur.execute("UPDATE after_sale SET status=%s WHERE id=%s AND status=%s", (to, as_id, frm))
    if cur.rowcount == 0:
        # 乐观锁：别人先改了状态，这次就该失败（不是静默覆盖）
        raise SystemExit(f"售后 {as_id} 当前状态不是 {frm}，迁移失败")
    cur.execute("""INSERT INTO after_sale_log (after_sale_id, from_status, to_status, operator, reason)
                   VALUES (%s,%s,%s,%s,%s)""", (as_id, frm, to, operator, reason))
    return to


def _track_biz(event_type, biz_no, session_id=None, member_id=None, sku_id=None,
               page=None, source=None, props=None):
    """业务侧打点：**业务动作真的发生了**才写这一条（M17）。

    三条规矩，都是被 M11 的漏斗打回来才定下的：
      1. 事件号由业务单号派生（EV-PAY-SUCCESS-<pay_no>）→ INSERT IGNORE 天然幂等。
         重跑一遍 CI 不会把漏斗灌成两倍，这是"可重放"的前提。
      2. 会话必须由调用方（前端）给；没给就退化成 S-BIZ-<pay_no>。
         退化会话在漏斗里是孤立的（没有 page_view）—— 这是**刻意的**：
         让"这条链路没有前端埋点"变成看得见的缺口，而不是假装它完整。
      3. 埋点不许反向影响交易：异常在这里吞掉、只打印。
         但吞掉不等于没事——R29 会盯"付了钱却没有 pay_success"的支付单。
    """
    if os.getenv("CM_TRACK", "1") == "0":
        return None
    event_no = "EV-%s-%s" % (event_type.upper(), biz_no)
    sess = session_id or ("S-BIZ-" + biz_no)
    # channel_kind 标记"这条事件是谁写的"：SERVER=后端业务代码，CLIENT=前端上报。
    # 归因到 unknown 的成交必须能说清是哪一类（R37），否则"没有来源"就只是个黑洞。
    props = dict(props or {})
    props.setdefault("channel_kind", "SERVER")
    # M21：link_kind 标记"这条事件有没有追到一个真实的浏览会话"。
    #   CLIENT       = 会话由前端给（S<...>），能接回"逛→加购→下单"那条链
    #   BIZ_FALLBACK = 后端兜底的 S-BIZ-<单号>，孤立会话，没有落地页
    # 这三个字是 B26 的口径来源：金额按它一堆一堆分开，"这钱能不能追到人"才有答案。
    props.setdefault("link_kind", "BIZ_FALLBACK" if sess.startswith("S-BIZ-") else "CLIENT")
    try:
        c = conn()
        try:
            with c.cursor() as cur:
                cur.execute("""INSERT IGNORE INTO event_log
                    (event_no, session_id, member_id, event_type, page, sku_id, biz_no, source, device, ts, props)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'pc',NOW(),%s)""",
                    (event_no, sess, member_id, event_type, page, sku_id, biz_no, source,
                     json.dumps(props, ensure_ascii=False)))
            c.commit()
        finally:
            c.close()
    except Exception as e:
        print("⚠ 埋点写入失败（不影响交易）：%s %s: %s" % (event_type, biz_no, e))
    return sess


def _flow(cur, sku_id, biz_type, qty, ref_no=None, note=None):
    """M26：写一条库存流水。**只在这个函数里动 stock_flow**，别处不要手写 INSERT。

    delta 带符号是刻意的：守恒式就是 `SUM(delta) = sku.stock`，
    不需要在断言里写一排 CASE WHEN biz_type=... —— 判据越短，越不容易写错。
    """
    sign = -1 if biz_type == "SOLD" else 1
    cur.execute("""INSERT INTO stock_flow (sku_id, biz_type, qty, delta, ref_no, note)
                   VALUES (%s,%s,%s,%s,%s,%s)""",
                (sku_id, biz_type, int(qty), sign * int(qty), ref_no, note))


def place_order(items, member, points=0, idem=False, request_id=None,
                session_id=None, source=None):
    """下单核心：CLI 与 HTTP API 共用，返回 dict（不打印）。

    为什么把"算价"和"记账"放在这里而不是 API 层：
      前端能改的东西只有三样——商品、数量、会员。**价格永远从库里读**，
      前端传什么 price 字段都不看。改价这件事在架构上就不该有入口。

    幂等（request_id）：
      命中 order_request 就直接返回上次的响应，一行都不重算、不重扣库存。
      这就是"连点两次不出两单"的实现位置——不是靠前端禁用按钮。
    """
    c = conn()
    try:
        cur = c.cursor()
        if request_id:
            cur.execute("SELECT response_json FROM order_request WHERE request_id=%s", (request_id,))
            hit = cur.fetchone()
            if hit:
                out = json.loads(hit[0])
                out["idempotent_replay"] = True
                return out

        cart = load_cart(cur, items)
        promos = load_promos(cur)
        m = member_state(cur, member)
        if not m:
            raise SystemExit(f"会员 {member} 不存在")
        cp = usable_coupon(cur, member)
        r = quote(cart, promos, coupon=cp, points_available=m[2], use_points=points)

        # 运费：按店铺模板
        freight_by_mid = {}
        for sh in r["shops"]:
            cur.execute("SELECT freight_json FROM shop WHERE merchant_id=%s", (sh["merchant_id"],))
            fj = cur.fetchone()[0]
            fj = json.loads(fj) if fj else {"free_over": 0, "fee": 0}
            base = float(sh["net"])
            freight_by_mid[sh["merchant_id"]] = (
                money(0) if (fj.get("free_over") and base >= fj["free_over"]) else money(fj.get("fee", 0))
            )

        from promo_engine import allocate
        nets = [sh["net"] for sh in r["shops"]]
        pts_shares = allocate(r["points_amount"], [float(n) for n in nets])
        total = money(r["total"] + sum(freight_by_mid.values()))

        # 第一道幂等：120 秒内同一会员、同一金额、仍未支付的支付单 = 重复提交
        cur.execute("""SELECT p.pay_no FROM payment_order p
                       WHERE p.member_id=%s AND p.total_amount=%s AND p.status='INIT'
                         AND p.created_at >= DATE_SUB(NOW(), INTERVAL 120 SECOND)
                       ORDER BY p.id DESC LIMIT 1""", (member, total))
        dup = cur.fetchone()
        if dup and not idem:
            return {"blocked": True, "pay_no": dup[0], "total": str(total), "reason": "idem_120s"}

        pay_no = no("P")
        # M21：会话跟着支付单一起落库。以前只有事件里有会话，于是"这笔钱是谁下的"
        # 只能事后从 order_submit 反查——反查是猜，落库是记。
        cur.execute("""INSERT INTO payment_order (pay_no, member_id, total_amount, status, session_id)
                       VALUES (%s,%s,%s,'INIT',%s)""",
                    (pay_no, member, total, session_id))
        pay_id = cur.lastrowid
        split = "SPLIT" if len(r["shops"]) > 1 else "SINGLE"

        order_nos = []
        for idx, sh in enumerate(r["shops"]):
            ono = no("O")
            order_nos.append(ono)
            freight = money(freight_by_mid[sh["merchant_id"]])
            pts_share = pts_shares[idx]
            pay_amt = money(sh["net"] - pts_share + freight)
            merchant_disc = money(sh["item_discount"] + sh["shop_promo_amount"])
            platform_disc = money(sh["platform_amount"] + sh["coupon_amount"] + pts_share)
            cur.execute("""INSERT INTO `order`
              (order_no,payment_order_id,merchant_id,member_id,split_type,status,
               goods_amount,freight_amount,promo_amount,merchant_discount,platform_discount,
               points_amount,pay_amount,receiver_json)
              VALUES (%s,%s,%s,%s,%s,'PENDING_PAY',%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (ono, pay_id, sh["merchant_id"], member, split,
                         sh["goods_amount"], freight, sh["promo_amount"],
                         merchant_disc, platform_disc, pts_share, pay_amt,
                         json.dumps({"name": "林小满", "phone": "138****0001", "addr": "深圳市南山区科技园"},
                                    ensure_ascii=False)))
            oid = cur.lastrowid
            for ln in sh["lines"]:
                cur.execute("""INSERT INTO order_item
                  (order_id,sku_id,product_id,qty,unit_price,item_amount,discount_alloc,pay_amount,promo_snapshot)
                  VALUES (%s,%s,(SELECT product_id FROM sku WHERE id=%s),%s,%s,%s,%s,%s,%s)""",
                            (oid, ln["sku_id"], ln["sku_id"], ln["qty"], ln["unit_price"], ln["amount"],
                             ln["alloc"], money(ln["amount"] - ln["alloc"]),
                             json.dumps({"itemPromoId": ln.get("item_promo_id"),
                                         "shopPromoId": sh.get("shop_promo_id"),
                                         "platformPromoId": r["platform_promo_id"]},
                                        ensure_ascii=False)))
                # 扣库存（条件更新防超卖：WHERE stock >= qty）
                cur.execute("UPDATE sku SET stock=stock-%s, locked_stock=locked_stock+%s WHERE id=%s AND stock>=%s",
                            (ln["qty"], ln["qty"], ln["sku_id"], ln["qty"]))
                if cur.rowcount == 0:
                    raise SystemExit(f"SKU {ln['sku_id']} 库存不足，整单回滚")
                # M26：库存变动必须留流水，否则"期初−已售+回补=当前"没有独立来源。
                # 放在同一个事务里：库存动了而流水没记，R48 会立刻红——这正是我们要的。
                _flow(cur, ln["sku_id"], "SOLD", ln["qty"], pay_no, "下单占用")
            cur.execute("""INSERT INTO order_status_log (order_id,from_status,to_status,operator,reason)
                           VALUES (%s,'NONE','PENDING_PAY','member','提交订单')""", (oid,))

        out = {"pay_no": pay_no, "total": str(total), "split": split,
               "order_nos": order_nos, "member": member}
        if request_id:
            cur.execute("""INSERT INTO order_request (request_id, pay_no, response_json)
                           VALUES (%s,%s,%s)""",
                        (request_id, pay_no, json.dumps(out, ensure_ascii=False)))
        c.commit()
        # 业务打点：放在 commit 之后。写在事务里的话，回滚会留下"指向不存在订单"的
        # 孤儿事件——R9 会立刻红，而且红得让人以为是埋点写错了。
        sess = session_id or ("S-BIZ-" + pay_no)
        first_sku = cart[0]["sku_id"] if cart else None
        for ono in order_nos:
            _track_biz("order_submit", ono, session_id=sess, member_id=member,
                       sku_id=first_sku, page="order", source=source,
                       props={"pay_no": pay_no, "split": split, "total": str(total)})
        return out
    except SystemExit:
        c.rollback()
        raise
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def cmd_order(args):
    r = place_order(args.items, args.member, args.points,
                    idem=getattr(args, "idem", False), request_id=getattr(args, "request_id", None),
                    session_id=getattr(args, "session", None), source=getattr(args, "source", None))
    if r.get("blocked"):
        print(f"⚠ 120 秒内已有同金额未支付单 {r['pay_no']}（{r['total']} 元），判定为重复提交，已拦截新建。")
        print(f"  要继续支付原单：python3 scripts/mall.py pay --pay-no {r['pay_no']}")
        print("  确实要再下一单：在命令末尾加 --idem")
        return
    print(f"支付单 {r['pay_no']}  金额 {r['total']}  模式 {r['split']}")
    for ono in r["order_nos"]:
        print(f"  子订单 {ono}")
    print("下一步：python3 scripts/mall.py pay --pay-no " + r["pay_no"])


def pay_order(pay_no):
    """支付核心：CLI / API / 模拟渠道回调共用。返回 dict。"""
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("SELECT id,total_amount,status,member_id,session_id FROM payment_order WHERE pay_no=%s FOR UPDATE", (pay_no,))
        p = cur.fetchone()
        if not p or p[2] != "INIT":
            raise SystemExit("支付单不存在或状态不是 INIT")
        pid, amount, member_id, sess = p[0], p[1], p[3], p[4]
        cur.execute("UPDATE payment_order SET status='PAID', paid_at=NOW(), wx_transaction_id=%s WHERE id=%s",
                    (no("WX"), pid))
        cur.execute("SELECT id,order_no,merchant_id,promo_amount,pay_amount FROM `order` WHERE payment_order_id=%s", (pid,))
        rows = cur.fetchall()
        for oid, ono, mid, promo, pay_amt in rows:
            cur.execute("UPDATE `order` SET status='PAID', paid_at=NOW() WHERE id=%s", (oid,))
            cur.execute("INSERT INTO order_status_log (order_id,from_status,to_status,operator,reason) VALUES (%s,'PENDING_PAY','PAID','system','支付成功')", (oid,))
            # 冻结到商家二级商户号
            cur.execute("""INSERT INTO fund_flow (biz_no,order_id,payment_order_id,merchant_id,action,wallet,direction,amount)
                           VALUES (%s,%s,%s,%s,'FREEZE','MERCHANT_SUB','IN',%s)""", (ono, oid, pid, mid, pay_amt))
        # 修 BUG-112：补差金额直接读订单上的平台承担额，不再从行快照里反推。
        cur.execute("""SELECT id, merchant_id, platform_discount FROM `order`
                       WHERE payment_order_id=%s AND platform_discount > 0""", (pid,))
        for oid, mid, plat_disc in cur.fetchall():
            cur.execute("""INSERT INTO fund_flow (biz_no,order_id,payment_order_id,merchant_id,action,wallet,direction,amount)
                           VALUES (%s,%s,%s,%s,'SUBSIDY','PLATFORM','OUT',%s)""",
                        (pay_no + f"-SUB-{mid}", oid, pid, mid, plat_disc))
        c.commit()
        # 业务打点：支付成功。会话直接取支付单上记的那个（M21），不再事后从
        # order_submit 反查——反查得到的是"下单那一刻的会话"，看着一样，但它是猜的：
        # order_submit 一旦丢了（补单、重放、老接口），反查就悄悄退化成 S-BIZ，
        # 而"它退化了"这件事在 B14 里完全看不出来（B14 那时永远 100%）。
        order_nos = [r[1] for r in rows]
        _track_biz("pay_success", pay_no, session_id=sess, member_id=member_id,
                   sku_id=None, page="pay",
                   props={"amount": str(amount), "orders": len(order_nos)})
        return {"pay_no": pay_no, "amount": str(amount), "orders": order_nos}
    except SystemExit:
        c.rollback()
        raise
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def cmd_pay(args):
    r = pay_order(args.pay_no)
    print(f"✔ 支付成功：{r['pay_no']}  {r['amount']} 元已冻结到各商家二级商户号")
    print(f"  本次拆出 {len(r['orders'])} 个子订单")
    print("下一步：python3 scripts/mall.py ship --order-no <子订单号> --express 顺丰 --no SF123456")


def cmd_ship(args):
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("SELECT id,status FROM `order` WHERE order_no=%s FOR UPDATE", (args.order_no,))
        r = cur.fetchone()
        if not r or r[1] != "PAID":
            raise SystemExit("订单不存在或状态不是 PAID")
        oid = r[0]
        cur.execute("INSERT INTO shipment (order_id,express_company,tracking_no) VALUES (%s,%s,%s)",
                    (oid, args.express, args.no))
        cur.execute("UPDATE `order` SET status='SHIPPED', shipped_at=NOW() WHERE id=%s", (oid,))
        cur.execute("INSERT INTO order_status_log (order_id,from_status,to_status,operator,reason) VALUES (%s,'PAID','SHIPPED','merchant',%s)",
                    (oid, f"{args.express} {args.no}"))
        c.commit()
        print(f"✔ 已发货：{args.order_no}  {args.express} {args.no}")
        print("下一步：python3 scripts/mall.py confirm --order-no " + args.order_no)
    finally:
        c.close()


def cmd_confirm(args):
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("""SELECT o.id,o.status,o.pay_amount,o.member_id,o.merchant_id,m.commission_rate
                       FROM `order` o JOIN merchant m ON m.id=o.merchant_id
                       WHERE o.order_no=%s FOR UPDATE""", (args.order_no,))
        r = cur.fetchone()
        if not r or r[1] != "SHIPPED":
            raise SystemExit("订单不存在或状态不是 SHIPPED")
        oid, _, pay_amt, mid_member, mid_merchant, rate = r
        cur.execute("UPDATE `order` SET status='COMPLETED', completed_at=NOW() WHERE id=%s", (oid,))
        cur.execute("INSERT INTO order_status_log (order_id,from_status,to_status,operator,reason) VALUES (%s,'SHIPPED','COMPLETED','member','确认收货')", (oid,))
        # 修 BUG-110 第 2 处：抽佣基数不能是 pay_amount（那是扣完平台补贴的钱），
        # 应收 = 商家实付 + 平台补差，佣金按应收算，否则平台补贴等于让商家再交一遍佣金
        cur.execute("SELECT platform_discount FROM `order` WHERE id=%s", (oid,))
        subsidy = money(cur.fetchone()[0])
        receivable = money(Decimal(str(pay_amt)) + subsidy)
        commission = money(receivable * Decimal(str(rate)))
        cur.execute("""INSERT INTO fund_flow (biz_no,order_id,merchant_id,action,wallet,direction,amount)
                       VALUES (%s,%s,%s,'UNFREEZE','MERCHANT_SUB','IN',%s)""", (args.order_no, oid, mid_merchant, pay_amt))
        if commission > 0:
            cur.execute("""INSERT INTO fund_flow (biz_no,order_id,merchant_id,action,wallet,direction,amount)
                           VALUES (%s,%s,%s,'COMMISSION','PLATFORM','OUT',%s)""",
                        (args.order_no, oid, mid_merchant, commission))
        # 修 BUG-111：积分按「实付 + 上期结转小数」累计后取整，余数留在 points_carry，
        # 下次凑够 1 分再发。原来直接 int(pay_amount)，每单的小数尾数被永久丢掉。
        cur.execute("SELECT points, points_carry FROM `member` WHERE id=%s FOR UPDATE", (mid_member,))
        pts_bal, carry = cur.fetchone()
        acc = money(Decimal(str(pay_amt)) + Decimal(str(carry)))
        pts = int(acc)
        new_carry = money(acc - pts)
        if pts > 0:
            cur.execute("UPDATE `member` SET points=points+%s, points_carry=%s WHERE id=%s",
                        (pts, new_carry, mid_member))
            cur.execute("SELECT points FROM `member` WHERE id=%s", (mid_member,))
            bal = cur.fetchone()[0]
            cur.execute("""INSERT INTO points_log (member_id,change_val,balance,biz_type,biz_no)
                           VALUES (%s,%s,%s,'ORDER_REWARD',%s)""", (mid_member, pts, bal, args.order_no))
        else:
            cur.execute("UPDATE `member` SET points_carry=%s WHERE id=%s", (new_carry, mid_member))
            bal = pts_bal
        c.commit()
        print(f"✔ 确认收货：{args.order_no}")
        print(f"  解冻 {pay_amt}   平台补差 {subsidy}   应收 {receivable}   平台佣金 {commission}（{rate:.2%}）")
        print(f"  会员 +{pts} 积分（本次结余 {new_carry} 结转下次）  当前积分 {bal}")
    finally:
        c.close()


def cmd_refund(args):
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("""SELECT o.id,o.status,o.merchant_id,i.id,i.pay_amount,i.sku_id,i.qty,
                              o.pay_amount,o.platform_discount
                       FROM `order` o JOIN order_item i ON i.order_id=o.id
                       WHERE o.order_no=%s ORDER BY i.id LIMIT 1""", (args.order_no,))
        r = cur.fetchone()
        if not r:
            raise SystemExit("订单不存在")
        oid, st, mid_merchant, iid, line_pay, sku_id, qty, order_pay, platform_disc = r
        if st not in ("PAID", "SHIPPED", "COMPLETED", "AFTER_SALE", "PARTIAL_REFUND"):
            raise SystemExit(f"状态 {st} 不允许售后")
        as_type = getattr(args, "type", "REFUND_ONLY")
        if as_type == "EXCHANGE":
            # 换货不走资金：金额必须为 0。给了 --amount 说明调用方把它当退款用了。
            if args.amount:
                raise SystemExit("换货不产生退款金额，不要传 --amount")
            if not args.exchange_sku:
                raise SystemExit("换货必须指定 --exchange-sku（换成哪一件）")
            amount = money(0)
        else:
            amount = money(args.amount) if args.amount else Decimal(str(line_pay))
        # 前置拦截：累计退款不得超过该行实付（R7 是事后审计，这里先挡住，别等红线报警）
        # 处理中的售后单一起算：等它退成功了再拦已经来不及（与 R8 同一口径）
        refunded = money(0)
        if as_type != "EXCHANGE":
            cur.execute("""SELECT COALESCE(SUM(amount),0) FROM after_sale
                           WHERE order_item_id=%s AND status<>'REJECTED'""", (iid,))
            refunded = money(cur.fetchone()[0])
            if refunded + amount > money(line_pay):
                raise SystemExit(f"退款超限：该行实付 {money(line_pay)}，已退 {refunded}，本次 {amount} 超出 "
                                 f"{money(refunded + amount - money(line_pay))}")
        as_no = no("A")
        # 建单落在 APPLY，然后一步一步走到 DONE（M19）。
        # 以前一步 INSERT ... status='DONE' 就完事了——那时候只关心"钱退了没有"；
        # 现在要回答"退了几天"，就必须留下过程。
        cur.execute("""INSERT INTO after_sale (after_sale_no,order_id,order_item_id,type,reason,amount,status)
                       VALUES (%s,%s,%s,%s,%s,%s,'APPLY')""",
                    (as_no, oid, iid, as_type, args.reason, amount))
        cur.execute("SELECT id FROM after_sale WHERE after_sale_no=%s", (as_no,))
        as_id = cur.fetchone()[0]
        cur.execute("""INSERT INTO after_sale_log (after_sale_id, from_status, to_status, operator, reason)
                       VALUES (%s,'NONE','APPLY','member',%s)""", (as_id, "用户申请售后"))
        # 三条支线的差别全在这张表里：走哪几站、谁在推
        if as_type == "EXCHANGE":
            steps = [("APPLY", "AUDITING", "merchant", "受理换货申请"),
                     ("AUDITING", "APPROVED", "merchant", "同意换货"),
                     ("APPROVED", "RETURNING", "merchant", "通知买家寄回原件"),
                     ("RETURNING", "DONE", "system", "新件已发出，换货完成")]
        elif as_type == "RETURN_REFUND":
            steps = [("APPLY", "AUDITING", "merchant", "受理退货申请"),
                     ("AUDITING", "APPROVED", "merchant", "同意退货退款"),
                     ("APPROVED", "RETURNING", "merchant", "通知买家寄回"),
                     ("RETURNING", "REFUNDING", "system", "仓库签收，发起退款"),
                     ("REFUNDING", "DONE", "system", "渠道退款到账")]
        else:
            steps = [("APPLY", "AUDITING", "merchant", "受理售后申请"),
                     ("AUDITING", "APPROVED", "merchant", "同意退款"),
                     ("APPROVED", "REFUNDING", "system", "发起渠道退款"),
                     ("REFUNDING", "DONE", "system", "渠道退款到账")]
        for frm, to, op, why in steps:
            _as_move(cur, as_id, as_type, frm, to, op, why)
        cur.execute("UPDATE after_sale SET done_at=NOW() WHERE id=%s AND status='DONE'", (as_id,))

        if as_type == "EXCHANGE":
            new_sku = args.exchange_sku
            # 只取 id：sku 表里没有 sku_name 这个列（名字在 product 上），
            # 多取一个不存在的列会让整条链路 1054 报错——CI 上就是这么红的。
            cur.execute("SELECT id FROM sku WHERE id=%s", (new_sku,))
            hit = cur.fetchone()
            if not hit:
                raise SystemExit(f"换货目标 SKU {new_sku} 不存在")
            cur.execute("""INSERT INTO after_sale_exchange
                             (after_sale_id, old_sku_id, new_sku_id, new_order_no, express_no)
                           VALUES (%s,%s,%s,%s,%s)""",
                        (as_id, sku_id, new_sku, args.exchange_order_no, args.express_no))
            # 换货不动订单状态：货还是这笔订单的货，只是换了一件。
            # 但必须留一条日志，否则"这笔订单看起来什么都没发生"。
            cur.execute("""INSERT INTO order_status_log (order_id,from_status,to_status,operator,reason)
                           VALUES (%s,%s,%s,'system',%s)""",
                        (oid, st, st, f"换货 {as_no}（SKU {sku_id} → {new_sku}）"))
        else:
            # 全退才算 REFUNDED，只退了一部分就是 PARTIAL_REFUND（M20）。
            # 以前一律置 REFUNDED，于是"退 30 的单"和"全退的单"在订单表里一模一样，
            # 同单再退款还会被"状态不允许售后"挡住——不是设计，是字段不够用。
            cur.execute("""SELECT COUNT(*), SUM(CASE WHEN r.got >= r.pay THEN 1 ELSE 0 END)
                           FROM (SELECT i.id, i.pay_amount AS pay,
                                        COALESCE((SELECT SUM(a2.amount) FROM after_sale a2
                                                  WHERE a2.order_item_id = i.id
                                                    AND a2.status <> 'REJECTED'), 0) AS got
                                 FROM order_item i WHERE i.order_id = %s) r""", (oid,))
            total_lines, full_lines = cur.fetchone()
            new_st = "REFUNDED" if int(full_lines or 0) >= int(total_lines or 0) else "PARTIAL_REFUND"
            cur.execute("UPDATE `order` SET status=%s WHERE id=%s", (new_st, oid))
            cur.execute("""INSERT INTO order_status_log (order_id,from_status,to_status,operator,reason)
                           VALUES (%s,%s,%s,'system',%s)""",
                        (oid, st, new_st, f"售后退款 {as_no}"))
            cur.execute("""INSERT INTO fund_flow (biz_no,order_id,merchant_id,action,wallet,direction,amount)
                           VALUES (%s,%s,%s,'REFUND','MEMBER','OUT',%s)""", (as_no, oid, mid_merchant, amount))
        rev, full_comm, cum = money(0), money(0), money(0)
        if as_type != "EXCHANGE":
            # 换货不冲佣金、不回补库存：钱没退，货也换了一件，
            # 佣金该照收——这正是"换货"和"退货退款"在财务上的分界线。
            # 修 BUG-115：退款必须冲回已收佣金，否则「钱退了、佣金照收」，商家白交。
            # 规则：按「累计退款 / 订单实付」比例，把佣金冲到「还剩多少应收」。
            # 用「目标值 − 当前净额」算差额，而不是乘本次退款比例——多次部分退款不会累积误差。
            cur.execute("SELECT commission_rate FROM merchant WHERE id=%s", (mid_merchant,))
            rate = cur.fetchone()[0]
            full_comm = money((money(order_pay) + money(platform_disc)) * Decimal(str(rate)))
            cur.execute("""SELECT COALESCE(SUM(CASE WHEN action='COMMISSION'     THEN amount END),0)
                                - COALESCE(SUM(CASE WHEN action='COMMISSION_REV' THEN amount END),0)
                           FROM fund_flow WHERE order_id=%s""", (oid,))
            net_comm = money(cur.fetchone()[0])
            if net_comm > 0 and money(order_pay) > 0:
                cur.execute("SELECT COALESCE(SUM(amount),0) FROM after_sale WHERE order_id=%s AND status<>'REJECTED'", (oid,))
                cum = money(cur.fetchone()[0])
                ratio = min(cum / money(order_pay), Decimal("1"))
                target = money(full_comm * (Decimal("1") - ratio))
                rev = money(net_comm - target)
                if rev > 0:
                    cur.execute("""INSERT INTO fund_flow (biz_no,order_id,merchant_id,action,wallet,direction,amount)
                                   VALUES (%s,%s,%s,'COMMISSION_REV','PLATFORM','OUT',%s)""",
                                (as_no + "-REV", oid, mid_merchant, rev))
            cur.execute("UPDATE sku SET stock=stock+%s, locked_stock=GREATEST(locked_stock-%s,0) WHERE id=%s",
                        (qty, qty, sku_id))
            _flow(cur, sku_id, "BACK", qty, as_no, "售后退货回补")
        c.commit()
        # 业务打点：售后退款（M18）。规矩与支付完全一样——commit 之后写、
        # 事件号从售后单号派生（EV-REFUND_APPLY-<as_no>）、会话继承下单会话。
        # 不埋这一条，漏斗就只有"买"没有"退"，退款率永远只能从订单表反推。
        # M21：会话改从「订单 → 支付单」这条链上取，不再反查 order_submit。
        # 这里是同一段反查代码的第二处（第一处在 pay_order）——同一个坏习惯
        # 会在第二个地方原样复发，所以修的时候要顺手全局搜一遍。
        sess, mid_member = None, None
        try:
            c2 = conn()
            try:
                with c2.cursor() as cur2:
                    cur2.execute("""SELECT p.session_id, o.member_id
                                    FROM `order` o
                                    LEFT JOIN payment_order p ON p.id = o.payment_order_id
                                    WHERE o.id=%s""", (oid,))
                    row = cur2.fetchone()
                    sess, mid_member = (row[0], row[1]) if row else (None, None)
            finally:
                c2.close()
        except Exception:
            sess, mid_member = None, None
        # 事件类型仍然是 refund_apply（不新开 exchange_apply）：
        # M18 踩过"加了新埋点忘让 R9 认识它"的坑，这次把类型细分放进 props——
        # 事件类型是"售后申请"的宽口径，具体是三类的哪一类，读 props 里的 after_sale_type。
        _track_biz("refund_apply", as_no, session_id=sess, member_id=mid_member,
                   sku_id=sku_id, page="refund",
                   props={"order_no": args.order_no, "amount": str(amount),
                          "reason": args.reason, "after_sale_type": as_type})
        if as_type == "EXCHANGE":
            print(f"✔ 换货完成：{as_no}  SKU {sku_id} → {args.exchange_sku}  "
                  f"金额 0（不动资金、不冲佣金、不回补库存）")
        else:
            print(f"✔ 售后完成：{as_no}  {as_type}  退款 {amount}  库存回补 {qty} 件  SKU {sku_id}")
            if rev > 0:
                print(f"  佣金冲回 {rev}（该单佣金全额 {full_comm}，累计退款占实付 {(cum/money(order_pay)):.2%}）")
    finally:
        c.close()


def cmd_cancel(args):
    """取消未支付订单：状态流转 + 库存回补 + 支付单关闭。订单只能取消，不能删除。"""
    c = conn()
    try:
        cur = c.cursor()
        cur.execute("SELECT id,status,payment_order_id FROM `order` WHERE order_no=%s", (args.order_no,))
        r = cur.fetchone()
        if not r:
            raise SystemExit("订单不存在")
        oid, st, pay_id = r
        if st != "PENDING_PAY":
            raise SystemExit(f"状态 {st} 不允许取消（只有未支付的 PENDING_PAY 可以）")

        cur.execute("SELECT sku_id,qty FROM order_item WHERE order_id=%s", (oid,))
        for sku_id, qty in cur.fetchall():
            cur.execute("UPDATE sku SET stock=stock+%s, locked_stock=GREATEST(locked_stock-%s,0) WHERE id=%s",
                        (qty, qty, sku_id))
            _flow(cur, sku_id, "CANCEL", qty, args.order_no, "未支付取消释放")

        cur.execute("UPDATE `order` SET status='CANCELLED', closed_at=NOW() WHERE id=%s", (oid,))
        cur.execute("""INSERT INTO order_status_log (order_id,from_status,to_status,operator,reason)
                       VALUES (%s,%s,'CANCELLED','member',%s)""", (oid, st, args.reason))

        # 支付单下所有子订单都取消了，支付单才能关闭
        if pay_id:
            cur.execute("""SELECT COUNT(*) FROM `order`
                           WHERE payment_order_id=%s AND status<>'CANCELLED'""", (pay_id,))
            left = cur.fetchone()[0]
            if left == 0:
                cur.execute("UPDATE payment_order SET status='CLOSED' WHERE id=%s AND status='INIT'", (pay_id,))
                print("  支付单已关闭（CLOSED）")
        c.commit()
        print(f"✔ 已取消：{args.order_no}  {st} → CANCELLED  库存已回补  原因：{args.reason}")
    finally:
        c.close()


def _split_sql(text):
    """按顶层分号切语句（跳过引号内分号、-- 行注释、/* */ 块注释）。

    必须逐字符扫描：一行里可能有两三条语句，按行切会漏。
    """
    stmts, buf, quote, i, n = [], [], None, 0, len(text)
    while i < n:
        ch = text[i]
        if quote:
            buf.append(ch)
            if ch == "\\" and i + 1 < n:          # 转义字符：连同下一个一起吞
                buf.append(text[i + 1])
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "-" and text[i:i + 2] == "--":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and text[i:i + 2] == "/*":
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if ch == ";":
            st = "".join(buf).strip()
            if st:
                stmts.append(st)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        stmts.append(tail)
    return stmts


def _run_sql_by_pymysql(name):
    """mysql 命令行客户端不在时（比如 CI 容器里没装）用 pymysql 顶替。

    语义对齐 `mysql --force`：一条语句失败不中断，继续跑完，最后统一报告。
    """
    text = open(os.path.join(ROOT, "sql", name), encoding="utf-8").read()
    stmts = _split_sql(text)
    c = conn()
    errors, ok = [], 0
    with c.cursor() as cur:
        for st in stmts:
            try:
                cur.execute(st)
                ok += 1
            except Exception as e:                      # noqa: BLE001
                errors.append((st.strip().splitlines()[0][:70], str(e)[:160]))
    c.commit()
    c.close()
    print(f"  (pymysql 执行 {ok}/{len(stmts)} 条成功)")
    for head, err in errors:
        print(f"  ✗ {head} → {err}")
    return errors


def _run_sql_file(name, strict=False):
    p = os.path.join(ROOT, "sql", name)
    mysql = os.getenv("MYSQL_BIN", "mysql")
    cmd = [mysql, "-h", DB["host"], "-P", str(DB["port"]), "-u", DB["user"]]
    if DB["password"]:
        cmd.append(f"-p{DB['password']}")
    # 排查期用 --force（一条出错不中断，一次暴露全部问题）；
    # 建库（strict）时不加，否则会"错了还继续"，把失败藏起来
    cmd += ["--default-character-set=utf8mb4", "--table"]
    if not strict:
        cmd.append("--force")
    cmd.append(DB["database"])
    try:
        with open(p, "rb") as fh:
            res = subprocess.run(cmd, stdin=fh, capture_output=True, text=True)
    except FileNotFoundError:
        print(f"  (没有 mysql 客户端，改用 pymysql 执行 {name})")
        errors = _run_sql_by_pymysql(name)
        if strict and errors:
            raise SystemExit(f"{name} 有 {len(errors)} 条语句失败")
        return
    print(res.stdout.strip())
    if res.returncode != 0:
        print(res.stderr)
        if strict:
            raise SystemExit(f"{name} 执行失败（mysql 返回 {res.returncode}）")


def cmd_dash(args):
    _run_sql_file("03-checks.sql")


def cmd_check(args):
    # 断言会引用 M11/M12 新增的表（event_log / order_request）。
    # 老库没有它们时，R9/R11 会直接报 "table doesn't exist" —— 那不是断言失败，
    # 是环境没准备好。所以先幂等地补两张（IF NOT EXISTS，重复跑无害）。
    _run_sql_file("08-events.sql", strict=True)
    _run_sql_file("10-idempotency.sql", strict=True)
    _run_sql_file("11-groupbuy.sql", strict=True)
    _run_sql_file("12-cps.sql", strict=True)
    _run_sql_file("13-reconcile.sql", strict=True)
    _run_sql_file("14-mch-apply.sql", strict=True)
    _run_sql_file("15-paygate.sql", strict=True)
    _run_sql_file("16-after-sale.sql", strict=True)
    _run_sql_file("17-after-sale-branches.sql", strict=True)
    _run_sql_file("18-event-open.sql", strict=True)
    _run_sql_file("19-board-snapshot.sql", strict=True)
    _run_sql_file("20-stock-flow.sql", strict=True)
    _run_sql_file("03-checks.sql")


def cmd_events(args):
    """M11：建埋点表 + 出流量/漏斗看板（B10–B13）。"""
    _run_sql_file("08-events.sql", strict=True)
    _run_sql_file("09-events-funnel.sql", strict=True)


def cmd_demo(args):
    """一键跑通：品牌版（单店）+ 平台版（合单拆单）各一单。"""
    print("\n===== 品牌版：自营店单店下单（不拆单）=====")
    cmd_order(argparse.Namespace(items="1:3", member=2, points=0))
    print("\n===== 平台版：三个商家合单支付（自动拆单）=====")
    cmd_order(argparse.Namespace(items="8:1,5:2,3:1", member=1, points=500))
    c = conn()
    with c.cursor() as cur:
        cur.execute("SELECT pay_no FROM payment_order ORDER BY id DESC LIMIT 1")
        pay_no = cur.fetchone()[0]
        cur.execute("SELECT order_no FROM `order` WHERE payment_order_id=(SELECT id FROM payment_order WHERE pay_no=%s)", (pay_no,))
        onos = [x[0] for x in cur.fetchall()]
    c.close()
    cmd_pay(argparse.Namespace(pay_no=pay_no))
    for ono in onos:
        cmd_ship(argparse.Namespace(order_no=ono, express="顺丰", no=no("SF")))
    for ono in onos:
        cmd_confirm(argparse.Namespace(order_no=ono))
    print("\n===== 全链路完成，看数字 =====")
    cmd_dash(None)


def main():
    p = argparse.ArgumentParser(description="云Mall 对标商城演示器")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init").set_defaults(func=cmd_init)
    sub.add_parser("catalog").set_defaults(func=cmd_catalog)

    q = sub.add_parser("quote")
    q.add_argument("--items", required=True, help="8:1,5:2 表示 SKU 8 一件、SKU 5 两件")
    q.add_argument("--member", type=int, default=1)
    q.add_argument("--points", type=int, default=0)
    q.set_defaults(func=cmd_quote)

    o = sub.add_parser("order")
    o.add_argument("--items", required=True)
    o.add_argument("--member", type=int, default=1)
    o.add_argument("--points", type=int, default=0)
    o.add_argument("--idem", action="store_true", help="跳过 120 秒重复提交拦截")
    o.add_argument("--session", default=None,
                   help="前端会话ID：带它才能把这条单接进漏斗（不带则退化成 S-BIZ-<pay_no>）")
    o.add_argument("--source", default=None, help="来源：direct/search/share/cps_x，归因用")
    o.set_defaults(func=cmd_order)

    for name, fn in (("pay", cmd_pay), ("confirm", cmd_confirm)):
        s = sub.add_parser(name)
        key = "--pay-no" if name == "pay" else "--order-no"
        s.add_argument(key, required=True)
        s.set_defaults(func=fn)

    s = sub.add_parser("ship")
    s.add_argument("--order-no", required=True)
    s.add_argument("--express", default="顺丰")
    s.add_argument("--no", default="SF000000")
    s.set_defaults(func=cmd_ship)

    cx = sub.add_parser("cancel")
    cx.add_argument("--order-no", required=True)
    cx.add_argument("--reason", default="用户取消")
    cx.set_defaults(func=cmd_cancel)

    s = sub.add_parser("refund")
    s.add_argument("--order-no", required=True)
    s.add_argument("--reason", default="不想要了")
    s.add_argument("--amount", type=float, default=None)
    s.add_argument("--type", default="REFUND_ONLY",
                   choices=["REFUND_ONLY", "RETURN_REFUND", "EXCHANGE"],
                   help="REFUND_ONLY=仅退款 RETURN_REFUND=退货退款 EXCHANGE=换货")
    s.add_argument("--exchange-sku", type=int, default=None,
                   help="换货必填：换成哪个 SKU（EXCHANGE 专用）")
    s.add_argument("--exchange-order-no", default=None, help="换货生成的新订单号（可选）")
    s.add_argument("--express-no", default=None, help="买家寄回的物流单号（可选）")
    s.set_defaults(func=cmd_refund)

    sub.add_parser("dash").set_defaults(func=cmd_dash)
    sub.add_parser("check").set_defaults(func=cmd_check)
    sub.add_parser("events").set_defaults(func=cmd_events)
    sub.add_parser("demo").set_defaults(func=cmd_demo)

    a = p.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()