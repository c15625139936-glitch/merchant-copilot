#!/usr/bin/env python3
"""商家经营 Copilot · MCP server（stdio）

只读工具两个：query_shop_metrics、fetch_reviews。
数据全部来自 mock_data/，不含任何真实客户信息。

本地自测：
    printf '%s\\n' \
      '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' \
      '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' \
      '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"query_shop_metrics","arguments":{"shop_id":"demo-shop","days":7}}}' \
      | python3 server.py
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "mock_data")

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "merchant-copilot-mcp", "version": "0.1.0"}


def _load(name: str) -> dict:
    with open(os.path.join(DATA, name), encoding="utf-8") as f:
        return json.load(f)


TOOLS = [
    {
        "name": "query_shop_metrics",
        "description": "查询店铺日粒度经营指标（GMV、订单、买家、退款、访客）。只读。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "shop_id": {"type": "string", "description": "店铺 ID，示例 demo-shop"},
                "days": {"type": "integer", "default": 7, "minimum": 1, "maximum": 90},
            },
            "required": ["shop_id"],
        },
    },
    {
        "name": "fetch_reviews",
        "description": "拉取评价明细（已脱敏，只含评价类别、严重度、评分）。只读。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "shop_id": {"type": "string"},
                "rating_max": {"type": "integer", "default": 3, "minimum": 1, "maximum": 5},
                "limit": {"type": "integer", "default": 50, "minimum": 1, "maximum": 200},
            },
            "required": ["shop_id"],
        },
    },
]


def query_shop_metrics(args: dict) -> dict:
    shop_id = args.get("shop_id", "")
    days = int(args.get("days", 7))
    shops = _load("shop_daily.json")
    if shop_id not in shops:
        raise ValueError(f"未知 shop_id：{shop_id}。可用示例：{', '.join(shops)}")
    rows = shops[shop_id][-days:]
    total = {
        "gmv": round(sum(r["gmv"] for r in rows), 2),
        "orders": sum(r["orders"] for r in rows),
        "buyers": sum(r["buyers"] for r in rows),
        "refund_amount": round(sum(r["refund_amount"] for r in rows), 2),
        "visitors": sum(r["visitors"] for r in rows),
    }
    total["refund_rate"] = (
        round(total["refund_amount"] / total["gmv"], 4) if total["gmv"] else 0.0
    )
    total["conversion_rate"] = (
        round(total["orders"] / total["visitors"], 4) if total["visitors"] else 0.0
    )
    return {"shop_id": shop_id, "days": days, "summary": total, "daily": rows}


def fetch_reviews(args: dict) -> dict:
    shop_id = args.get("shop_id", "")
    rating_max = int(args.get("rating_max", 3))
    limit = int(args.get("limit", 50))
    data = _load("reviews.json")
    if shop_id not in data:
        raise ValueError(f"未知 shop_id：{shop_id}。可用示例：{', '.join(data)}")
    rows = [r for r in data[shop_id] if r["rating"] <= rating_max][:limit]
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["category"]] = counts.get(r["category"], 0) + 1
    return {
        "shop_id": shop_id,
        "count": len(rows),
        "category_distribution": dict(
            sorted(counts.items(), key=lambda kv: kv[1], reverse=True)
        ),
        "reviews": rows,
        "note": "已脱敏，不含买家昵称、联系方式与订单号原文",
    }


HANDLERS = {"query_shop_metrics": query_shop_metrics, "fetch_reviews": fetch_reviews}


def handle(req: dict) -> dict | None:
    method = req.get("method")
    req_id = req.get("id")

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = req.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        handler = HANDLERS.get(name)
        if not handler:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"未知工具：{name}"},
            }
        try:
            payload = handler(args)
        except Exception as exc:  # noqa: BLE001
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "isError": True,
                    "content": [{"type": "text", "text": f"调用失败：{exc}"}],
                },
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "isError": False,
                "content": [
                    {"type": "text", "text": json.dumps(payload, ensure_ascii=False)}
                ],
            },
        }
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"未实现的方法：{method}"},
    }


def main() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            sys.stdout.write(
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": "JSON 解析失败"},
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )
            sys.stdout.flush()
            continue
        resp = handle(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())