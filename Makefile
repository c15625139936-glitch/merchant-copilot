.PHONY: help eval mcp check clean

help:
	@echo "make eval   跑黄金集（mock 适配器）"
	@echo "make mcp    冒烟测试 MCP server"
	@echo "make check  语法检查"
	@echo "make clean  清理评测产物"

eval:
	cd eval && python3 run_eval.py --adapter mock

mcp:
	@printf '%s\n' \
	  '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{}}' \
	  '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' \
	  '{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"query_shop_metrics","arguments":{"shop_id":"demo-shop","days":7}}}' \
	  | python3 mcp/server.py

kb-check:
	python3 eval/check_kb_coverage.py

check:
	python3 -m py_compile eval/run_eval.py mcp/server.py && echo "syntax ok"

clean:
	rm -f eval/report.md eval/report.json
	find . -name __pycache__ -type d -prune -exec rm -rf {} +