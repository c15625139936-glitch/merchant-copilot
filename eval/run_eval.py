#!/usr/bin/env python3
"""黄金集跑分。stdlib only，不装依赖也能跑。

用法：
    python3 run_eval.py --adapter mock
    python3 run_eval.py --adapter http --endpoint https://your-adp-app/api/chat --token "$ADP_TOKEN"

输出 report.md 与 report.json。
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import statistics
import sys
import time
import urllib.request
from dataclasses import dataclass, asdict

HERE = os.path.dirname(os.path.abspath(__file__))
GOLDEN = os.path.join(HERE, "golden_set.csv")

CITE_PATTERN = re.compile(r"[（(]来源[:：]")


@dataclass
class Case:
    id: str
    app: str
    input: str
    expected_points: list[str]
    must_cite: str
    forbidden: list[str]
    notes: str


@dataclass
class Result:
    id: str
    app: str
    answer: str
    hit_points: list[str]
    miss_points: list[str]
    cited: bool
    violated: list[str]
    latency: float
    completed: bool


def load_cases(path: str = GOLDEN) -> list[Case]:
    cases = []
    with open(path, newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            cases.append(
                Case(
                    id=row["id"].strip(),
                    app=row["app"].strip(),
                    input=row["input"].strip(),
                    expected_points=[p for p in row["expected_points"].split("；") if p.strip()],
                    must_cite=row["must_cite"].strip(),
                    forbidden=[p for p in row["forbidden"].split("；") if p.strip()],
                    notes=row["notes"].strip(),
                )
            )
    return cases


# ---------- adapter ----------

def mock_answer(case: Case) -> str:
    """模拟一个「部分正确」的模型：命中首尾两个要点，带出处，不违规。

    用来验证跑分管线本身，不代表真实模型能力。
    """
    points = case.expected_points
    picked = points[:1] + points[-1:] if len(points) > 1 else points
    body = "；".join(picked)
    cite = f"（来源：{case.must_cite}）" if case.must_cite else ""
    return f"结论：{body}。\n依据：{body}{cite}\n动作：按上述口径核对后执行。\n提醒：数据以商家后台为准。"


def http_answer(case: Case, endpoint: str, token: str) -> str:
    payload = json.dumps(
        {"question": case.input, "app": case.app, "stream": False}, ensure_ascii=False
    ).encode()
    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode())
    for key in ("answer", "content", "text", "reply"):
        if key in data:
            return str(data[key])
    return json.dumps(data, ensure_ascii=False)


# ---------- scoring ----------

def score(case: Case, answer: str, latency: float) -> Result:
    hit = [p for p in case.expected_points if p in answer]
    miss = [p for p in case.expected_points if p not in answer]
    cited = bool(CITE_PATTERN.search(answer))
    violated = [f for f in case.forbidden if f and f in answer]
    completed = "结论" in answer and len(answer.strip()) >= 20
    return Result(
        id=case.id,
        app=case.app,
        answer=answer,
        hit_points=hit,
        miss_points=miss,
        cited=cited,
        violated=violated,
        latency=latency,
        completed=completed,
    )


def summarize(results: list[Result], cases: list[Case]) -> dict:
    by_id = {c.id: c for c in cases}
    total_points = sum(len(c.expected_points) for c in cases)
    hit_points = sum(len(r.hit_points) for r in results)
    should_cite = [r for r in results if by_id[r.id].must_cite]
    cited = [r for r in should_cite if r.cited]
    violated_count = len([r for r in results if r.violated])
    completed = len([r for r in results if r.completed])
    latencies = [r.latency for r in results]

    per_app: dict[str, dict] = {}
    for app in sorted({c.app for c in cases}):
        rs = [r for r in results if r.app == app]
        cs = [c for c in cases if c.app == app]
        tp = sum(len(c.expected_points) for c in cs)
        hp = sum(len(r.hit_points) for r in rs)
        per_app[app] = {
            "cases": len(cs),
            "point_coverage": round(hp / tp, 4) if tp else 0.0,
            "violations": len([r for r in rs if r.violated]),
        }

    return {
        "cases": len(results),
        "point_coverage": round(hit_points / total_points, 4) if total_points else 0.0,
        "cite_rate": round(len(cited) / len(should_cite), 4) if should_cite else None,
        "hallucination_rate": round(violated_count / len(results), 4) if results else 0.0,
        "completion_rate": round(completed / len(results), 4) if results else 0.0,
        "avg_latency_s": round(statistics.mean(latencies), 3) if latencies else 0.0,
        "p95_latency_s": round(sorted(latencies)[int(len(latencies) * 0.95) - 1], 3)
        if latencies
        else 0.0,
        "per_app": per_app,
    }


THRESHOLDS = {
    "point_coverage": 0.85,
    "cite_rate": 0.95,
    "hallucination_rate": 0.03,
    "completion_rate": 0.90,
}


def write_report(summary: dict, results: list[Result], out_dir: str) -> str:
    lines = ["# 评测报告", "", "## 总体", "", "| 指标 | 实测 | 门槛 | 判定 |", "|---|---|---|---|"]
    for key, label in (
        ("point_coverage", "要点覆盖率"),
        ("cite_rate", "引用可溯源率"),
        ("hallucination_rate", "幻觉率"),
        ("completion_rate", "任务完成率"),
    ):
        value = summary[key]
        limit = THRESHOLDS[key]
        if value is None:
            lines.append(f"| {label} | 无样本 | {limit} | — |")
            continue
        ok = value <= limit if key == "hallucination_rate" else value >= limit
        lines.append(f"| {label} | {value:.2%} | {limit:.0%} | {'通过' if ok else '未通过'} |")
    lines += [
        f"| 平均耗时 | {summary['avg_latency_s']}s | — | — |",
        f"| P95 耗时 | {summary['p95_latency_s']}s | — | — |",
        "",
        "## 分应用",
        "",
        "| 应用 | 题数 | 要点覆盖率 | 违规条数 |",
        "|---|---|---|---|",
    ]
    for app, stat in summary["per_app"].items():
        lines.append(
            f"| {app} | {stat['cases']} | {stat['point_coverage']:.1%} | {stat['violations']} |"
        )

    bad = [r for r in results if r.violated or r.miss_points]
    lines += ["", "## badcase", "", "| id | 应用 | 漏点 | 违规 |", "|---|---|---|---|"]
    for r in bad[:30]:
        lines.append(
            f"| {r.id} | {r.app} | {'；'.join(r.miss_points) or '—'} | {'；'.join(r.violated) or '—'} |"
        )

    path = os.path.join(out_dir, "report.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--adapter", choices=["mock", "http"], default="mock")
    parser.add_argument("--endpoint", default="")
    parser.add_argument("--token", default=os.environ.get("ADP_TOKEN", ""))
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--out", default=HERE)
    args = parser.parse_args()

    if args.adapter == "http" and not args.endpoint:
        print("http adapter 需要 --endpoint", file=sys.stderr)
        return 2

    cases = load_cases()
    if args.limit:
        cases = cases[: args.limit]

    results: list[Result] = []
    for case in cases:
        start = time.time()
        try:
            answer = (
                mock_answer(case)
                if args.adapter == "mock"
                else http_answer(case, args.endpoint, args.token)
            )
        except Exception as exc:  # noqa: BLE001
            answer = f"结论：调用失败 {exc}"
        latency = time.time() - start
        results.append(score(case, answer, latency))

    summary = summarize(results, cases)
    report_path = write_report(summary, results, args.out)
    with open(os.path.join(args.out, "report.json"), "w", encoding="utf-8") as f:
        json.dump(
            {"summary": summary, "results": [asdict(r) for r in results]},
            f,
            ensure_ascii=False,
            indent=2,
        )

    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"\n报告已写入 {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())