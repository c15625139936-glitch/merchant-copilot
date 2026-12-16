#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""掌柜台 · 造数脚本

两种用法：

1) 只出 CSV（不需要数据库，先看数据长什么样）
   python3 scripts/gen_data.py --out /tmp/launchdb --orders 2000

2) 直接灌进云数据库 MySQL（需要 pymysql）
   pip install pymysql
   python3 scripts/gen_data.py --load \
       --host 10.x.x.x --port 3306 --user dbadmin --password '***' --db merchant_ops \
       --orders 120000

参数：
  --orders   订单行数，默认 120000（约 25–35 MB，2 核 4G 实例灌数 2–4 分钟）
  --days     数据覆盖天数，默认 90
  --seed     随机种子，默认 20261216（固定种子 = 可复现，评测能对得上）
"""

from __future__ import annotations

import argparse
import csv
import os
import random
import sys
from datetime import datetime, timedelta

CATEGORIES = [
    # (品类, 编号前缀, 价格区间(元), 退款率基准)
    ("桨板", "SUP", (899, 3299), 0.09),
    ("冲浪", "SURF", (1299, 4999), 0.07),
    ("潜水", "DIVE", (199, 1899), 0.06),
    ("钓鱼", "FISH", (99, 1299), 0.08),
    ("高尔夫", "GOLF", (299, 3999), 0.05),
    ("露营", "CAMP", (159, 2599), 0.10),
]

REGIONS = ["广东深圳", "广东东莞", "浙江宁波", "福建厦门", "山东青岛", "江苏南通"]

REASONS = [
    (1, "质量"), (2, "物流"), (3, "描述不符"), (4, "价格"), (5, "服务"),
]


def build_shops(rng: random.Random):
    shops = []
    for i in range(1, 21):
        cat = CATEGORIES[(i - 1) % len(CATEGORIES)]
        shops.append({
            "shop_id": i,
            "shop_name": f"{REGIONS[(i - 1) % len(REGIONS)][2:]}·{cat[0]}工厂店{i:02d}",
            "region": REGIONS[(i - 1) % len(REGIONS)],
            "category": cat[0],
            "open_date": (datetime(2026, 6, 1) - timedelta(days=rng.randint(0, 900))).strftime("%Y-%m-%d"),
        })
    return shops


def build_skus(rng: random.Random, shops, n_sku: int = 800):
    skus = []
    per_shop = n_sku // len(shops)
    created_base = datetime(2026, 12, 15)
    for shop in shops:
        cat = next(c for c in CATEGORIES if c[0] == shop["category"])
        for j in range(1, per_shop + 1):
            price = rng.randint(cat[2][0], cat[2][1])
            skus.append({
                "sku_id": f"{cat[1]}-{shop['shop_id']:02d}{j:02d}",
                "shop_id": shop["shop_id"],
                "title": f"{cat[0]}训练装备 {j:02d} 号 {rng.choice(['入门', '进阶', '专业', '竞速', '轻量'])}款",
                "category": cat[0],
                "price_cents": price * 100,
                "cost_cents": int(price * 100 * rng.uniform(0.38, 0.55)),
                "stock": rng.choice([0, 3, 8, 15, 40, 120, 300]),
                "created_at": (created_base - timedelta(days=rng.randint(0, 400))).strftime("%Y-%m-%d %H:%M:%S"),
            })
    return skus


def build_orders(rng: random.Random, shops, skus, n_orders: int, days: int):
    """返回 orders, order_items, refunds 三个列表。"""
    end = datetime(2026, 12, 15, 23, 59, 59)
    start = end - timedelta(days=days)
    span = int((end - start).total_seconds())

    sku_by_shop: dict[int, list] = {}
    for s in skus:
        sku_by_shop.setdefault(s["shop_id"], []).append(s)

    cat_refund = {c[0]: c[3] for c in CATEGORIES}

    orders, items, refunds = [], [], []
    item_id = 0
    refund_id = 5000000

    for oid in range(1, n_orders + 1):
        shop = shops[rng.randrange(len(shops))]
        cand = sku_by_shop[shop["shop_id"]]
        created = start + timedelta(seconds=rng.randrange(span))
        # 大促日（每 30 天最后 3 天）单量更高、买家更集中
        if created.day in (28, 29, 30) and rng.random() < 0.35:
            created = created.replace(day=min(28, created.day))

        n_item = 1 if rng.random() < 0.72 else (2 if rng.random() < 0.85 else 3)
        total = 0
        picked = []
        for _ in range(n_item):
            sku = cand[rng.randrange(len(cand))]
            qty = 1 if rng.random() < 0.88 else rng.randint(2, 3)
            item_id += 1
            items.append((item_id, oid, sku["sku_id"], qty, sku["price_cents"]))
            total += sku["price_cents"] * qty
            picked.append(sku)

        status = rng.choices([1, 2, 3, 4, 5], weights=[10, 12, 8, 62, 8])[0]
        paid_at = None
        if status in (2, 3, 4):
            paid_at = (created + timedelta(seconds=rng.randint(30, 3600))).strftime("%Y-%m-%d %H:%M:%S")
        pay_amount = total if status in (2, 3, 4) else 0
        orders.append((
            oid, shop["shop_id"], rng.randint(10000, 26000), status,
            pay_amount, created.strftime("%Y-%m-%d %H:%M:%S"), paid_at,
        ))

        if status in (3, 4):
            if rng.random() < cat_refund[picked[0]["category"]]:
                sku = picked[0]
                refund_id += 1
                reason = rng.choices([1, 2, 3, 4, 5], weights=[30, 26, 18, 14, 12])[0]
                refunds.append((
                    refund_id, oid, sku["sku_id"], reason,
                    int(sku["price_cents"] * rng.uniform(0.4, 1.0)),
                    (created + timedelta(days=rng.randint(1, 20))).strftime("%Y-%m-%d %H:%M:%S"),
                ))
    return orders, items, refunds


def build_traffic(rng: random.Random, shops, skus, days: int):
    end = datetime(2026, 12, 15).date()
    rows = []
    for d in range(days):
        day = end - timedelta(days=d)
        weekend_boost = 1.35 if day.weekday() >= 5 else 1.0
        for sku in skus:
            base = max(1, int(sku["stock"] / 20) + 3)
            uv = max(0, int(base * rng.uniform(0.4, 2.2) * weekend_boost))
            pv = int(uv * rng.uniform(1.2, 2.6))
            add_cart = int(uv * rng.uniform(0.03, 0.12))
            gmv = int(add_cart * rng.uniform(0.15, 0.55) * sku["price_cents"])
            rows.append((day.strftime("%Y-%m-%d"), sku["shop_id"], sku["sku_id"], uv, pv, add_cart, gmv))
    return rows


TABLES = ["shops", "skus", "orders", "order_items", "refunds", "traffic_daily"]



def write_csv(path: str, table: str, header, rows):
    fp = os.path.join(path, f"{table}.csv")
    with open(fp, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    print(f"  {fp:<46} {len(rows):>9,} 行")


def load_mysql(args, datasets):
    try:
        import pymysql
    except ImportError:
        sys.exit("缺 pymysql：pip install pymysql")

    conn = pymysql.connect(
        host=args.host, port=args.port, user=args.user, password=args.password,
        database=args.db, charset="utf8mb4", autocommit=False,
        connect_timeout=10, read_timeout=600, write_timeout=600,
    )
    headers = {
        "shops": "(shop_id, shop_name, region, category, open_date)",
        "skus": "(sku_id, shop_id, title, category, price_cents, cost_cents, stock, created_at)",
        "orders": "(order_id, shop_id, buyer_id, status, pay_amount_cents, created_at, paid_at)",
        "order_items": "(item_id, order_id, sku_id, qty, unit_price_cents)",
        "refunds": "(refund_id, order_id, sku_id, reason_code, amount_cents, created_at)",
        "traffic_daily": "(stat_date, shop_id, sku_id, uv, pv, add_cart, gmv_cents)",
    }
    if getattr(args, "truncate", False):
        with conn.cursor() as cur:
            cur.execute("SET FOREIGN_KEY_CHECKS=0")
            for t in TABLES:
                cur.execute(f"TRUNCATE TABLE {t}")
            cur.execute("SET FOREIGN_KEY_CHECKS=1")
        conn.commit()
        print("  已清空六张表（--truncate）")

    try:
        with conn.cursor() as cur:
            for t in TABLES:
                rows = datasets[t]
                if not rows:
                    continue
                ph = ",".join(["%s"] * len(rows[0]))
                sql = f"INSERT INTO {t} {headers[t]} VALUES ({ph})"
                batch = args.batch
                for i in range(0, len(rows), batch):
                    cur.executemany(sql, rows[i:i + batch])
                    print(f"  {t}: {min(i + batch, len(rows)):,}/{len(rows):,}", end="\r")
                print(f"  {t}: {len(rows):,} 行 完成{' ' * 20}")
            conn.commit()
        with conn.cursor() as cur:
            for t in TABLES:
                cur.execute(f"SELECT COUNT(*) FROM {t}")
                print(f"  校验 {t:<14} {cur.fetchone()[0]:>9,}")
    except pymysql.err.IntegrityError as e:
        print(f"\n灌数中断：{e}")
        print("原因：库里已有同主键的数据（重复灌数就是这个错）。二选一：")
        print("  A. 先重建表：mysql -h 127.0.0.1 -u root < sql/01-schema.sql")
        print("  B. 让脚本自己清空：python3 scripts/gen_data.py --load --truncate ...")
        sys.exit(2)
    finally:
        conn.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="./gen", help="CSV 输出目录")
    ap.add_argument("--orders", type=int, default=120000)
    ap.add_argument("--days", type=int, default=90)
    ap.add_argument("--seed", type=int, default=20261216)
    ap.add_argument("--load", action="store_true", help="灌进 MySQL（同时也会出 CSV）")
    ap.add_argument("--host"); ap.add_argument("--port", type=int, default=3306)
    ap.add_argument("--user"); ap.add_argument("--password"); ap.add_argument("--db", default="merchant_ops")
    ap.add_argument("--batch", type=int, default=2000)
    ap.add_argument("--truncate", action="store_true",
                    help="灌数前先清空六张表（重复灌数不必先执行 01-schema.sql）")
    args = ap.parse_args()

    rng = random.Random(args.seed)
    print(f"造数：orders={args.orders:,} days={args.days} seed={args.seed}")
    shops = build_shops(rng)
    skus = build_skus(rng, shops)
    orders, items, refunds = build_orders(rng, shops, skus, args.orders, args.days)
    traffic = build_traffic(rng, shops, skus, args.days)

    datasets = {
        "shops": [(s["shop_id"], s["shop_name"], s["region"], s["category"], s["open_date"]) for s in shops],
        "skus": [(s["sku_id"], s["shop_id"], s["title"], s["category"],
                  s["price_cents"], s["cost_cents"], s["stock"], s["created_at"]) for s in skus],
        "orders": orders,
        "order_items": items,
        "refunds": refunds,
        "traffic_daily": traffic,
    }

    os.makedirs(args.out, exist_ok=True)
    heads = {
        "shops": ["shop_id", "shop_name", "region", "category", "open_date"],
        "skus": ["sku_id", "shop_id", "title", "category", "price_cents", "cost_cents", "stock", "created_at"],
        "orders": ["order_id", "shop_id", "buyer_id", "status", "pay_amount_cents", "created_at", "paid_at"],
        "order_items": ["item_id", "order_id", "sku_id", "qty", "unit_price_cents"],
        "refunds": ["refund_id", "order_id", "sku_id", "reason_code", "amount_cents", "created_at"],
        "traffic_daily": ["stat_date", "shop_id", "sku_id", "uv", "pv", "add_cart", "gmv_cents"],
    }
    print(f"输出 CSV 到 {os.path.abspath(args.out)}")
    for t in TABLES:
        write_csv(args.out, t, heads[t], datasets[t])

    print("\n数据画像（写进 assets/01-数据盘点.md 用）")
    paid = [o for o in orders if o[3] in (2, 3, 4)]
    gmv = sum(o[4] for o in paid) / 100
    print(f"  店铺 {len(shops)} 家 / SKU {len(skus)} 个 / 订单 {len(orders):,} 单")
    print(f"  已支付订单 {len(paid):,} 单，GMV {gmv:,.0f} 元，客单价 {gmv / max(1, len(paid)):,.0f} 元")
    print(f"  订单明细 {len(items):,} 行，平均 {len(items) / max(1, len(orders)):.2f} 件/单")
    print(f"  退款单 {len(refunds):,} 单，退款率 {len(refunds) / max(1, len(paid)) * 100:.2f}%")
    print(f"  流量日表 {len(traffic):,} 行（{args.days} 天 × {len(skus)} SKU）")

    if args.load:
        if not (args.host and args.user is not None):
            sys.exit("--load 需要 --host --user --password")
        print("\n开始灌数（先确保已执行 sql/01-schema.sql）")
        load_mysql(args, datasets)
        print("灌数完成")


if __name__ == "__main__":
    main()