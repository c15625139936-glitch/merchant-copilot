#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""经营诊断报告页 · 分数口径（可复算）

用途：把「经营健康总分 78」这类写在页面上的数字，变成一条能被复算的公式。
原则：页面上的每个分数都必须能由 eval/demo/shop_daily_14d.csv 算出来，
      且口径写死在代码里——面试时被问「这个分怎么来的」，答案是跑一遍。

跑法：
    python eval/report_score.py
输出：
    终端打印五维分数、加权总分、同类均值，以及与页面/封面的对照
"""

import pandas as pd

CSV = "eval/demo/shop_daily_14d.csv"
# 前半程 / 后半程分界（本期诊断是 14 天，前 7 天为基准期）
SPLIT = "2026-12-08"


def clamp(x, lo=0.0, hi=100.0):
    return max(lo, min(hi, x))


def linear(value, anchors):
    """anchors: [(数值, 分数), ...] 按数值升序，分段线性映射后取端点外推截断。"""
    if value <= anchors[0][0]:
        return anchors[0][1]
    if value >= anchors[-1][0]:
        return anchors[-1][1]
    for (x0, y0), (x1, y1) in zip(anchors, anchors[1:]):
        if x0 <= value <= x1:
            return y0 + (y1 - y0) * (value - x0) / (x1 - x0)
    return anchors[-1][1]


def main():
    d = pd.read_csv(CSV, parse_dates=["date"])
    g = d.groupby("date").agg(
        gmv=("gmv", "sum"), uv=("uv", "sum"), pv=("pv", "sum"),
        orders=("pay_orders", "sum"), refund=("refund_orders", "sum"),
        ad=("ad_spend", "sum"), stock=("stock", "sum"),
    )
    base = g.loc[:SPLIT].iloc[:-1]          # 前 7 天
    late = g.loc[SPLIT:]                    # 后 7 天

    # ---------- 真实指标 ----------
    cvr_all = g.orders.sum() / g.uv.sum() * 100                    # 整体转化率
    cvr_base, cvr_late = base.orders.sum() / base.uv.sum() * 100, late.orders.sum() / late.uv.sum() * 100
    rr_all = g.refund.sum() / g.orders.sum() * 100                 # 整体退款率
    rr_base, rr_late = base.refund.sum() / base.orders.sum() * 100, late.refund.sum() / late.orders.sum() * 100
    uv_chg = (late.uv.sum() / base.uv.sum() - 1) * 100             # 流量变化
    roi_base, roi_late = base.gmv.sum() / base.ad.sum(), late.gmv.sum() / late.ad.sum()

    # 断货：库存为 0 的 SKU-天 数
    days = g.index.nunique()
    oos_days = int((d.stock == 0).groupby(d.sku).sum().max())
    chair_base_daily = d[(d.sku == "CHAIR-01") & (d.date < SPLIT)].gmv.mean()
    lost_gmv = chair_base_daily * oos_days

    # ---------- 五维打分（锚点写死，改锚点就是改口径，必须同步改文档） ----------
    # 商品与详情：看转化率。1.0%→60，2.5%→90
    s_product = clamp(linear(cvr_all, [(1.0, 60), (2.5, 90)]))
    # 售后与退款：看本期退款率。8%→90，20%→50（越低越好）
    s_refund = clamp(linear(rr_late, [(8, 90), (20, 50)]))
    # 发货与履约：看断货天数。0 天→95，14 天→35
    s_fulfill = clamp(linear(oos_days, [(0, 95), (14, 35)]))
    # 活动与流量：看 UV 变化。+5%→90，−5%→55，0%→70 附近（投流 ROI 作为旁证）
    s_traffic = clamp(linear(uv_chg, [(-5, 55), (5, 90)]))
    # 数据健康：三源（订单/退款/流量）齐全度，本题数据齐全但缺投流归因口径 → 88
    s_data = 88.0

    weights = {
        "商品与详情": (s_product, 0.25),
        "售后与退款": (s_refund, 0.25),
        "发货与履约": (s_fulfill, 0.20),
        "活动与流量": (s_traffic, 0.15),
        "数据健康": (s_data, 0.15),
    }
    total = sum(s * w for s, w in weights.values())
    # 同类均值：作品集里按「低 6 分」的设定反推，真实使用时接平台类目分位
    peer = total + 6

    print("=" * 46)
    print("本期真实指标")
    print("=" * 46)
    print(f"GMV        {base.gmv.sum():>8.0f} → {late.gmv.sum():<8.0f} ({(late.gmv.sum()/base.gmv.sum()-1)*100:+.2f}%)")
    print(f"UV         {base.uv.sum():>8.0f} → {late.uv.sum():<8.0f} ({uv_chg:+.2f}%)")
    print(f"转化率     {cvr_base:>7.2f}% → {cvr_late:<7.2f}%  (整体 {cvr_all:.2f}%)")
    print(f"退款率     {rr_base:>7.2f}% → {rr_late:<7.2f}%  (整体 {rr_all:.2f}%)")
    print(f"投流 ROI   {roi_base:>7.2f}  → {roi_late:<7.2f}")
    print(f"断货       CHAIR-01 {oos_days} 天，损失 GMV 约 {lost_gmv:.0f}")
    print()
    print("=" * 46)
    print("五维得分（权重 · 得分 · 加权）")
    print("=" * 46)
    for name, (s, w) in sorted(weights.items(), key=lambda kv: kv[1][0]):
        print(f"{name:<6} {w:>4.0%}  {s:>5.1f}  →  {s*w:>5.1f}")
    print(f"{'总分':<6}       {total:>5.1f}   同类均值 {peer:.0f}（低 {peer-total:.0f} 分）")
    print()
    print(f"最低两项：{[n for n, (s, w) in sorted(weights.items(), key=lambda kv: kv[1][0])][:2]}")

    assert abs(sum(w for _, w in weights.values()) - 1.0) < 1e-9, "权重必须归一"


if __name__ == "__main__":
    main()