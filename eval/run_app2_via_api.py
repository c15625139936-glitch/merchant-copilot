#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""应用 2（TEST-差评洞察流水线）· 经 ADP 对话接口取回复

背景：平台体验页与评测通道返回的 Contents 恒为空（见 docs/08 第九节），
工作流本身执行成功，所以改用 API 直连，拿工作流原始输出。

用法（在仓库根目录）：

    ADP_APP_KEY=你的AppKey python3 eval/run_app2_via_api.py

可选环境变量：

    ADP_SSE_URL   对话接口地址，默认取 DEFAULT_URL，需按接口文档核对
    ADP_APP_ID    应用 ID，默认见 DEFAULT_APP_ID
    ADP_IN        评测集路径，默认 eval/adp_eval_app2.csv
    ADP_OUT       输出路径，默认 eval/app2_api_raw.csv
    ADP_DRY       设为 1 时只打印第一个请求体，不发请求

输出：csv，两列 —— query, response。供人工/裁判评分使用。
"""

import csv
import io
import json
import os
import sys
import time
import urllib.request

# ---- 待按接口文档核对的三处 ----------------------------------------------
DEFAULT_URL = ""  # TODO: 填接口文档里的 POST 地址
DEFAULT_APP_ID = "2131811900559413504"  # 从应用页 URL 的 appId 参数取得
SPACE_ID = "default_space"

# 请求体结构。腾讯云 ADP 对话接口通常形如：
#   {"AppId": ..., "SessionId": ..., "Contents": [{"Type": "text", "Text": ...}]}
# 字段名大小写以文档为准，改这里即可。
def build_payload(app_id, session_id, text):
    return {
        "AppId": app_id,
        "SessionId": session_id,
        "Contents": [{"Type": "text", "Text": text}],
    }


def build_headers(app_key):
    return {
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "Authorization": "Bearer %s" % app_key,
    }
# ------------------------------------------------------------------------


def iter_sse_text(resp):
    """从 SSE 流里累计文本。兼容 data: {...} 单行事件。"""
    chunks = []
    for raw in resp:
        line = raw.decode("utf-8", "ignore").strip()
        if not line or not line.startswith("data:"):
            continue
        body = line[5:].strip()
        if body in ("", "[DONE]"):
            continue
        try:
            obj = json.loads(body)
        except Exception:
            chunks.append(body)
            continue
        chunks.append(extract_text(obj))
    return "".join(c for c in chunks if c)


def extract_text(obj):
    """尽量从返回体里捞出文本。结构不确定时递归找 Content/Text 字段。"""
    if isinstance(obj, str):
        return obj
    if isinstance(obj, dict):
        for key in ("Content", "content", "Text", "text", "Output", "output", "Delta", "delta"):
            v = obj.get(key)
            if isinstance(v, str) and v:
                return v
        for v in obj.values():
            got = extract_text(v)
            if got:
                return got
    if isinstance(obj, list):
        for v in obj:
            got = extract_text(v)
            if got:
                return got
    return ""


def call_once(url, app_key, payload, timeout=180):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=build_headers(app_key), method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return iter_sse_text(resp)


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    os.chdir(root)

    url = os.environ.get("ADP_SSE_URL") or DEFAULT_URL
    app_id = os.environ.get("ADP_APP_ID") or DEFAULT_APP_ID
    app_key = os.environ.get("ADP_APP_KEY", "")
    in_path = os.environ.get("ADP_IN") or "eval/adp_eval_app2.csv"
    out_path = os.environ.get("ADP_OUT") or "eval/app2_api_raw.csv"
    dry = os.environ.get("ADP_DRY") == "1"

    rows = list(csv.DictReader(io.open(in_path, encoding="utf-8-sig")))
    if not rows:
        sys.exit("评测集为空：%s" % in_path)

    if dry:
        print("URL:", url or "(未配置)")
        print(json.dumps(build_payload(app_id, "sess-demo", rows[0]["query"]), ensure_ascii=False)[:600])
        return

    if not url:
        sys.exit("缺少接口地址：先填 DEFAULT_URL 或设置 ADP_SSE_URL")
    if not app_key:
        sys.exit("缺少 AppKey：用 ADP_APP_KEY=xxx 传入")

    out = io.open(out_path, "w", encoding="utf-8-sig", newline="")
    w = csv.writer(out)
    w.writerow(["query", "response"])

    for i, r in enumerate(rows, 1):
        q = r["query"]
        # A209 是非法 JSON，原样传，验证应用的失败路径
        payload = build_payload(app_id, "sess-a%03d" % i, q)
        t0 = time.time()
        try:
            text = call_once(url, app_key, payload)
            status = "ok"
        except Exception as e:  # 网络/鉴权/超时都要落盘，别中断整轮
            text = ""
            status = "error: %s" % e
        print("[%d/%d] %s  %.1fs  回复 %d 字" % (i, len(rows), status, time.time() - t0, len(text)))
        w.writerow([q, text])
        out.flush()

    out.close()
    print("已写入", out_path)


if __name__ == "__main__":
    main()