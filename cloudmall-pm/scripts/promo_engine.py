#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
cloudmall-pm / scripts/promo_engine.py
促销计算引擎 —— 把课件「营促销中心」里那一堆插件（满元满件减 / 满元满件折 / 限时折扣 /
秒杀 / 拼团 / 预售 / 券 / 积分）收敛成四条规则：

    规则 1 同组互斥：exclusive_group 相同的活动，一单只能命中一个
    规则 2 独占优先：stackable=0 的活动一旦命中，其余活动全部失效
    规则 3 计算基数：单品优惠按原价算；订单级优惠按「单品优惠后」的金额算
    规则 4 尾差归位：优惠按行金额比例分摊到分，尾差给金额最大的一行

只依赖标准库，可以直接跑：  python3 promo_engine.py
"""
from decimal import Decimal, ROUND_HALF_UP

D = Decimal
CENT = D("0.01")


def money(x):
    return D(str(x)).quantize(CENT, rounding=ROUND_HALF_UP)


def allocate(total, weights):
    """把 total 按 weights 比例分摊到分，尾差给最大权重那一行。"""
    total = money(total)
    wsum = sum(weights)
    if wsum <= 0 or total == 0:
        return [money(0)] * len(weights)
    out, acc = [], money(0)
    for w in weights:
        part = money(total * D(str(w)) / D(str(wsum)))
        out.append(part)
        acc += part
    diff = total - acc
    if diff != 0:
        idx = max(range(len(weights)), key=lambda i: (weights[i], -i))
        out[idx] = money(out[idx] + diff)
    return out


def _in_scope(promo, merchant_id, sku_id):
    scope = promo.get("scope") or {}
    s = scope.get("scope")
    if s == "PLATFORM":
        return True
    if s == "SHOP":
        return promo.get("merchant_id") == merchant_id
    sku_ids = scope.get("skuIds")
    if sku_ids:
        return sku_id in sku_ids
    return promo.get("merchant_id") in (None, merchant_id)


def _item_discount(promo, line):
    """单品级优惠金额。"""
    t = promo["type"]
    if t == "FLASH_SALE":
        price = D(str(promo["rule"]["flashPrice"]))
        return max(D(0), (D(str(line["unit_price"])) - price) * line["qty"])
    if t == "FULL_DISCOUNT" and (promo.get("scope") or {}).get("scope") == "ITEM":
        rate = D(str(promo["rule"]["rate"]))
        return max(D(0), D(str(line["amount"])) * (1 - rate))
    if t == "GROUP_BUY":
        price = D(str(promo["rule"]["groupPrice"]))
        return max(D(0), (D(str(line["unit_price"])) - price) * line["qty"])
    return D(0)


def _order_discount(promo, base):
    """订单级优惠金额，base 为可用优惠的金额基数。"""
    t, r = promo["type"], promo["rule"]
    if t == "FULL_REDUCE":
        if base >= D(str(r["threshold"])):
            return min(D(str(r["reduce"])), base)
        return D(0)
    if t == "FULL_DISCOUNT" and (promo.get("scope") or {}).get("scope") in ("SHOP", "PLATFORM"):
        rate = D(str(r["rate"]))
        return max(D(0), base * (1 - rate))
    return D(0)


def _pick(cands):
    """同组互斥：先比 priority 降序，再比优惠金额降序。返回命中的唯一一个。"""
    cands = [c for c in cands if c["discount"] > 0]
    if not cands:
        return None
    cands.sort(key=lambda c: (-c["promo"]["priority"], -c["discount"]))
    return cands[0]


def quote(cart_lines, promotions, coupon=None, points_available=0, use_points=0):
    """
    cart_lines: [{"sku_id","merchant_id","qty","unit_price"}]
    promotions: [{"id","merchant_id","type","rule","scope","priority","exclusive_group","stackable"}]
    coupon:     {"id","amount","threshold"} 或 None
    """
    # ---------- 0. 行金额 ----------
    lines = []
    for l in cart_lines:
        amt = money(D(str(l["unit_price"])) * l["qty"])
        lines.append({**l, "amount": amt, "item_discount": money(0), "alloc": money(0)})

    # ---------- 1. 单品级（ITEM 组）----------
    item_group = [p for p in promotions if p["exclusive_group"] == "ITEM"]
    exclusive_hit = None
    for l in lines:
        cands = []
        for p in item_group:
            if not _in_scope(p, l["merchant_id"], l["sku_id"]):
                continue
            d = _item_discount(p, l)
            if d > 0:
                cands.append({"promo": p, "discount": d})
        hit = _pick(cands)
        if hit:
            l["item_discount"] = money(hit["discount"])
            l["item_promo_id"] = hit["promo"]["id"]
            if hit["promo"].get("stackable") == 0:
                exclusive_hit = hit["promo"]["id"]

    # ---------- 2. 订单级：先店铺，再平台 ----------
    shops = {}
    for l in lines:
        shops.setdefault(l["merchant_id"], []).append(l)

    shop_result = {}
    for mid, ls in shops.items():
        base = sum((l["amount"] - l["item_discount"] for l in ls), money(0))
        cands = []
        for p in promotions:
            if p["exclusive_group"] != "ORDER":
                continue
            if exclusive_hit is not None and p["id"] != exclusive_hit and not p.get("stackable"):
                continue
            if (p.get("scope") or {}).get("scope") != "SHOP":
                continue
            if p.get("merchant_id") != mid:
                continue
            d = _order_discount(p, base)
            if d > 0:
                cands.append({"promo": p, "discount": d})
        hit = _pick(cands)
        shop_result[mid] = {"base": base, "promo": hit}

    # ---------- 3. 平台级满减：一笔支付内合并计算，再按店铺基数分摊 ----------
    plat_base = sum((r["base"] - (r["promo"]["discount"] if r["promo"] else 0)
                     for r in shop_result.values()), money(0))
    plat_cands = []
    for p in promotions:
        if p["exclusive_group"] != "ORDER":
            continue
        if (p.get("scope") or {}).get("scope") != "PLATFORM":
            continue
        d = _order_discount(p, plat_base)
        if d > 0:
            plat_cands.append({"promo": p, "discount": d})
    plat_hit = _pick(plat_cands)
    # 分摊基数 = 店铺「单品优惠 + 店铺级优惠」之后的净额（与行级分摊保持同一口径）
    weights = [shop_result[m]["base"] - (shop_result[m]["promo"]["discount"]
                                        if shop_result[m]["promo"] else money(0))
               for m in shops]
    plat_alloc = allocate(plat_hit["discount"] if plat_hit else 0, weights)
    plat_by_mid = dict(zip(shops.keys(), plat_alloc))

    # ---------- 4. 券：按支付总额门槛，再按店铺分摊 ----------
    total_after = plat_base - (plat_hit["discount"] if plat_hit else money(0))
    coupon_amt = money(0)
    if coupon and total_after >= D(str(coupon["threshold"])):
        coupon_amt = min(money(coupon["amount"]), total_after)
    coupon_by_mid = dict(zip(shops.keys(), allocate(coupon_amt, weights)))

    # ---------- 5. 积分抵扣：100 积分 = 1 元，最多抵到 0 元 ----------
    points_cfg = next((p for p in promotions if p["type"] == "POINTS_DEDUCT"), None)
    per_yuan = int(points_cfg["rule"]["pointsPerYuan"]) if points_cfg else 100
    usable_points = min(int(use_points), int(points_available))
    points_amount = money(D(usable_points) / D(per_yuan))
    points_amount = min(points_amount, total_after - coupon_amt)
    if points_amount < 0:
        points_amount = money(0)
    used_points = int((points_amount * per_yuan).quantize(D("1"), rounding=ROUND_HALF_UP))

    # ---------- 6. 汇总到店铺维度 + 行级分摊 ----------
    out_shops = []
    for mid, ls in shops.items():
        r = shop_result[mid]
        shop_promo = r["promo"]["discount"] if r["promo"] else money(0)
        item_disc_total = sum((l["item_discount"] for l in ls), money(0))
        # 订单级优惠（店铺 + 平台 + 券）先按行净额分摊
        order_level = money(shop_promo + plat_by_mid[mid] + coupon_by_mid[mid])
        subtotal = sum((l["amount"] - l["item_discount"] for l in ls), money(0))
        allocs = allocate(order_level, [float(l["amount"] - l["item_discount"]) for l in ls])
        for l, a in zip(ls, allocs):
            # 行级优惠 = 单品优惠 + 订单级分摊（这样 Σ行优惠 = 订单优惠总额）
            l["alloc"] = money(l["item_discount"] + a)
        out_shops.append({
            "merchant_id": mid,
            "shop_promo_id": r["promo"]["promo"]["id"] if r["promo"] else None,
            "goods_amount": sum((l["amount"] for l in ls), money(0)),
            "item_discount": item_disc_total,
            # 按「谁承担」拆开：店铺级和单品级是商家自己出血，平台级和平台券是平台出血
            "shop_promo_amount": shop_promo,
            "platform_amount": money(plat_by_mid[mid]),
            "coupon_amount": money(coupon_by_mid[mid]),
            "promo_amount": money(item_disc_total + order_level),
            "net": money(subtotal - order_level),
            "lines": ls,
        })

    total = sum((s["net"] for s in out_shops), money(0)) - points_amount
    return {
        "shops": out_shops,
        "platform_promo_id": plat_hit["promo"]["id"] if plat_hit else None,
        "platform_amount": plat_hit["discount"] if plat_hit else money(0),
        "platform_by_merchant": {k: money(v) for k, v in plat_by_mid.items()},
        "coupon_amount": coupon_amt,
        "coupon_by_merchant": {k: money(v) for k, v in coupon_by_mid.items()},
        "points_amount": points_amount,
        "points_used": used_points,
        "total": money(total),
    }


# ============================================================
# 自测：4 个场景，覆盖「互斥 / 叠加 / 基数 / 尾差」
# ============================================================
if __name__ == "__main__":
    promos = [
        {"id": 1, "merchant_id": 1, "type": "FULL_REDUCE", "rule": {"threshold": 199, "reduce": 30},
         "scope": {"scope": "SHOP"}, "priority": 100, "exclusive_group": "ORDER", "stackable": 1},
        {"id": 2, "merchant_id": 2, "type": "FULL_DISCOUNT", "rule": {"rate": "0.90"},
         "scope": {"scope": "SHOP"}, "priority": 200, "exclusive_group": "ORDER", "stackable": 1},
        {"id": 3, "merchant_id": 3, "type": "FLASH_SALE", "rule": {"flashPrice": 299},
         "scope": {"skuIds": [8]}, "priority": 300, "exclusive_group": "ITEM", "stackable": 0},
        {"id": 4, "merchant_id": None, "type": "FULL_REDUCE", "rule": {"threshold": 500, "reduce": 80},
         "scope": {"scope": "PLATFORM"}, "priority": 50, "exclusive_group": "ORDER", "stackable": 1},
        {"id": 5, "merchant_id": None, "type": "POINTS_DEDUCT", "rule": {"pointsPerYuan": 100},
         "scope": {"scope": "PLATFORM"}, "priority": 10, "exclusive_group": "NONE", "stackable": 1},
    ]

    print("=== 场景 1：品牌版单店，满 199 减 30 ===")
    r = quote([{"sku_id": 1, "merchant_id": 1, "qty": 3, "unit_price": 79}], promos)
    print(f"  商品 237.00 → 优惠 {r['shops'][0]['promo_amount']} → 实付 {r['total']}（应 207）")

    print("=== 场景 2：平台版合单，秒杀独占 + 平台满减 + 积分 ===")
    cart = [
        {"sku_id": 8, "merchant_id": 3, "qty": 1, "unit_price": 399},   # 秒杀 299
        {"sku_id": 5, "merchant_id": 2, "qty": 2, "unit_price": 168},   # 9 折
        {"sku_id": 3, "merchant_id": 1, "qty": 1, "unit_price": 49},
    ]
    r = quote(cart, promos, coupon={"id": 1, "amount": 15, "threshold": 100},
              points_available=1200, use_points=500)
    for s in r["shops"]:
        print(f"  商家 {s['merchant_id']}: 商品 {s['goods_amount']} 优惠 {s['promo_amount']} 净额 {s['net']}")
    print(f"  平台满减 {r['platform_amount']} 券 {r['coupon_amount']} 积分抵 {r['points_amount']}"
          f"（用 {r['points_used']} 分）")
    print(f"  合计 {r['total']}")

    print("=== 场景 3：分摊尾差（3 行等额，共减 10 元，除不尽）===")
    print("  ", allocate(10, [100, 100, 100]), "→ 合计必须正好 10.00")

    print("=== 场景 4：未达门槛不生效 ===")
    r = quote([{"sku_id": 3, "merchant_id": 1, "qty": 1, "unit_price": 49}], promos)
    print(f"  商品 49.00 → 优惠 {r['shops'][0]['promo_amount']} → 实付 {r['total']}（应 49）")