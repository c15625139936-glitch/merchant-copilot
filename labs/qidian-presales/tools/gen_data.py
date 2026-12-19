#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""花漾集样例数据生成器（seed 固定，可复现）

产出：raw_ids.csv / events.csv / orders.csv / products.csv / _answer_key_oneid.csv
用法：python3 tools/gen_data.py     （在 labs/qidian-presales 目录下）
说明：随机调用顺序敏感，重跑与仓库内 CSV 可能有个别差异，以仓库数据为准。
"""
import csv
import os
import random
import datetime as dt

random.seed(20261218)
OUT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def uid(pre, n=16):
    return pre + "".join(random.choice("abcdef0123456789") for _ in range(n))


SKU = [("SKU%02d" % i, n, c, p) for i, (n, c, p) in enumerate([
    ("氨基酸洁面乳", "洁面", 89), ("水润精华30ml", "精华", 329), ("烟酰胺原液", "精华", 199),
    ("玻尿酸面膜5片", "面膜", 79), ("防晒乳SPF50", "防晒", 159), ("控油爽肤水", "水", 139),
    ("眼霜15g", "眼霜", 399), ("卸妆膏", "卸妆", 119), ("身体乳", "身体", 129), ("唇釉#03", "彩妆", 99),
    ("粉底液#02", "彩妆", 269), ("眉笔", "彩妆", 69), ("修护面霜", "面霜", 459), ("清洁泥膜", "面膜", 149),
    ("喷雾150ml", "水", 99), ("精华油", "精华", 299), ("护手霜", "身体", 49), ("腮红", "彩妆", 119),
    ("隔离霜", "防晒", 169), ("旅行装套装", "套装", 199)], 1)]

STORES = ["S%02d" % i for i in range(1, 13)]
CHANNEL = ["门店扫码", "小程序自然流量", "朋友圈广告", "小红书种草", "企微好友转介", "直播"]
SURN = "赵钱孙李周吴郑王冯陈褚卫蒋沈韩杨朱秦尤许何吕施张孔曹严华金魏陶姜"
GIVEN = "雅静琳婷悦娜敏雪倩欣菲珊蕾洁慧雯璐薇冰"
D0 = dt.date(2026, 12, 17)


def phone():
    n = "1" + random.choice("3578") + "".join(random.choice("0123456789") for _ in range(9))
    f = random.random()
    if f < .55:
        return n                                    # 裸号
    if f < .78:
        return n[:3] + " " + n[3:7] + " " + n[7:]   # 空格
    if f < .90:
        return "+86 " + n                           # 国际前缀
    return n[:3] + "-" + n[3:7] + "-" + n[7:]       # 短横线


P = [dict(pid="P%03d" % i, name=random.choice(SURN) + random.choice(GIVEN), phone=phone(),
          has_phone=random.random() > .06, has_mini=random.random() < .62,
          has_wecom=random.random() < .26, store=random.choice(STORES), src=random.choice(CHANNEL),
          city=random.choice(["深圳"] * 9 + ["东莞", "惠州"]),
          first=D0 - dt.timedelta(days=random.randint(20, 95)),
          gender=random.choice(["女", "女", "女", "男"]), band=random.random())
     for i in range(1, 121)]

sh = random.sample(range(120), 2)
P[sh[1]]["phone"] = P[sh[0]]["phone"]                # 家庭共用手机号（防过度合并）

rows = []
for p in P:
    got = 0
    if p["has_phone"]:
        rows.append([p, "phone", p["phone"], ""]); got += 1
    if p["has_mini"]:
        uni = uid("u", 20)
        for _ in range(2 if random.random() < .08 else 1):   # 换号：同 unionid 两个 openid
            rows.append([p, "openid", uid("o"), uni]); got += 1
    if p["has_wecom"]:
        rows.append([p, "external_userid", uid("wm", 22), ""]); got += 1
    if got == 0:                                     # 兜底：至少一条身份
        rows.append([p, "phone", p["phone"], ""])
random.shuffle(rows)

key = []
with open(os.path.join(OUT, "raw_ids.csv"), "w", newline="", encoding="utf-8-sig") as f:
    w = csv.writer(f)
    w.writerow(["row_id", "id_type", "id_value", "unionid", "姓名", "性别", "城市", "首次出现", "来源渠道"])
    for i, (p, t, v, u) in enumerate(rows, 1):
        w.writerow([i, t, v, u, p["name"] if random.random() > .08 else "",
                    p["gender"] if random.random() > .15 else "", p["city"], p["first"].isoformat(),
                    p["src"] if random.random() > .3 else ""])
        key.append([i, p["pid"]])

with open(os.path.join(OUT, "_answer_key_oneid.csv"), "w", newline="", encoding="utf-8-sig") as f:
    w = csv.writer(f); w.writerow(["row_id", "person_id"]); w.writerows(key)

with open(os.path.join(OUT, "products.csv"), "w", newline="", encoding="utf-8-sig") as f:
    w = csv.writer(f); w.writerow(["sku_id", "名称", "品类", "标价"]); w.writerows([list(s) for s in SKU])

ev, eid = [], 0
NAMES = ["view_item"] * 5 + ["add_cart"] * 2 + ["submit_order"] * 2 + ["coupon_receive", "share"]
for p in P:
    own = [r for r in rows if r[0] is p]
    n = random.randint(3, 16) if p["band"] < .75 else random.randint(16, 26)
    for _ in range(n):
        eid += 1
        s = random.choice(SKU); e = random.choice(NAMES)
        t = dt.datetime.combine(
            p["first"] + dt.timedelta(days=random.randint(0, max(1, (D0 - p["first"]).days))),
            dt.time(random.randint(8, 22), random.randint(0, 59)))
        ev.append([eid, random.choice(own)[2], e, t, s[0], s[3] if e not in ("view_item", "share") else ""])

for i in range(5):                                    # 脏数据：事件时间早于首次出现
    ev[i][3] = dt.datetime(2026, 6, 1) + dt.timedelta(days=i)

with open(os.path.join(OUT, "events.csv"), "w", newline="", encoding="utf-8-sig") as f:
    w = csv.writer(f); w.writerow(["event_id", "id_value", "event_name", "事件时间", "sku_id", "金额"])
    for e in sorted(ev, key=lambda x: x[3]):
        w.writerow([e[0], e[1], e[2], e[3].strftime("%Y-%m-%d %H:%M:%S"), e[4], e[5]])

ords, oid = [], 0
for e in ev:
    if e[2] == "submit_order" and random.random() < .72:
        oid += 1; q = random.choice([1, 1, 1, 2])
        amt = round(float(e[5]) * q, 2) if e[5] else round(random.choice([89, 139, 199, 329]) * q * .9, 2)
        d = e[3] + dt.timedelta(minutes=random.randint(1, 40))
        ords.append(["T%05d" % oid, e[1], e[4], q, amt, d.strftime("%Y-%m-%d %H:%M:%S"), random.choice(STORES)])

for i in range(3):                                    # 脏数据：金额与支付事件不一致
    ords[i][4] = round(float(ords[i][4]) + 0.01 * random.choice([-7, 7]), 2)

with open(os.path.join(OUT, "orders.csv"), "w", newline="", encoding="utf-8-sig") as f:
    w = csv.writer(f); w.writerow(["order_id", "id_value", "sku_id", "数量", "实付金额", "下单时间", "门店"])
    w.writerows(ords)

print("persons=%d ids=%d events=%d orders=%d" % (len(P), len(rows), len(ev), len(ords)))
