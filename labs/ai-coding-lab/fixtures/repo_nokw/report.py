"""把一批明细汇总成一行报表。"""
from fmt import fmt_money, fmt_pct


def summarize(rows):
    """rows: [(名称, 金额, 占比)]，返回一行给人看的报表。"""
    total = sum(r[1] for r in rows)
    body = "；".join(f"{name} {fmt_money(amt)}（{fmt_pct(share)}）" for name, amt, share in rows)
    return f"合计 {fmt_money(total)} | {body}"
