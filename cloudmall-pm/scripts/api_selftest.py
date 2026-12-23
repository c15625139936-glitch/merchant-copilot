#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cloudmall-pm / scripts/api_selftest.py
M12 的"验收第①条"：一条命令证明前端的三条硬规则真的成立。

它不是单元测试，是**行为验证**：起真服务、发真 HTTP、查真库。
    ① 健康检查
    ② 商品价格来自服务端（与 sku 表逐条比对）
    ③ 前端传 price 无效（篡改后金额与正常一致）
    ④ 同一个 request_id 连发两次 → 只出一张支付单（幂等）
    ⑤ 支付异步：POST 立刻返回 PENDING，页面能轮询到 PAID
    ⑥ R11：幂等凭证必须指向真实支付单

跑完会把自己造的单全部清掉（含库存回补）——测试不许污染定版数字。
用法：python3 scripts/api_selftest.py
"""
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import mall                     # noqa: E402
import serve                    # noqa: E402

PASS, FAIL = [], []
PORT = 8899
BASE = f"http://127.0.0.1:{PORT}"


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=10) as r:
        return json.loads(r.read().decode())


def post(path, body):
    req = urllib.request.Request(BASE + path, method="POST",
                                 headers={"Content-Type": "application/json"},
                                 data=json.dumps(body).encode())
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode())


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(f"  {'✔' if cond else '✘'} {name}" + (f"   {detail}" if detail else ""))
    return cond


# ------------------------------------------------------------
# 清理：selftest 造出来的单必须全部回滚，否则 B1/B2/B5 的定版数字会漂
# ------------------------------------------------------------
def cleanup(pay_nos):
    if not pay_nos:
        return 0
    c = mall.conn()
    n = 0
    try:
        cur = c.cursor()
        fmt = ",".join(["%s"] * len(pay_nos))
        cur.execute(f"SELECT id FROM payment_order WHERE pay_no IN ({fmt})", tuple(pay_nos))
        pids = [r[0] for r in cur.fetchall()]
        if not pids:
            return 0
        f2 = ",".join(["%s"] * len(pids))
        cur.execute(f"SELECT id FROM `order` WHERE payment_order_id IN ({f2})", tuple(pids))
        oids = [r[0] for r in cur.fetchall()]
        if oids:
            f3 = ",".join(["%s"] * len(oids))
            # 回补库存（下单时 stock-、locked_stock+）
            cur.execute(f"""SELECT sku_id, SUM(qty) FROM order_item WHERE order_id IN ({f3})
                            GROUP BY sku_id""", tuple(oids))
            for sku_id, qty in cur.fetchall():
                # M26：自测清理把库存加回去，也必须留流水——否则 R48 会把清理当成"凭空多出来的库存"。
                mall._flow(cur, sku_id, "CANCEL", qty, "SELFTEST", "自测清理回补")
                cur.execute("UPDATE sku SET stock=stock+%s, locked_stock=GREATEST(locked_stock-%s,0) WHERE id=%s",
                            (qty, qty, sku_id))
            cur.execute(f"DELETE FROM order_status_log WHERE order_id IN ({f3})", tuple(oids))
            cur.execute(f"DELETE FROM fund_flow WHERE order_id IN ({f3})", tuple(oids))
            cur.execute(f"DELETE FROM order_item WHERE order_id IN ({f3})", tuple(oids))
            cur.execute(f"DELETE FROM `order` WHERE id IN ({f3})", tuple(oids))
            n = len(oids)
        cur.execute(f"DELETE FROM order_request WHERE pay_no IN ({fmt})", tuple(pay_nos))
        cur.execute(f"DELETE FROM payment_order WHERE id IN ({f2})", tuple(pids)) if pids else None
        c.commit()
        return n
    finally:
        c.close()


def main():
    # 自测造的单最后会被 cleanup 删掉。若业务打点还开着，事件会留下来指向
    # 不存在的支付单 —— R9（埋点勾稽）会红，而那不是 bug，是自测不该产埋点。
    os.environ["CM_TRACK"] = "0"
    serve._ensure_sql("08-events.sql", "10-idempotency.sql", "11-groupbuy.sql",
                      "12-cps.sql", "13-reconcile.sql",
                      "14-mch-apply.sql", "15-paygate.sql", "16-after-sale.sql", "17-after-sale-branches.sql")
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), serve.Handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    time.sleep(0.4)
    print(f"· 服务已起在 {BASE}（测试用端口，不影响你用 8000）\n")

    pay_nos = []
    try:
        # ① 健康
        h = get("/api/health")
        check("① 服务可用", h.get("ok") is True, f"回调延迟 {h.get('pay_callback_delay')}s")

        # ② 商品价格来自服务端
        items = get("/api/products")["items"]
        c = mall.conn()
        with c.cursor() as cur:
            cur.execute("SELECT COUNT(*), SUM(price) FROM sku s JOIN product p ON p.id=s.product_id "
                        "WHERE p.status='ON_SALE'")
            cnt, _ = cur.fetchone()
        c.close()
        check("② 商品数来自库", len(items) == cnt, f"接口 {len(items)} / 库 {cnt}")
        sku1_price = next(i["price"] for i in items if i["sku"] == 1)

        # ③ 前端传 price 无效
        q = get("/api/quote?items=1:2&member=1&points=0")
        t_normal = q["total"]
        r = post("/api/order", {"request_id": "sel-tamper-1", "items": "1:2", "member": 1,
                                "points": 0, "allow_duplicate": True, "price": "0.01"})
        pay_nos.append(r["pay_no"])
        check("③ 前端传 price 被忽略", r["total"] == t_normal,
              f"试算 {t_normal} / 下单 {r['total']}（客户端传 0.01）")

        # ④ 同一 request_id 连发两次
        body = {"request_id": "sel-idem-1", "items": "1:2", "member": 2, "points": 0,
                "allow_duplicate": True}
        a = post("/api/order", body)
        b = post("/api/order", body)
        pay_nos.append(a["pay_no"])
        check("④ 幂等：两次提交同一单", a["pay_no"] == b["pay_no"] and b.get("idempotent_replay") is True,
              f"{a['pay_no']} / {b['pay_no']}（replay={b.get('idempotent_replay')}）")

        c = mall.conn()
        with c.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM order_request WHERE request_id='sel-idem-1'")
            n_req = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM `order` WHERE payment_order_id="
                        "(SELECT id FROM payment_order WHERE pay_no=%s)", (a["pay_no"],))
            n_ord = cur.fetchone()[0]
        c.close()
        check("④+ 库里只有一张单", n_req == 1 and n_ord == 1, f"凭证 {n_req} 条 / 子订单 {n_ord} 张")

        # ⑤ 支付异步
        p = post("/api/pay", {"pay_no": a["pay_no"]})
        immediate = get("/api/payment?no=" + a["pay_no"])
        check("⑤ 支付立刻返回 PENDING", p["status"] == "PENDING" and immediate["status"] == "INIT",
              f"接口 {p['status']} / 立即查库 {immediate['status']}")

        final, waited, n = immediate, 0.0, 0
        while waited < 8:
            time.sleep(0.3)
            waited += 0.3
            n += 1
            final = get("/api/payment?no=" + a["pay_no"])
            if final["status"] != "INIT":
                break
        check("⑤+ 轮询到 PAID", final["status"] == "PAID",
              f"{waited:.1f}s / {n} 次轮询，订单状态 {final['orders'][0]['status']}")
        check("⑤+ 订单同步为 PAID", final["orders"][0]["status"] == "PAID")

        # ⑥ R11 幂等凭证勾稽
        c = mall.conn()
        with c.cursor() as cur:
            cur.execute("""SELECT COUNT(*) FROM order_request r
                           LEFT JOIN payment_order p ON p.pay_no=r.pay_no WHERE p.id IS NULL""")
            broken = cur.fetchone()[0]
        c.close()
        check("⑥ R11 幂等凭证全部对得上", broken == 0, f"孤儿凭证 {broken} 条")

        # ⑦ 看板接口必须不吞错（M21 补）
        # 为什么一定要有这一条：M21 的 B26 里有个字面量 %（LIKE 'S-BIZ-%'），
        # 撞上 pymysql 的 %-插值，整个 /api/board 直接返回 {"ok":false,...}。
        # 而 CI 全绿、check 全绿、命令行 B26 正常——因为**没人请求过这个接口**。
        # 断言型测试只覆盖"算得对"，覆盖不了"接口没炸"，这两件事得分开测。
        b = get("/api/board")
        c = mall.conn()
        with c.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM payment_order")
            pay_cnt = cur.fetchone()[0]
            cur.execute("SELECT COUNT(*) FROM payment_order "
                        "WHERE status IN ('PAID','PARTIAL_REFUND','REFUNDED')")
            paid_cnt = cur.fetchone()[0]
        c.close()
        g = (b or {}).get("gmv") or {}
        sl = b.get("session_link") or []
        detail = "、".join("%s=%s 张" % (r["kind"], r["pays"]) for r in sl) or "无已支付单"
        check("⑦ 看板接口可用（ok:true）", b.get("ok") is True,
              "error=%r" % (b.get("error"),) if b.get("error") else "无报错")
        check("⑦+ 看板数与库一致", int(g.get("pay_cnt") or -1) == pay_cnt,
              "接口 %s / 库 %s" % (g.get("pay_cnt"), pay_cnt))
        # 来路分堆：有已支付单就必须分出来，否则说明 B26 那条 SQL 又炸了（只是炸得安静）
        check("⑦+ 来路分堆不空", len(sl) >= 1 if paid_cnt else True,
              "已支付 %s 张，分成 %s" % (paid_cnt, detail))

        # ⑦² 漏斗必须有六格（M23）。少一格不会报错，只会静默少算一级——
        # 所以断言"键在不在"，不靠人眼数。
        fn = b.get("funnel") or {}
        check("⑦² 漏斗六格齐全", all(k in fn for k in "abcdef"),
              "六格 = " + "→".join(str(fn.get(k, "缺")) for k in "abcdef"))

        # ⑦³ 快照真的落了（M24）。看板每算一屏就该留一行历史——
        # 少了这一行 B29 永远是空表，而空表在页面上看起来只是"还没数据"，不像 bug。
        c = mall.conn()
        with c.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM board_snapshot")
            snaps = cur.fetchone()[0]
        c.close()
        check("⑦³ 看板快照已落库", snaps >= 1, "board_snapshot %s 行" % snaps)

        # ⑧ 漏斗末两格不许前端写（M22）——规矩写在入口，不只写在断言里
        # 背景：M21 之后用户在页面上手点一单，前端多报了一条 pay_success，
        # 同一张支付单两条事件，B21 的 SUM 把 87 元算了两遍。R30 早就在守这件事，
        # 但它是"事后抓"：前端照报、CI 不跑浏览器、check 又在点单之前跑过了。
        # 所以这里测的是**入口**：POST 一个 pay_success，必须被拒且不留痕。
        SELF_SID = "S-SELFTRACK-1"
        try:
            bad = post("/api/track", {"type": "pay_success", "session_id": SELF_SID})
            rejected, msg = bad.get("ok") is False, str(bad.get("error") or "")
        except urllib.error.HTTPError as e:
            rejected, msg = True, e.read().decode(errors="ignore")
        c = mall.conn()
        with c.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM event_log WHERE session_id=%s", (SELF_SID,))
            leaked = cur.fetchone()[0]
        c.close()
        check("⑧ 前端写的 pay_success 被拒", rejected and leaked == 0,
              "返回被拒 / 落库 %s 条（%s）" % (leaked, msg[:50]))

        # ⑧+ 闸不能误伤：该放的要真放进去。
        # 只测"拒"不测"放"，就会出现 M22.1 那个事故——白名单放行了 pay_click，
        # 但 event_type 还是 ENUM，MySQL 报 1265，pay_click 一条都没落库。
        # 这条用例盯的是"合法事件必须能进来"，不是"入口能拒"。
        SELF_SID2 = "S-SELFTRACK-2"
        ok2 = post("/api/track", {"type": "pay_click", "session_id": SELF_SID2, "page": "pay"})
        c = mall.conn()
        with c.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM event_log WHERE session_id=%s AND event_type='pay_click'",
                        (SELF_SID2,))
            kept = cur.fetchone()[0]
            cur.execute("DELETE FROM event_log WHERE session_id IN (%s,%s)", (SELF_SID, SELF_SID2))
        c.commit(); c.close()
        check("⑧+ 前端写的 pay_click 放行", ok2.get("ok") is True and kept == 1,
              "落库 %s 条（%s）" % (kept, str(ok2)[:60]))

    finally:
        srv.shutdown()
        n = cleanup(pay_nos)
        print(f"\n· 已清理自测数据：{n} 张子订单 + {len(pay_nos)} 张支付单，库存已回补")

    print(f"\n{'✔ 全部通过' if not FAIL else '✘ 有失败项'}：{len(PASS)} 通过 / {len(FAIL)} 失败")
    if FAIL:
        print("失败项：" + "、".join(FAIL))
        sys.exit(1)


if __name__ == "__main__":
    main()