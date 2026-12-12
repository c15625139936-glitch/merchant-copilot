#!/usr/bin/env python3
"""从 ADP 导出的评测 xlsx 生成人工标注表：裁判分已填好，人工列留空。

用法：python3 eval/make_annotation.py ~/Downloads/xxx.xlsx
输出：eval/annotation.csv
"""
import csv, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from xlsx_lite import read_all

def main():
    if len(sys.argv) < 2:
        sys.exit("用法：python3 eval/make_annotation.py <导出的 xlsx>")
    sheets = read_all(Path(sys.argv[1]).expanduser())
    rows = sheets.get("执行记录") or list(sheets.values())[-1]
    head = [str(c or "") for c in rows[0]]

    def col(*keys):
        for i, h in enumerate(head):
            if any(k in h for k in keys):
                return i
        return None

    qi, ri, si, wi = col("query"), col("智能体回复", "应用输出"), col("分数"), col("原因")

    # 参考答案：按顺序从评测集里取，人工打标时必须看到要点清单
    refs = []
    ref_path = Path("eval/adp_eval_qa20.csv")
    if ref_path.exists():
        refs = [r["reference_output"] for r in csv.DictReader(ref_path.open(encoding="utf-8-sig"))]

    out = []
    for i, r in enumerate([x for x in rows[1:] if x and x[qi]], 1):
        out.append({
            "id": f"E{i:03d}",
            "query": str(r[qi]).strip(),
            "reference": refs[i - 1] if i <= len(refs) else "",
            "reply": " ".join(str(r[ri] or "").split()),
            "judge_score": r[si],
            "judge_reason": " ".join(str(r[wi] or "").split()),
            "human_score": "",
            "human_note": "",
        })
    p = Path("eval/annotation.csv")
    with p.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out[0]))
        w.writeheader(); w.writerows(out)
    print(f"已生成 {p}（{len(out)} 条），human_score 列填 1 / 0.5 / 0")

if __name__ == "__main__":
    main()
