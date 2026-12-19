#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用 OneID 结果算 8 个标签的人群规模（自查基线）"""
import csv, datetime as dt
from collections import defaultdict

D0 = dt.datetime(2026, 12, 17)          # 数据截止日，所有"近 N 天"都从这天往前推

# ---- 1. 映射表：id_value -> person_id ----
person_of_row = {r["row_id"]: r["person_id"]
                 for r in csv.DictReader(open("03_oneid.csv", encoding="utf-8-sig"))}
pid_of_id = {}
for r in csv.DictReader(open("raw_ids.csv", encoding="utf-8-sig")):
    pid_of_id[r["id_value"]] = person_of_row[r["row_id"]]

# ---- 2. 把事件、订单挂到人身上 ----
events, orders = defaultdict(list), defaultdict(list)
for e in csv.DictReader(open("events.csv", encoding="utf-8-sig")):
    p = pid_of_id.get(e["id_value"])
    if p: events[p].append(e)
for o in csv.DictReader(open("orders.csv", encoding="utf-8-sig")):
    p = pid_of_id.get(o["id_value"])
    if p: orders[p].append(o)

persons = set(person_of_row.values())
print("总人数 %d，其中有行为记录 %d，有订单 %d"
      % (len(persons), len(events), len(orders)))

# ---- 3. 按口径算标签 ----
life = defaultdict(int)
aov_all, rep_sku = [], 0
for p in persons:
    os_ = orders.get(p, [])
    if not os_:
        life["拉新(未购)"] += 1
        continue
    last = max(dt.datetime.strptime(o["下单时间"], "%Y-%m-%d %H:%M:%S") for o in os_)
    if (D0 - last).days > 60:
        life["沉睡(>60天)"] += 1
    elif len(os_) == 1:
        life["首购(1单)"] += 1
    else:
        life["复购(≥2单)"] += 1
    aov_all.append(sum(float(o["实付金额"]) for o in os_) / len(os_))
    c = defaultdict(int)
    for o in os_:
        c[o["sku_id"]] += 1
    if any(v >= 2 for v in c.values()):
        rep_sku += 1

act = defaultdict(int)
for p, evs in events.items():
    n = sum(1 for e in evs
            if dt.datetime.strptime(e["事件时间"], "%Y-%m-%d %H:%M:%S")
            >= D0 - dt.timedelta(days=30))
    act["高(≥8次)" if n >= 8 else ("中(3-7次)" if n >= 3 else "低(<3次)")] += 1

aov_all.sort()
q = lambda x: aov_all[int(len(aov_all) * x)]

print("生命周期      ", dict(life))
print("近30天活跃    ", dict(act))
print("客单价 P25/P50/P75 = %d / %d / %d" % (q(.25), q(.5), q(.75)))
print("有复购SKU的人  %d（%.1f%%）" % (rep_sku, 100 * rep_sku / len(persons)))
