#!/usr/bin/env python3
"""把 ADP 导出的评测结果 xlsx 汇总成一张表 + 失分归因。

用法：python3 eval/summarize_eval.py ~/Downloads/PROD-经营问答助手-xxxx.xlsx
"""
import sys, re
from pathlib import Path
import openpyxl

FALLBACK = ("没有找到依据", "没有收录", "未收录", "无法确认依据")


def load(path):
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb["执行记录"] if "执行记录" in wb.sheetnames else wb.worksheets[-1]
    rows = list(ws.iter_rows(values_only=True))
    head = [str(c or "") for c in rows[0]]

    def col(*keys):
        for i, h in enumerate(head):
            if any(k in h for k in keys):
                return i
        return None

    idx = {
        "query": col("query"),
        "reply": col("智能体回复", "应用输出", "回复"),
        "score": col("分数"),
        "pass": col("是否通过"),
        "reason": col("原因"),
    }
    out = []
    for r in rows[1:]:
        if not r or not r[idx["query"]]:
            continue
        try:
            score = float(r[idx["score"]])
        except (TypeError, ValueError):
            score = 0.0
        out.append({
            "query": str(r[idx["query"]]).strip(),
            "reply": str(r[idx["reply"]] or ""),
            "score": score,
            "pass": str(r[idx["pass"]] or ""),
            "reason": str(r[idx["reason"]] or "").replace("\n", " "),
        })
    return out


def diagnose(item):
    if item["score"] >= 0.99:
        return "满分"
    if any(k in item["reply"] for k in FALLBACK):
        return "兜底话术（检索未命中）"
    r = item["reason"]
    bad = []
    if re.search(r"要点覆盖[^。]{0,80}?记\s*0", r):
        bad.append("要点缺失")
    if re.search(r"引用[^。]{0,80}?记\s*0", r):
        bad.append("引用缺失")
    if re.search(r"禁止项[^。]{0,80}?记\s*0", r):
        bad.append("禁止项")
    return "、".join(bad) or "裁判或内容其他问题"


def main():
    if len(sys.argv) < 2:
        sys.exit("用法：python3 eval/summarize_eval.py <导出的 xlsx>")
    path = Path(sys.argv[1]).expanduser()
    items = load(path)
    if not items:
        sys.exit("没读到执行记录，确认导出的文件和工作表名")

    n = len(items)
    avg = sum(i["score"] for i in items) / n
    passed = sum(1 for i in items if i["pass"].upper() in ("PASSED", "通过", "是") or i["score"] >= 0.5)
    full = sum(1 for i in items if i["score"] >= 0.99)
    half = sum(1 for i in items if 0 < i["score"] < 0.99)
    zero = n - full - half

    print(f"样本 {n} 条｜平均 {avg:.2f}｜通过率 {passed / n:.0%}｜满分 {full}｜部分满足 {half}｜不可用 {zero}\n")
    print("| # | 得分 | 问题 | 归因 |")
    print("|---|---|---|---|")
    for i, it in enumerate(items, 1):
        flag = "✅" if it["score"] >= 0.99 else ("🟡" if it["score"] > 0 else "❌")
        q = it["query"] if len(it["query"]) <= 22 else it["query"][:22] + "…"
        print(f"| {i} | {flag} {it['score']:.2f} | {q} | {diagnose(it)} |")

    bad = [it for it in items if it["score"] < 0.99]
    fb = [it for it in bad if diagnose(it).startswith("兜底")]
    if fb:
        print(f"\n兜底话术 {len(fb)} 条，逐条问题：")
        for it in fb:
            print(f"  - {it['query']}")
    print(f"\n未满分 {len(bad)} 条，其中兜底 {len(fb)} 条、其余 {len(bad) - len(fb)} 条")


if __name__ == "__main__":
    main()
