"""开工前的一次体检：这个模型到底支不支持原生 tool calling。

为什么要单独写它：`--native` 一跑就是五六次完整评测，如果端点或模型模板根本
不支持 tools，会白烧十分钟。这个脚本只发一个极小的请求，问一句"读一下
parser.py"，看回来的消息里有没有 tool_calls。

三种结果对应三种下一步：
  ✅ 有 tool_calls        → 直接跑 --native
  ⚠️ 没报错但回的是文字    → 模型没按 tools 协议回答（模板没带工具段），换模型或放弃这条路
  ❌ 接口直接报错          → 端点不支持 tools 参数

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
    print("问它一句：读一下 parser.py（只给了 6 个工具里最没歧义的那个）\n")

    try:
        r = client.chat.completions.create(
            model=args.model,
            messages=[{"role": "user", "content": "读一下 parser.py，看看里面有什么。"}],
            tools=TOOL_SCHEMAS,
            tool_choice="auto",
            temperature=0.2,
            max_tokens=200,
        )
    except Exception as e:
        print(f"❌ 接口拒绝用 tools：{type(e).__name__}: {e}")
        print("\n这条路在这个端点上走不通。要么换支持 tools 的端点，")
        print("要么继续用文本协议（它已经过 20 道闸，t5 到 80%）。")
        return 1

    msg = r.choices[0].message
    tcs = getattr(msg, "tool_calls", None) or []
    if tcs:
        print("✅ 支持原生 tool calling。它发回来的调用：")
        for tc in tcs:
            print(f"   {tc.function.name}({tc.function.arguments})")
        print("\n可以跑：python lab/evalrun.py --task t1_textstat --task t3_cache "
              "--task t4_dates --runs 1 --native")
        return 0

    print("⚠️ 没报错，但回的是纯文字，没有 tool_calls：")
    print(f"   {(msg.content or '')[:300]!r}")
    print("\n说明这个模型的模板里没有工具段，或 Ollama 没把它编译进去。")
    print("可以试：OLLAMA_HOST=... ollama show " + args.model + " 看 TEMPLATE 里有没有 tools。")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
