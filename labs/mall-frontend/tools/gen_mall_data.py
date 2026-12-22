#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成云栖生活 mall 项目样例数据（确定性，seed 固定）。
产物：data/stores.json / products.json / decoration_home.json / coupons.json / edge_cases.json
用法：python3 tools/gen_mall_data.py
"""
import json, random, os
random.seed(20261222)
OUT = os.path.join(os.path.dirname(__file__), "..", "data")

DISTRICTS = ["南山", "福田", "罗湖", "宝安", "龙岗", "龙华", "光明", "坪山", "盐田", "大鹏", "前海", "蛇口"]
stores = []
for i in range(1, 13):
    stores.append({
        "store_id": "S%02d" % i,
        "name": "云栖生活·%s店" % DISTRICTS[i - 1],
        "city": "深圳",
        "lat": round(22.45 + random.uniform(0, 0.35), 6),
        "lng": round(113.85 + random.uniform(0, 0.35), 6),
        "delivery_radius_km": random.choice([3, 5, 5, 8]),
        "biz_type": "直营" if i <= 8 else "加盟",
        "status": "营业" if i != 12 else "装修中",   # S12 边界：不可定店
        "support_pickup": i <= 10,
    })

CATS = [("床品", 399), ("毛巾浴巾", 89), ("香薰", 159), ("抱枕", 129), ("餐厨", 199), ("收纳", 149), ("窗帘", 599), ("地毯", 459)]
products = []
for idx, (cat, base) in enumerate(CATS, start=1):
    spu = "SPU%02d" % idx
    skus = []
    for k in range(random.choice([2, 3])):
        skus.append({
            "sku_id": "SKU%02d%02d" % (idx, k + 1),
            "spec": ["米白/1.5m", "雾灰/1.8m", "燕麦/2.0m"][k],
            "price": base + k * 50,
            "stock_total": (0 if (idx == 4 and k == 0) else random.choice([60, 120, 240])),  # 全国总库存，SKU0401 强制 0 用于边界
        })
    products.append({
        "spu_id": spu, "name": "%s·云栖系列%d" % (cat, idx), "category": cat,
        "delivery_type": "同城" if idx % 3 else "快递",
        "skus": skus,
    })

decoration = {
    "page_id": "HOME_2026Q4",
    "page_name": "首页",
    "version": 3,
    "pageContentVO": {
        "components": [
            {"id": "c_nav_1", "type": "navigation",
             "props": {"title": "云栖生活", "showBack": False, "backgroundImg": ""}},
            {"id": "c_banner_1", "type": "banner", "props": {"height": 320, "autoplay": True,
             "items": [{"img": "https://cdn.example.com/b1.jpg", "link": "/pages/activity/live"}]}},
            {"id": "c_coupon_1", "type": "coupon", "props": {"templateIds": ["CP_FULL_100", "CP_DISCOUNT_9"]}},
            {"id": "c_goods_1", "type": "goods",
             "props": {"mode": "waterfall", "spuIds": ["SPU01", "SPU03", "SPU05", "SPU07"], "showStock": True}},
        ],
        "extrenJson": "{}"
    }
}

coupons = [
    {"template_id": "CP_FULL_100", "productCode": "FULL_CUT", "name": "满300减50", "type": "满减", "threshold": 300, "value": 50},
    {"template_id": "CP_DISCOUNT_9", "productCode": "DISCOUNT", "name": "9折券", "type": "折扣", "rate": 0.9, "maxDiscount": 80},
    {"template_id": "CP_FREIGHT", "productCode": "FREIGHT", "name": "免运费券", "type": "运费", "value": 12},
    {"template_id": "CP_GIFT", "productCode": "GIFT", "name": "赠香薰小样", "type": "赠品", "sku": "GIFT01"},
]

edge_cases = [
    {"case_id": "E01", "scene": "sku 被删除", "trigger": "商详接口 404/goods 不存在", "expect": "触发 onError 展示兜底页"},
    {"case_id": "E02", "scene": "库存不足", "trigger": "stock_total=0（见 SKU 中 stock_total=0 的条目）", "expect": "商详置灰 + 加购拦截"},
    {"case_id": "E03", "scene": "超出门店配送范围", "trigger": "地址距离 > delivery_radius_km", "expect": "商详报错 → 兜底页 + 引导切店"},
    {"case_id": "E04", "scene": "定店门店装修中", "trigger": "stores[S12].status=装修中", "expect": "跳过该店，按次级规则定店"},
    {"case_id": "E05", "scene": "券过期", "trigger": "结算时券已过有效期", "expect": "自动取消勾选 + toast，不阻断下单"},
    {"case_id": "E06", "scene": "地址不支持配送", "trigger": "地址不在任何门店半径内", "expect": "拉起重选地址弹窗"},
    {"case_id": "E07", "scene": "起购/限购冲突", "trigger": "加购数量 < 起购数 或 > 限购数", "expect": "加减按钮拦截 + 提示文案"},
    {"case_id": "E08", "scene": "重复提交订单", "trigger": "连续点击「提交订单」", "expect": "按钮防连击 + 请求幂等键"},
]


# 三层库存（后端课件 2.2：销售库存 = 可售 + 活动；实物库存；预占/扣减）
inventory = []
for st in stores:
    for p in products:
        for sk in p["skus"]:
            physical = sk["stock_total"] // 12 if sk["stock_total"] else 0
            reserved = 1 if physical >= 3 else 0
            activity = 2 if (sk["sku_id"].endswith("01") and physical >= 5) else 0
            inventory.append({
                "store_id": st["store_id"], "sku_id": sk["sku_id"],
                "physical": physical, "reserved": reserved, "activity": activity,
                "available": max(physical - reserved - activity, 0),
                "sync_mode": "流水加减" if st["biz_type"] == "直营" else "设置库存",
            })

os.makedirs(OUT, exist_ok=True)
for name, obj in [("stores", stores), ("products", products), ("decoration_home", decoration),
                  ("coupons", coupons), ("edge_cases", edge_cases), ("inventory", inventory)]:
    with open(os.path.join(OUT, name + ".json"), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    print("写入 data/%s.json" % name)
print("库存记录", len(inventory), "条")
print("门店", len(stores), "门店｜SPU", len(products), "｜SKU", sum(len(p["skus"]) for p in products))
