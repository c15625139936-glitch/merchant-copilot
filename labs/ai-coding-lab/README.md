# ai-coding-lab · 零 API 预算的 coding agent 实验室

一个 **完全免费、本地运行** 的最小 AI coding 实验台：400 行 agent + 自己的 eval harness。
不调用任何云端 API，全部跑在你自己机器的本地模型上（Ollama / MLX）。

## 目录

```
ai-coding-lab/
├── lab/
│   ├── agent.py       # agent 主循环（文本协议 + 上下文压缩）
│   ├── tools.py       # 四个工具：read_file / edit_file / search / run_tests
│   ├── evalrun.py     # 评测器：fail_to_pass + pass_to_pass + trace 落盘
│   └── tasks.json     # 5 个任务，各自对应一个真实小 bug
├── fixtures/repo/     # 靶场仓库（含 5 个 bug + 1 个基线绿文件）
├── sandbox/           # 运行时生成：每个任务的隔离副本 + trace.json
└── results.jsonl      # 运行时生成：每次评测一行
```

## 安装

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

模型（二选一）：

```bash
# A. Ollama
brew install ollama && brew services start ollama
ollama pull qwen2.5-coder:7b-instruct

# B. MLX（Apple Silicon 原生，若 Ollama 太慢）
pip install mlx-lm
mlx_lm.server --model mlx-community/Qwen2.5-Coder-7B-Instruct-4bit --port 8080
# 然后 LLM_BASE_URL=http://127.0.0.1:8080/v1
```

## 跑起来

```bash
# 冒烟：单个任务
python lab/evalrun.py --task t1_textstat --verbose

# 全量 5 个任务
python lab/evalrun.py

# 算 pass@3（每任务跑 3 次）
python lab/evalrun.py --runs 3
```

## 判分逻辑

1. **fail_to_pass**：目标测试文件必须由红变绿。
2. **pass_to_pass**：基线里本来就绿的文件（`tests/test_stable.py`）不能变红。
3. **判分前强制还原 `tests/`**：agent 改测试作弊一律无效。

基线绿名单是运行时算出来的，不是写死的——这就是真实基准里 PASS_TO_PASS 的来源。

## 看结果

- `results.jsonl`：每次运行一行（通过与否、轮数、耗时、失败详情）
- `sandbox/<task>_r<n>/trace.json`：完整对话轨迹，排查"它到底卡在哪一步"
- `sandbox/<task>_r<n>/`：agent 实际改过的代码，可直接 diff 对照

## 下一步（P2 消融实验的起点）

按顺序一次只改一个变量，每次改完重跑全量，把数字记进 `RESULTS.md`：

1. 文本协议 → 原生 function calling
2. 无仓库地图 → 注入 repo map
3. 无 todo 工具 → 加 todo
4. 无摘要 → 加 compaction
5. 主 agent 独干 → explore 子 agent

## 注意

- 靶场里的 bug 是刻意植入的，**不要**用它练习"修复生产代码"以外的用途。
- 本地 7B 模型在 5 个任务上大概率拿不到满分，**这是正常的**。你的目标不是刷到 100%，而是让分数随你的每一次改动单调上升。
