#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cloudmall-pm / scripts/serve.py
M12 前端：一个极小的 JSON API + 单文件页面（纯标准库，无框架、无依赖）。

三条硬规则（这一轮全部围绕它们）：
  1. 金额只由服务端算 —— 前端传什么都只认商品和数量，价格从库里读。
  2. 下单幂等 —— 客户端带 request_id，服务端用 order_request 唯一索引做 CAS。
  3. 支付是异步的 —— POST /api/pay 立刻返回 PENDING，后台线程 1.5 秒后才置为 PAID
     （模拟渠道回调）；页面必须轮询，不能假设"点完就成功"。

用法：
    python3 scripts/serve.py                 # http://127.0.0.1:8000
    python3 scripts/serve.py --port 8899
"""
import argparse
import json
import os
import sys
import threading
import time
import uuid
from datetime import datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import mall      # noqa: E402
import track     # noqa: E402

WEB = os.path.join(ROOT, "web", "mall.html")

# 支付"回调"的模拟延迟：故意留 1.5 秒，让"页面必须轮询"这件事变成可感知的事实
PAY_CALLBACK_DELAY = 1.5


# ============================================================
# 工具
# ============================================================
# M22：漏斗末两格的白名单（前端不许写）。值 = 该类型对应的"前端可报"替代品。
BIZ_ONLY_EVENTS = {
    "order_submit": "order_click",
    "pay_success": "pay_click",
}


def _json_default(o):
    if isinstance(o, Decimal):
        return str(o)
    if isinstance(o, datetime):
        return o.strftime("%Y-%m-%d %H:%M:%S")
    raise TypeError(f"不可序列化：{type(o)}")


def _ensure_sql(*names):
    """启动时把 M11/M12 新增的表补上（幂等 DDL，重复跑无害）。"""
    c = mall.conn()
    try:
        with c.cursor() as cur:
            for name in names:
                text = open(os.path.join(ROOT, "sql", name), encoding="utf-8").read()
                for st in mall._split_sql(text):
                    cur.execute(st)
        c.commit()
    finally:
        c.close()


def _row_status(c, order_no):
    cur = c.cursor()
    cur.execute("""SELECT o.order_no, o.status, o.pay_amount, o.goods_amount, o.freight_amount,
                          o.promo_amount, o.points_amount, o.split_type, o.merchant_id,
                          p.pay_no, p.status
                   FROM `order` o LEFT JOIN payment_order p ON p.id = o.payment_order_id
                   WHERE o.order_no=%s""", (order_no,))
    r = cur.fetchone()
    if not r:
        return None
    cur.execute("""SELECT sku_id, qty, unit_price, pay_amount FROM order_item WHERE order_id=
                   (SELECT id FROM `order` WHERE order_no=%s)""", (order_no,))
    items = [{"sku": x[0], "qty": x[1], "unit_price": str(x[2]), "pay": str(x[3])} for x in cur.fetchall()]
    cur.execute("""SELECT from_status, to_status, operator, reason, created_at
                   FROM order_status_log WHERE order_id=(SELECT id FROM `order` WHERE order_no=%s)
                   ORDER BY id""", (order_no,))
    logs = [{"from": x[0], "to": x[1], "by": x[2], "reason": x[3],
             "at": x[4].strftime("%H:%M:%S") if x[4] else None} for x in cur.fetchall()]
    return {"order_no": r[0], "status": r[1], "pay_amount": str(r[2]),
            "goods_amount": str(r[3]), "freight_amount": str(r[4]),
            "promo_amount": str(r[5]), "points_amount": str(r[6]),
            "split_type": r[7], "merchant_id": r[8],
            "pay_no": r[9], "pay_status": r[10], "items": items, "logs": logs}


def quote_full(items_spec, member, points=0):
    """结算页口径：与 place_order 完全同一套算法（这是"展示价 = 成单价"的前提）。"""
    c = mall.conn()
    try:
        cur = c.cursor()
        cart = mall.load_cart(cur, items_spec)
        promos = mall.load_promos(cur)
        m = mall.member_state(cur, member)
        if not m:
            raise ValueError(f"会员 {member} 不存在")
        cp = mall.usable_coupon(cur, member)
        r = mall.quote(cart, promos, coupon=cp, points_available=m[2], use_points=points)

        freight = {}
        shops = []
        for sh in r["shops"]:
            cur.execute("SELECT freight_json FROM shop WHERE merchant_id=%s", (sh["merchant_id"],))
            fj = json.loads(cur.fetchone()[0] or "{}")
            base = float(sh["net"])
            f = mall.money(0) if (fj.get("free_over") and base >= fj["free_over"]) else mall.money(fj.get("fee", 0))
            freight[sh["merchant_id"]] = f
            shops.append({
                "merchant_id": sh["merchant_id"],
                "goods": str(sh["goods_amount"]), "promo": str(sh["promo_amount"]),
                "net": str(sh["net"]), "freight": str(f),
                "lines": [{"sku": l["sku_id"], "title": l["title"], "qty": l["qty"],
                           "unit_price": str(l["unit_price"]), "amount": str(l["amount"]),
                           "alloc": str(l["alloc"])} for l in sh["lines"]],
            })
        total = mall.money(r["total"] + sum(freight.values()))
        return {"member": {"id": m[0], "nickname": m[1], "points": m[2]},
                "shops": shops,
                "coupon": str(r["coupon_amount"]),
                "points_amount": str(r["points_amount"]), "points_used": r["points_used"],
                "platform_amount": str(r.get("platform_amount", 0)),
                "goods_total": str(r["goods_amount"]) if "goods_amount" in r else None,
                "promo_total": str(r["promo_amount"]) if "promo_amount" in r else None,
                "total_no_freight": str(r["total"]), "total": str(total),
                "platform_promo_id": r["platform_promo_id"]}
    finally:
        c.close()


def pay_after_delay(pay_no):
    """模拟渠道异步回调：先返回 PENDING，1.5 秒后后台把单置为 PAID。"""
    def run():
        time.sleep(PAY_CALLBACK_DELAY)
        try:
            mall.pay_order(pay_no)
            print(f"  [回调] {pay_no} → PAID", flush=True)
        except BaseException as e:                     # 线程里必须自己兜住异常
            print(f"  [回调失败] {pay_no}: {e}", file=sys.stderr, flush=True)
    threading.Thread(target=run, daemon=True).start()


# ============================================================
# HTTP
# ============================================================
class Handler(BaseHTTPRequestHandler):
    server_version = "cloudmall/1.0"

    # ---------- 基础设施 ----------
    def _send(self, obj, code=200, ctype="application/json; charset=utf-8"):
        body = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False,
                                                             default=_json_default).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _err(self, msg, code=400):
        self._send({"ok": False, "error": str(msg)}, code)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        return json.loads(self.rfile.read(n).decode("utf-8") or "{}")

    def log_message(self, fmt, *args):
        sys.stderr.write("  %s %s\n" % (self.command, self.path))

    # ---------- 路由 ----------
    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        try:
            if u.path in ("/", "/index.html", "/mall.html"):
                with open(WEB, "rb") as f:
                    return self._send(f.read(), ctype="text/html; charset=utf-8")
            if u.path == "/api/products":
                return self._send(api_products())
            if u.path == "/api/members":
                return self._send(api_members())
            if u.path == "/api/quote":
                return self._send(quote_full(q.get("items", [""])[0],
                                             int(q.get("member", ["1"])[0]),
                                             int(q.get("points", ["0"])[0])))
            if u.path == "/api/order":
                return self._send(api_order(q.get("no", [""])[0]))
            if u.path == "/api/payment":
                return self._send(api_payment(q.get("no", [""])[0]))
            if u.path == "/api/board":
                return self._send(api_board())
            if u.path == "/api/health":
                return self._send({"ok": True, "pay_callback_delay": PAY_CALLBACK_DELAY})
            return self._err("not found", 404)
        except BaseException as e:
            return self._err(e, 400)

    def do_POST(self):
        u = urlparse(self.path)
        try:
            b = self._body()
            if u.path == "/api/order":
                return self._send(api_place_order(b))
            if u.path == "/api/pay":
                return self._send(api_pay(b))
            if u.path == "/api/track":
                return self._send(api_track(b))
            return self._err("not found", 404)
        except BaseException as e:
            return self._err(e, 400)


# ============================================================
# API 实现
# ============================================================
def api_products():
    c = mall.conn()
    try:
        cur = c.cursor()
        cur.execute("""SELECT s.id, p.title, s.price, s.stock, m.name, s.spec, p.limit_per_user
                       FROM sku s JOIN product p ON p.id=s.product_id
                       JOIN merchant m ON m.id=p.merchant_id
                       WHERE p.status='ON_SALE' ORDER BY s.id""")
        items = [{"sku": r[0], "title": r[1], "price": str(r[2]), "stock": r[3],
                  "merchant": r[4], "spec": r[5], "limit": r[6]} for r in cur.fetchall()]
        return {"ok": True, "items": items}
    finally:
        c.close()


def api_members():
    c = mall.conn()
    try:
        cur = c.cursor()
        cur.execute("SELECT id, nickname, level, points FROM `member` ORDER BY id")
        return {"ok": True, "items": [{"id": r[0], "nickname": r[1], "level": r[2], "points": r[3]}
                                      for r in cur.fetchall()]}
    finally:
        c.close()


def api_place_order(b):
    items = b.get("items") or ""
    member = int(b.get("member") or 1)
    points = int(b.get("points") or 0)
    # 客户端没给 request_id 时服务端自己生成一个：仍然幂等，只是重试语义弱
    request_id = str(b.get("request_id") or uuid.uuid4())
    # 故意忽略 b 里的任何价格字段——前端改价在这里无效
    # allow_duplicate=True 时跳过"120 秒同金额"启发式拦截（自测用，避免撞上历史未支付单）
    # session_id / source 来自前端：带上它们，这张单才能接进漏斗（M17）。
    # 不带也能下单——只是事件会用 S-BIZ-<pay_no> 这个孤立会话，漏斗里接不上。
    r = mall.place_order(items, member, points, request_id=request_id,
                         idem=bool(b.get("allow_duplicate")),
                         session_id=b.get("session_id"), source=b.get("source"))
    r["request_id"] = request_id
    return r


def api_order(order_no):
    c = mall.conn()
    try:
        r = _row_status(c, order_no)
        if not r:
            raise ValueError(f"订单 {order_no} 不存在")
        return {"ok": True, "order": r}
    finally:
        c.close()


def api_payment(pay_no):
    c = mall.conn()
    try:
        cur = c.cursor()
        cur.execute("""SELECT p.pay_no, p.status, p.total_amount, p.paid_at,
                              o.order_no, o.status
                       FROM payment_order p LEFT JOIN `order` o ON o.payment_order_id=p.id
                       WHERE p.pay_no=%s""", (pay_no,))
        rows = cur.fetchall()
        if not rows:
            raise ValueError(f"支付单 {pay_no} 不存在")
        return {"ok": True, "pay_no": rows[0][0], "status": rows[0][1],
                "total": str(rows[0][2]), "paid_at": rows[0][3],
                "orders": [{"order_no": x[4], "status": x[5]} for x in rows]}
    finally:
        c.close()


def api_pay(b):
    pay_no = (b.get("pay_no") or "").strip()
    if not pay_no:
        raise ValueError("pay_no 必填")
    c = mall.conn()
    try:
        cur = c.cursor()
        cur.execute("SELECT status FROM payment_order WHERE pay_no=%s", (pay_no,))
        row = cur.fetchone()
        if not row:
            raise ValueError(f"支付单 {pay_no} 不存在")
        if row[0] != "INIT":
            raise ValueError(f"支付单状态是 {row[0]}，不能再次支付")
    finally:
        c.close()
    pay_after_delay(pay_no)      # 只安排回调，不在这里改状态
    return {"ok": True, "pay_no": pay_no, "status": "PENDING",
            "note": f"{PAY_CALLBACK_DELAY} 秒后回调，请轮询 /api/payment?no=" + pay_no}


def _one(sql, args=()):
    c = mall.conn()
    try:
        with c.cursor() as cur:
            # 空 args 时**不要**传第二个参数：pymysql 只要看到 args 就认定这条 SQL 要做
            # %-插值，于是 SQL 里任何字面量 % 都会被当成占位符——LIKE 'S-BIZ-%'、
            # 别名 `占比%` 都算。M21 的 B26 就是这么炸的，报错信息是
            # "not enough arguments for format string (got 0)"，
            # 而它炸的是整个 /api/board（一个函数被包在一个 try 里）。
            if args:
                cur.execute(sql, args)
            else:
                cur.execute(sql)
            row = cur.fetchone()
            cols = [d[0] for d in cur.description]
        return dict(zip(cols, row)) if row else {}
    finally:
        c.close()


def _many(sql, args=()):
    c = mall.conn()
    try:
        with c.cursor() as cur:
            if args:                       # 同上：没有参数就别给它变成"有参数"
                cur.execute(sql, args)
            else:
                cur.execute(sql)
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
    finally:
        c.close()


def _num(v):
    return float(v) if isinstance(v, Decimal) else v


def _snap(gmv, traffic, funnel, paypage, session_link, channel):
    """M24：把看板这一屏的结果落一行快照。

    三个刻意的选择（写在这里，因为半年后只会看到这张表）：
      1) 按分钟去重：同一分钟重复刷新只更新时间戳那行的值，不追加。
         一请求一行会让快照表比业务表长得快，而且趋势是一堆重复点。
      2) 只落结果，不落 SQL、不落明细。快照一旦能反推明细，它就会被当成第二个数据源。
      3) 六格整组落。只落 f_f 的话，回头问「当时是下单少还是支付页漏」就永远答不出。
    """
    real_gmv = sum(float(r.get("amount") or 0) for r in session_link if r.get("kind") == "CLIENT")
    unknown_gmv = sum(float(r.get("amount") or 0) for r in channel if r.get("source") == "unknown")
    snap_at = datetime.now().strftime("%Y-%m-%d %H:%M:00")
    c = mall.conn()
    try:
        with c.cursor() as cur:
            cur.execute("""
                INSERT INTO board_snapshot
                  (snap_at, gmv, pay_cnt, paid_cnt, pv, uv,
                   f_a, f_b, f_c, f_d, f_e, f_f, real_gmv, unknown_gmv)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON DUPLICATE KEY UPDATE
                  gmv=VALUES(gmv), pay_cnt=VALUES(pay_cnt), paid_cnt=VALUES(paid_cnt),
                  pv=VALUES(pv), uv=VALUES(uv), f_a=VALUES(f_a), f_b=VALUES(f_b),
                  f_c=VALUES(f_c), f_d=VALUES(f_d), f_e=VALUES(f_e), f_f=VALUES(f_f),
                  real_gmv=VALUES(real_gmv), unknown_gmv=VALUES(unknown_gmv)""",
                (snap_at,
                 float(gmv.get("deal") or 0), int(gmv.get("pay_cnt") or 0), int(gmv.get("paid_cnt") or 0),
                 int((traffic or {}).get("pv") or 0), int((traffic or {}).get("uv") or 0),
                 int((funnel or {}).get("a") or 0), int((funnel or {}).get("b") or 0),
                 int((funnel or {}).get("c") or 0), int((funnel or {}).get("d") or 0),
                 int((funnel or {}).get("e") or 0), int((funnel or {}).get("f") or 0),
                 round(real_gmv, 2), round(unknown_gmv, 2)))
        c.commit()
    finally:
        c.close()


def api_board():
    """看板接口（M19 建、M20/M21 扩）：把命令行里那几张关键看板搬到页面上。

    只挑"能指导动作"的七个，不做全量 B1–B26——页面是给商家看的，
    不是给数据同学做报表的。每个指标都带口径字段，避免"数字对但含义错"。
    """
    gmv = _one("""SELECT
        (SELECT ROUND(COALESCE(SUM(pay_amount),0),2) FROM `order` WHERE paid_at IS NOT NULL) AS deal,
        (SELECT COUNT(*) FROM `order`) AS orders,
        (SELECT COUNT(*) FROM payment_order WHERE status IN ('PAID','PARTIAL_REFUND','REFUNDED')) AS paid_cnt,
        (SELECT COUNT(*) FROM payment_order) AS pay_cnt,
        (SELECT ROUND(COALESCE(SUM(amount),0),2) FROM after_sale WHERE status='DONE') AS refund_amt,
        -- M22：第二条守恒式要用的"支付单侧"。B1 的成交额走 order.paid_at，这一列走
        -- payment_order.status——两个"已支付"的定义，必须能对上（R43 守的就是它们相等）。
        (SELECT ROUND(COALESCE(SUM(total_amount),0),2) FROM payment_order
          WHERE status IN ('PAID','PARTIAL_REFUND','REFUNDED')) AS pay_paid""")
    paid, total = int(gmv.get("paid_cnt") or 0), int(gmv.get("pay_cnt") or 0)
    gmv["pay_rate"] = round(100.0 * paid / total, 2) if total else 0.0
    # 漏斗必须和 B11 同口径：每一级都要求"前面几级都做过"（AND 连乘），
    # 不能只是各阶段的裸计数——"有下单事件的会话"里有一堆是从没落地页的后端会话，
    # 裸计数会让 ①121 → ④8 看起来像"落地了 121 个、8 个下单"，其实分母不是同一批人。
    funnel = _one("""SELECT
        SUM(has_pv) AS a,
        SUM(has_pv AND has_iv) AS b,
        SUM(has_pv AND has_iv AND has_cart) AS c,
        SUM(has_pv AND has_iv AND has_cart AND has_order) AS d,
        SUM(has_pv AND has_iv AND has_cart AND has_order AND has_pay_click) AS e,
        SUM(has_pv AND has_iv AND has_cart AND has_order AND has_pay_click AND has_paid) AS f
        FROM v_funnel_session""")
    # M23：B28 支付页放弃率。分母只含"真的点过支付页"的会话（pay_click），
    # 绝不能用"下单会话数"顶替——那个分母更大、更好看，但没有意义。
    paypage = _one("""SELECT
        COUNT(*) AS arrived,
        SUM(has_pay_click AND has_paid) AS paid,
        SUM(has_pay_click AND has_pay_fail AND NOT has_paid) AS failed,
        SUM(has_pay_click AND NOT has_paid AND NOT has_pay_fail) AS gave_up
        FROM v_funnel_session WHERE has_pay_click""")
    cover = _one("""SELECT
        (SELECT COUNT(*) FROM payment_order WHERE status IN ('PAID','PARTIAL_REFUND','REFUNDED')) AS paid_orders,
        (SELECT COUNT(DISTINCT biz_no) FROM event_log WHERE event_type='pay_success' AND biz_no IS NOT NULL) AS with_event""")
    channel = _many("""SELECT f.first_source AS source,
                              COUNT(DISTINCT e.biz_no) AS pays,
                              ROUND(SUM(p.total_amount),2) AS amount
                       FROM event_log e
                       JOIN payment_order p ON p.pay_no=e.biz_no
                       JOIN v_funnel_session f ON f.session_id=e.session_id
                       WHERE e.event_type='pay_success'
                       GROUP BY f.first_source
                       ORDER BY amount DESC""")
    unknown_why = _many("""SELECT COALESCE(JSON_UNQUOTE(JSON_EXTRACT(e.props,'$.channel_kind')),'缺失') AS kind,
                                  COUNT(DISTINCT e.biz_no) AS pays,
                                  ROUND(SUM(p.total_amount),2) AS amount
                           FROM event_log e
                           JOIN payment_order p ON p.pay_no=e.biz_no
                           JOIN v_funnel_session f ON f.session_id=e.session_id
                           WHERE e.event_type='pay_success' AND f.first_source='unknown'
                           GROUP BY kind ORDER BY amount DESC""")
    slog = _one("""SELECT COUNT(*) AS done,
                          ROUND(AVG(TIMESTAMPDIFF(MINUTE, created_at, done_at))/60, 2) AS avg_hours
                   FROM after_sale WHERE status='DONE'""")
    as_types = _many("""SELECT a.type AS kind, COUNT(*) AS cnt,
                               ROUND(SUM(CASE WHEN a.type='EXCHANGE' THEN 0 ELSE a.amount END),2) AS refund
                        FROM after_sale a GROUP BY a.type ORDER BY cnt DESC""")
    partial = _one("""SELECT COUNT(DISTINCT o.id) AS orders,
                             ROUND(SUM(o.pay_amount),2) AS paid,
                             ROUND(SUM(o.pay_amount) - COALESCE(SUM(r.got),0),2) AS remaining
                      FROM `order` o
                      LEFT JOIN (SELECT order_id, SUM(amount) AS got FROM after_sale
                                 WHERE status<>'REJECTED' GROUP BY order_id) r ON r.order_id=o.id
                      WHERE o.status='PARTIAL_REFUND'""")
    # M21：这张表替代了原来那个"埋点覆盖率 100%"。覆盖率是同义反复（事件号从单号拼出来，
    # join 自己跟自己必然成功）；来路才是真问题——钱有没有记着是从哪个会话产生的。
    session_link = _many("""SELECT CASE WHEN p.session_id IS NULL OR p.session_id LIKE 'S-BIZ-%'
                                     THEN 'BIZ_FALLBACK' ELSE 'CLIENT' END AS kind,
                                  COUNT(*) AS pays,
                                  ROUND(SUM(p.total_amount),2) AS amount
                           FROM payment_order p
                           WHERE p.status IN ('PAID','PARTIAL_REFUND','REFUNDED')
                           GROUP BY kind ORDER BY amount DESC""")
    # M22 自证三件套：我是谁（库+地址）、我几点算的、我读到了多少行。
    # 起因很具体：M21 那两轮排查里，"命令行有数、页面没数"花了三轮对话——
    # 如果页面早就印着 cloudmall@127.0.0.1:3306 · 数据时点 15:58:12，三十秒就结案。
    meta = _one("""SELECT DATABASE() AS db, @@hostname AS host, @@port AS port,
                          DATE_FORMAT(NOW(), '%H:%i:%s') AS at""")
    counts = _one("""SELECT (SELECT COUNT(*) FROM payment_order) AS payment_order,
                            (SELECT COUNT(*) FROM `order`)        AS orders,
                            (SELECT COUNT(*) FROM event_log)      AS events,
                            (SELECT COUNT(*) FROM sku)            AS sku""")
    # M25：同一格两个口径。B11 数会话，B30 并排给出"单数"——
    # 一个人同一次访问点三单，⑤ 的会话是 1、单是 3。只给会话，读者会误读成"只有一个人来付款"。
    dual = _one("""SELECT
        (SELECT COUNT(*) FROM v_funnel_session WHERE has_pay_click) AS sess_click,
        (SELECT COUNT(DISTINCT biz_no) FROM event_log
          WHERE event_type='pay_click' AND biz_no IS NOT NULL) AS bill_click,
        (SELECT COUNT(*) FROM v_funnel_session WHERE has_pay_click AND has_paid) AS sess_paid,
        (SELECT COUNT(DISTINCT biz_no) FROM event_log
          WHERE event_type='pay_success' AND biz_no IS NOT NULL) AS bill_paid""")
    # M26：库存守恒。flow_net 是全部流水之和，stock_sum 是当前库存之和，两者必须相等。
    # 这个数上页面，是因为"库存对不上"最容易被当成小事——直到某天超卖。
    stock = _one("""SELECT
        (SELECT COUNT(*) FROM sku) AS skus,
        (SELECT COUNT(*) FROM (
            SELECT s.id FROM sku s
            LEFT JOIN (SELECT sku_id, SUM(delta) AS net FROM stock_flow GROUP BY sku_id) f
                   ON f.sku_id = s.id
            WHERE s.stock <> COALESCE(f.net, 0)) x) AS bad,
        (SELECT COALESCE(SUM(delta), 0) FROM stock_flow) AS flow_net,
        (SELECT COALESCE(SUM(stock), 0) FROM sku) AS stock_sum""")
    traffic = _one("""SELECT COUNT(*) AS pv, COUNT(DISTINCT session_id) AS uv
                        FROM event_log WHERE event_type='page_view'""")
    # M24：把这一屏的数落一行快照（按分钟去重）。趋势从此有了"昨天那个点"。
    # 落库失败**不吞**：静默的快照等于没有快照，而"以为有历史"比"没有历史"更危险。
    _snap(gmv, traffic, funnel, paypage, session_link, channel)
    # 注意：这条没有 args，走的是"不传第二参"分支，所以日期格式里用单个 %（不是 %%）。
    trend = _many("""SELECT DATE_FORMAT(snap_at, '%H:%i') AS at, gmv,
                           ROUND(gmv - LAG(gmv) OVER (ORDER BY snap_at), 2) AS delta,
                           paid_cnt, f_e, f_f
                    FROM board_snapshot ORDER BY snap_at DESC LIMIT 6""")
    # M24.2：全项目只有这个接口不返回 ok，是历史遗留的不一致。
    # 后果很具体：客户端写 d["ok"] 直接 KeyError，断言只能退化成 `get("ok") is not False`
    # ——"没有 ok"和"ok 为真"在代码里长得不一样，但读的人以为一样。
    return {
        "ok": True,
        "meta": meta or {},
        "trend": [{k: _num(v) for k, v in r.items()} for r in trend],
        "counts": {k: int(_num(v) or 0) for k, v in (counts or {}).items()},
        "as_types": [{k: _num(v) for k, v in r.items()} for r in as_types],
        "partial": {k: _num(v) for k, v in (partial or {}).items()},
        "gmv": {k: _num(v) for k, v in gmv.items()},
        "funnel": {k: int(_num(v) or 0) for k, v in (funnel or {}).items()},
        "paypage": {k: _num(v) for k, v in (paypage or {}).items()},
        "dual": {k: int(_num(v) or 0) for k, v in (dual or {}).items()},
        "stock": {k: _num(v) for k, v in (stock or {}).items()},
        "cover": {k: int(_num(v) or 0) for k, v in (cover or {}).items()},
        "session_link": [{k: _num(v) for k, v in r.items()} for r in session_link],
        "channel": [{k: _num(v) for k, v in r.items()} for r in channel],
        "unknown_why": [{k: _num(v) for k, v in r.items()} for r in unknown_why],
        "after_sale": {k: _num(v) for k, v in (slog or {}).items()},
    }


def api_track(b):
    etype = b.get("type")
    sid = b.get("session_id")
    if not etype or not sid:
        raise ValueError("type 与 session_id 必填")
    # M22：漏斗末两格（order_submit / pay_success）**只许业务侧写**，前端上报直接拒。
    # 这条规矩 M17 就定了（见 mall._track_biz 的注释）、R30 也一直在抓，但它一直是
    # "事后抓"：前端照报不误，CI 不跑浏览器所以永远抓不到——最后是用户在页面上手点
    # 一单，同一张支付单出现两条 pay_success（一条 EV-PAY-SUCCESS-<单号>，
    # 一条 EV+随机），B21 的 SUM 把 87 元算了两遍，而 R34/R30 都还没来得及跑。
    # 教训：**能写在入口的规矩，别只写在断言里**。断言是网，入口是闸。
    if etype in BIZ_ONLY_EVENTS:
        raise ValueError(
            "事件类型 %s 属于「漏斗末两格」，只允许业务侧写入（pay_success 由支付回调写、"
            "order_submit 由下单落库后写）。前端请上报 %s（用户行为≠业务结果）。"
            % (etype, BIZ_ONLY_EVENTS[etype]))
    c = mall.conn()
    try:
        with c.cursor() as cur:
            track.insert(cur, sid, etype, member_id=b.get("member"), page=b.get("page"),
                         sku_id=b.get("sku"), biz_no=b.get("biz_no"), source=b.get("source"),
                         device=b.get("device") or "pc",
                         props=b.get("props"), event_no=b.get("event_no"))
        c.commit()
        return {"ok": True}
    finally:
        c.close()


def main():
    ap = argparse.ArgumentParser(description="云Mall 前端（JSON API + 单页）")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    a = ap.parse_args()

    print("· 补表：08-events.sql / 10-idempotency.sql")
    _ensure_sql("08-events.sql", "10-idempotency.sql", "11-groupbuy.sql",
                "12-cps.sql", "13-reconcile.sql",
                "14-mch-apply.sql", "15-paygate.sql", "16-after-sale.sql", "17-after-sale-branches.sql",
                "18-event-open.sql", "19-board-snapshot.sql", "20-stock-flow.sql")
    # M24.1 事故：**视图是代码，不是数据。**
    # 上面这份"补表清单"只管建表；v_funnel_session 定义在 09-events-funnel.sql 里，
    # 从来没人重建它 —— 于是 M23 给视图加了 has_pay_click、M24 加了 has_pay_fail，
    # 页面一请求 /api/board 就 1054 Unknown column（旧视图没有这两列）。
    # 单独成一步、并且放在最后，有两个原因：
    #   ① 顺序要命 —— 09 里的 B28/B29 要读 board_snapshot，必须等 19 建完表；
    #   ② 手写清单一定会漏。表可以"IF NOT EXISTS"混过去，视图不行：
    #      它没有 IF NOT EXISTS 的语义，改一次就必须重建一次。
    _ensure_sql("09-events-funnel.sql")
    if not os.path.exists(WEB):
        raise SystemExit(f"页面文件不存在：{WEB}")

    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    print(f"✔ 服务已启动： http://{a.host}:{a.port}")
    print("  规则：金额服务端算 / 下单带 request_id 幂等 / 支付返回 PENDING 并异步回调")
    print("  停止：Ctrl+C")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()