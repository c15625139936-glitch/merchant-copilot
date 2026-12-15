"""开工前的一次体检：这个模型到底支不支持原生 tool calling。

为什么要单独写它：`--native` 一跑就是五六次完整评测，如果端点或模型模板根本
不支持 tools，会白烧十分钟。这个脚本只发极小的请求，问同一句话、换两种问法，
看回来的消息里有没有 tool_calls。

两种问法的区别（这是 2026-12 在 qwen2.5-coder:7b-instruct 上实测出来的坑）：
  A 裸问：只给 tools，不加任何说明。
    它回了 ```json {"name": ..., "arguments": ...} ``` —— 格式全对，但套了
    markdown 围栏、没有 <tool_call> 标签，Ollama 的解析器认标签不认围栏，
    于是整条调用被当成普通文字丢回来。
  B 点明：在 system 里明确写"调用函数时只输出 <tool_call>...</tool_call>"。
    Qwen 的模板本来就要求这个形状，只是 7B 不会自己想起来。

结论口径：
  A 就有 tool_calls      → 最好，直接跑 --native，一句提示都不用加
  B 才有 tool_calls      → 能用，但"通道"里有一句我们写的话，要记进 RESULTS
  两个都没有             → 这个模型在本地走不通原生通道，退回文本协议

用法：
  python lab/probe_tools.py
  python lab/probe_tools.py --model qwen2.5-coder:7b-instruct
"""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from agent import TOOL_SCHEMAS  # noqa: E402

TAG_HINT = (
    "你可以调用工具。调用函数时，**只**输出下面这种形状，不要加 markdown 代码围栏、"
    "不要加任何解释文字：\n"
    '<tool_call>\n{"name": <函数名>, "arguments": <参数对象>}\n</tool_call>'
)


def ask(client, model, messages, label):
    print(f"【{label}】")
    try:
        r = client.chat.completions.create(
            model=model, messages=messages, tools=TOOL_SCHEMAS,
            tool_choice="auto", temperature=0.2, max_tokens=300,
        )
    except Exception as e:
        print(f"  ❌ 接口拒绝用 tools：{type(e).__name__}: {e}\n")
        return "error"
    msg = r.choices[0].message
    tcs = getattr(msg, "tool_calls", None) or []
    if tcs:
        for tc in tcs:
            print(f"  ✅ tool_calls: {tc.function.name}({tc.function.arguments})")
        print()
        return "ok"
    print(f"  ⚠ 只有文字，没有 tool_calls：{(msg.content or '')[:220]!r}\n")
    return "text"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=os.environ.get("LLM_MODEL", "qwen2.5-coder:7b-instruct"))
    ap.add_argument("--base-url", default=os.environ.get("LLM_BASE_URL", "http://127.0.0.1:11434/v1"))
    ap.add_argument("--api-key", default=os.environ.get("LLM_API_KEY", "ollama"))
    args = ap.parse_args()

    from openai import OpenAI
    client = OpenAI(base_url=args.base_url, api_key=args.api_key)

    print(f"模型：{args.model}")
    print(f"端点：{args.base_url}")
    print("问同一件事：读一下 parser.py。换两种问法看通道通不通。\n")

    q = "读一下 parser.py，看看里面有什么。"
    a = ask(client, args.model, [{"role": "user", "content": q}], "A 裸问（一句提示都不加）")
    if a in ("ok", "error"):
        verdict = ("✅ 支持原生 tool calling，连提示都不用加。"
                   "\n可以跑：python lab/evalrun.py --task t1_textstat --task t3_cache "
                   "--task t4_dates --runs 1 --native"
                   if a == "ok" else
                   "❌ 端点不接受 tools 参数，这条路在该端点上走不通，保留文本协议。")
        print(verdict)
        return 0 if a == "ok" else 1

    b = ask(client, args.model,
            [{"role": "system", "content": TAG_HINT},
             {"role": "user", "content": q}],
            "B 点明（system 里写清 <tool_call> 形状）")

    if b == "ok":
        print("能用了，但要知道代价：通道里多了一句我们写的提示。")
        print("它仍然比手写协议干净（JSON 由模板生成、解析在服务端），")
        print("但要记进 RESULTS——这不是模型的原生能力，是被提示约束出来的。")
        print("\n下一步：python lab/evalrun.py --task t1_textstat --task t3_cache "
              "--task t4_dates --runs 1 --native")
        return 0

    print("两种问法都拿不到 tool_calls。")
    print("这个模型在本地走不通原生通道——它会把调用写成带围栏的 JSON 文字。")
    print("结论：保留文本协议（已有 20 道闸 + JSON 容错，t5 到 80%），")
    print("把这条记成负面结论，别再在这条路上花时间。")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
