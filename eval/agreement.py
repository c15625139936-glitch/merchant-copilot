#!/usr/bin/env python3
"""计算人工标注与裁判分的一致率。

用法：python3 eval/agreement.py
读 eval/annotation.csv 的 human_score 与 judge_score 两列。
"""
import csv
from pathlib import Path

def main():
    rows = [r for r in csv.DictReader(open("eval/annotation.csv", encoding="utf-8-sig")) if r["human_score"].strip()]
    if not rows:
        raise SystemExit("annotation.csv 里 human_score 还是空的，先人工打标")
    n = len(rows)
    same = 0; both = []
    for r in rows:
        h, j = float(r["human_score"]), float(r["judge_score"])
        same += abs(h - j) < 1e-9
        both.append((h >= 0.5, j >= 0.5))
    agree2 = sum(1 for h, j in both if h == j) / n
    po = agree2
    ph = sum(1 for h, _ in both if h) / n
    pj = sum(1 for _, j in both if j) / n
    pe = ph * pj + (1 - ph) * (1 - pj)
    kappa = (po - pe) / (1 - pe) if pe != 1 else 1.0
    print(f"人工样本 {n} 条")
    print(f"三档完全一致 {same}/{n} = {same / n:.0%}")
    print(f"通过与否一致 {agree2:.0%}，Cohen's kappa = {kappa:.2f}")
    bad = [(r["id"], r["human_score"], r["judge_score"], r["query"]) for r in rows
           if abs(float(r["human_score"]) - float(r["judge_score"])) > 1e-9]
    if bad:
        print("\n不一致条目（人工 / 裁判）：")
        for b in bad:
            print(f"  {b[0]}  {b[1]} / {b[2]}  {b[3][:26]}")

if __name__ == "__main__":
    main()
