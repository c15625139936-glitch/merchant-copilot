# ai-coding-lab · 零 API 预算的 coding agent 实验室

一个 **完全免费、本地运行** 的最小 AI coding 实验台：400 行 agent + 自己的 eval harness。
不调用任何云端 API，全部跑在你自己机器的本地模型上（Ollama / MLX）。

## 目录

```
ai-coding-lab/
├── lab/
│   ├── agent.py            # agent 主循环（两条通道：手写文本协议 / 原生 tool calling + 上下文压缩）
│   ├── tools.py            # 六个工具：read_file / edit_file / write_file / search / run_tests / undo_edit
│   ├── evalrun.py          # 评测器：fail_to_pass + pass_to_pass + trace 落盘
│   ├── check_llm.py        # 模型体检：端点 / 模型 / 协议 / 上下文
│   ├── probe_tools.py      # 体检：模型支不支持原生 tool calling（跑 --native 前先问一句）
│   ├── summarize.py        # 汇总 results.jsonl：通过率 + Wilson 区间 + 轮数分布
│   ├── repomap.py          # 消融：ast 抽结构地图注入 system（实测无效，见 RESULTS 十一）
│   ├── _tracepytest.py     # 消融：跑 pytest 并记下"这次真正跑过哪些文件"（sys.settrace）
│   ├── arms.py             # 一条命令跑完一组对照（每臂只差一个变量），跑完直接出归因表
│   ├── compare_arms.py     # 按臂对比：通过率 + 轮数 + 到过哪些文件 + 干预触发次数
│   ├── inspect_edits.py    # 纯读归档：看它在某个文件上提交的 old/new 到底写了什么
│   ├── selftest.py         # 推送前自检（24 项，不联网不跑模型）：含"所有 help 无裸 %"静态扫描
│   ├── dryrun.py           # 离线演练六幕：假模型跑完整链路 + 覆盖闸 + 整批两臂×2 局，不花一分钟
│   ├── rescan.py           # 只读归档重算归因表：读数可疑时不重跑，对着 trace 复核
│   ├── probe_loops.py      # P2 读数器：从归档里量打转（振荡/套娃/改在不会被执行的文件上）
│   ├── probe_context.py    # P2 读数器：上下文预算在哪一轮被撑破（字符 vs token）
│   ├── probe_red.py        # P2 读数器：红灯后的动作 + 逐轮时间线 + 精确"改回" + 碰没碰到某段代码
│   ├── Modelfile.example   # 自建模型模板（关键是 num_ctx）
│   └── tasks.json          # 4 个工程基准 + 3 个能力探针，每个只对应一个 bug
├── fixtures/repo/          # 靶场仓库（5 个 bug + 1 个基线绿文件）
├── sandbox/                # 运行时生成：每个任务的隔离副本 + trace.json
└── results.jsonl           # 运行时生成：每次评测一行
```

## 跑之前：三道零成本的检查

**顺序照着来，前一道不过就别进下一道。** 这三道加起来不到一分钟，而跳过它们的代价是
一整批 35 分钟一秒没跑（见 RESULTS 第十七轮附记）。

```bash
python lab/selftest.py                      # ① 零件级：14 项，不联网不跑模型
python lab/dryrun.py                        # ② 链路级：假模型跑完整六幕，约一分半
python lab/arms.py --task t6_report --runs 10 --arms nonoop,best --dry   # ③ 只打印命令
python lab/arms.py --task t6_report --runs 10 --arms nonoop,best         # ④ 真跑（自带预检）
```

- **① 自检** 抓的是**跨版本**才暴露的坑：`--help` 里的裸 `%` 在 3.15 上会在
  `add_argument` 那一刻抛异常（3.12 只在渲染 `--help` 时抛），整批臂一秒没跑就退出码 1；
  `__EXEC_TRACE__` 哨兵是否真的从正文删干净。现在第 7 项是**静态扫描全目录的 `help=`**，
  人眼会漏的这类错误由机器复查。任何一条 FAIL 都不要推送。
- **② 演练** 用假模型（monkeypatch `Agent.chat`）在临时副本里跑四幕，**模型一行没调**，
  但判分、闸、执行路径、`traces/` 归档、归因表全走了一遍真代码：
  ①`best` 该 PASS（空改被拦 1 次）②`nonoop` 该 FAIL（空改 0 次——证明那列不是恒 0）
  ③`replay` 验撤销后清账 ④**整批**：两臂×2 局写进同一份 `results.jsonl`，
  断言四臂行的指纹唯一、每臂 2 个轮次、归因表能正常出表。
  第四幕存在的理由：前三幕各跑各的，从没验证过"两臂的行混在一个文件里还读得对"。
- **`run_tests` 是锚在任务目标上的**：跑 `tests/` 或目标测试正常；跑**别的**测试文件时，
  返回会以"⚠ 这不是本任务的目标测试"开头，并先把目标测试的真实结果摆出来，再附那个文件的原样输出。
  原因见 RESULTS 二十轮：仓库里有几个 bug 的断言几乎一样（都是 `0.12 == 0.13`），
  r5 就是跑错了文件、看到同样可信的红灯、然后把已经改对的修复 undo 掉了。
  `--no-anchor` 可复现旧行为。
- **磁盘**：预检要求 ≥3G。满了会让判分阶段写盘失败，此时脚本会 `exit 3` 并说明
  “本批不算数”——因为同一臂里已经混了两版代码。**`arms.py` 收到 3 会停掉整批**，
  不再跑后面的臂（2.15 那次 best 臂被打死后 nonoop 照样接着跑，于是一份文件里
  混了两个时间点）。清理：`rm -rf sandbox/*` +
  `find . -name __pycache__ -prune -exec rm -rf {} +`。
- **旧轮次**：归因表按（任务, 臂, 轮次）只留最后一条，所以本次跑 `run 0..N-1` 会覆盖旧行。
  但只要历史里有 `run>=N` 的行，那几行永远覆盖不到，跑完就会因"同臂混两个指纹"拒表。
  `arms.py` 开跑前查这一条，命中就 `exit 2` 并给出该抬到多少轮次——**0 秒损失**。
- **版本指纹**：每行结果带 `code`（`lab/*.py` 内容哈希）。同一臂出现两个指纹就**拒绝出表**，
  无指纹的行算旧版。要强行看加 `--allow-mixed`。
- **P2 的第一个动作是 `probe_loops`，不是再跑一轮**：
  `python lab/probe_loops.py --task t6_report`。只读 `traces/`，几十秒出表，
  不需要模型。它数三件事：振荡（A→B→A，把刚才的修改改了回来）、套娃（调用链一层层加长）、
  改空（编辑过的文件从没出现在任何一次运行的真实执行路径里）。
  **`改空` 记 `n/a` 而不是 0**：这局没有任何执行路径可对账时无从判断，不许当零。
- **上下文预算是按字符算的，模型的上下文是按 token 算的**：`compact()` 里
  `budget=24000`（字符），`num_ctx` 是 token。中文 24000 字符 ≈ 12–15k token，
  若 `num_ctx` 是 8192，压缩阈值就在容量的两倍以上——压缩来不及触发，
  先发生的是 Ollama 对 prompt 的静默截断（截掉最前面，即 system prompt）。
  `python lab/probe_context.py --num-ctx <你实际的值>` 能算出每局第几轮越线。
  注意它是**上限估计**（重复读同一文件会被累计），不是精确计数。
- **红灯之后干了什么，也能只靠归档数出来**：
  `python lab/probe_red.py --task t6_report --arm best`。它按轮次对齐
  「上一次 `run_tests` 是红还是绿」和「这一轮动了什么」，给红后每个动作打一个类
  （缩小 / 扩大 / 改签名 / 撤销 / 换靶 / 未读就改）。
  `--seq` 打逐轮时间线（读什么 / 改哪行 / 这次跑测试红还是绿 / 跑的是哪个路径），
  `--hit "<一段代码>"` 数「这次编辑碰没碰到这段代码」——**判断它改的是 bug 行还是隔壁行，
  靠这个，不靠肉眼认引号**。`改回` 列是**精确反向**（某次提交正好等于之前某次提交的逆），
  比"组"严：撤了又不叫 undo 的那种，只有它能抓到。
- **每次 `run_tests` 都在付 `faker` 插件的 14 秒**（实测 15.1s → 0.77s，加
  `-p no:faker`）。`tools.run_tests` 与 `evalrun.run_pytest` 都已关掉。
  在自己机器上量一次：`time .venv/bin/python -m pytest -q --no-header -p no:cacheprovider
  tests/test_report.py`，跟加 `-p no:faker` 的版本比，差值就是每轮白等的时间。
- **裁判唯一化（`--single-judge` / 臂 `judge`）**：非目标的 `run_tests` 在起 pytest
  之前**拒绝执行**，替它跑目标测试并把那个结果作为全部返回。锚定只是把目标测试的
  输出附在后面，而模型会拿「别人的绿」当成功信号（`best` r1：t10 绿 → t14 撤销正确修复）。
  信息层已经用尽四次，这次改成不给。
- **`跑错` 这一列在旧行里是假的**：它原是从返回文本抠 `.py`，锚定一开，文本里第一个
  `.py` 是提示头里替它跑的目标测试，它自己跑的那个排在后面 → `跑错` 被数成 0。
  现在改从**调用参数**读。历史行的 `跑错` 系统性偏低，不能与新行比。
- **覆盖闸**：`evalrun` 开跑前算这批会踩掉哪些已存在的 `traces/...json`，有就 exit 4
  并列出文件名；确认要覆盖加 `--force-overwrite`。轨迹重跑得到的是**另一局**。
- **开新一批用 `--run-base N`，别复用 0 起的轮次**：`traces/<task>__<arm>__r<n>.json`
  是**同名覆盖**，复用会盖掉上一批的一手证据。旧轮次闸的窗口是 `[base, base+runs)`。
- **归因表混了旧指纹时用 `--code latest`**：只比最新一代，并打印排除了几行别的版本
  （不许静默排除）。不给 `--code` 时仍拒表 —— 守卫不削弱。
- **任务级靶场**：`tasks.json` 里可写 `"fixture": "repo_nokw"` 指向 `fixtures/<名>`，
  不写就是 `fixtures/repo`。`t6b_report_nokw` 就是 t6 的反事实探针（只删了
  `money.py` 里"四舍五入"四个字，测试与提示逐字相同，`probe: true` 不计基准分）。
- **`judge_aware` 臂**：`--single-judge --aware`。拒绝执行时附带"你改过的模块还有哪些测试
  在测它"（只认 import 行，只报事实，那边的绿不作数）。表里 `告知` 列 = 报出去几次。
- **`probe_red --final`**：每局只印末次跑测的红灯在点谁。两臂都 FAIL 但
  `p2p` 一真一假时，这一行才是答案（`p2p`=收尾时把本来绿的测试弄坏了）。
- **`跑错` 只算真的跑了**：被裁判拒掉的调用不进这一列（进「裁判拒」）。
  否则 judge 臂的 12 次企图会看着像 12 次污染。
- **读数可疑时先 `rescan`，不要重跑**：
  `.venv/bin/python lab/rescan.py --task t6_report`。它只读 `traces/` 与
  `results.jsonl`，用同一套口径重算，几秒出表。**trace 是原始证据，
  results.jsonl 是当时的解读；两者打架时以 trace 为准。**
- **③/④ `arms.py` 自带预检**：先跑 ①、再 GET `{base_url}/models` 确认模型在、
  查磁盘、查电源（电池下耗时 ×3 会提示）。预检不过就 `exit 2` 且**一次模型都没调**。
  另有硬闸：拿不到任何基线绿文件 ⇒ `pass_to_pass` 是空判定 ⇒ 判分不可信，直接不跑。

## 安装

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
```

## 模型接入（三选一，先跑体检再评测）

```bash
python lab/check_llm.py          # 30 秒：端点活着吗、模型在不在、会不会说我们的协议
```

### A. 直连拉取（有代理时必须先放行）

```bash
ollama pull qwen2.5-coder:7b-instruct
```

如果报 `redirect target not allowed ... resolves to non-public 198.18.0.x`，
说明代理的 fake-ip 把 Cloudflare 存储域名解析成了假 IP。给这些域名加 DIRECT 直连规则：

```
*.ollama.ai
*.ollama.com
*.cloudflarestorage.com
```

### B. ModelScope 镜像 + GGUF 导入（国内最稳，不依赖翻墙）

实测 4.68GB 在国内直连约 50 秒下完。

```bash
pip install -U modelscope
modelscope download --model Qwen/Qwen2.5-Coder-7B-Instruct-GGUF \
  --include "*q4_k_m.gguf" --local_dir ./models

cp lab/Modelfile.example Modelfile
ollama create qwen2.5-coder:7b -f Modelfile
ollama run qwen2.5-coder:7b "回复 ok"
```

### C. 先用已有模型跑通链路

```bash
LLM_MODEL=你本地已有的模型id python lab/check_llm.py
LLM_MODEL=你本地已有的模型id python lab/evalrun.py --task t1_textstat --verbose
```

### num_ctx 是隐形杀手

Ollama 默认上下文只有几千 token，agent 一轮 `read_file` 就可能顶满。
超出部分会被 **静默截断**——你会看到模型"忘了任务"，而日志里一个报错都没有。
所有自建模型都按 `lab/Modelfile.example` 设置 `num_ctx 16384`。

## 跑起来

```bash
# 冒烟：单个任务 + 看全程对话
python lab/evalrun.py --task t1_textstat --verbose

# 全量（工程基准 + 能力探针，分开报分）
python lab/evalrun.py

# 只跑工程基准（日常开发循环，约 7 分钟）
python lab/evalrun.py --task t1_textstat --task t3_cache --task t4_dates --runs 3

# 只读能力探针（0 分是读数，不是缺陷）
python lab/evalrun.py --task t2a_money_round --task t2b_money_split --task t5_parser --runs 3
```

**工程基准 vs 能力探针**（`tasks.json` 里 `"probe": true` 的那几个）：

| 任务 | 性质 | 考的是 |
|---|---|---|
| `t1_textstat` / `t3_cache` / `t4_dates` | 工程基准 | 改一个表达式就能修好，测 harness 该被评价的地方 |
| `t2a_money_round` | 能力探针 | 缺 API 知识：`ROUND_HALF_UP` vs 银行家舍入 |
| `t2b_money_split` | 能力探针 | 缺领域直觉：金额要换成整数分分配 |
| `t5_parser` | 能力探针 | 缺结构性改动：要新增一条「跳过空段」的语句 |

混在一起算总分，会让「模型缺某条直觉」看起来像「harness 有 bug」。分开报，
消融实验时才看得见真信号。

## 判分逻辑

1. **fail_to_pass**：目标测试文件必须由红变绿。
2. **pass_to_pass**：基线里本来就绿的文件（`tests/test_stable.py`）不能变红。
3. **判分前强制还原 `tests/`**：agent 改测试作弊一律无效。

基线绿名单是运行时算出来的，不是写死的——这就是真实基准里 PASS_TO_PASS 的来源。
基线全红的项目没有回归信号，这本身也是一个评测结论。

## 看结果

- `results.jsonl`：每次运行一行（通过与否、轮数、耗时、失败详情）
- `sandbox/<task>_r<n>/trace.json`：完整对话轨迹，排查"它到底卡在哪一步"
- `sandbox/<task>_r<n>/`：agent 实际改过的代码，可直接 diff 对照

## 怎么读结果（别只看通过率）

```
python lab/summarize.py
```

它按「任务 × 通道」分组算通过率和 **Wilson 95% 区间**。为什么非要区间：

- `4/5` 的区间是 **38%–96%**，`9/15` 是 **55%–83%**，两个区间大幅重叠——
  拿这两个数说"提升了"，是在读噪声。
- 想比较两个配置，各跑 **n≥10**，且**区间不重叠**才算有差别。
- 电源那一栏不是 `AC` 时，秒/轮 不能跨批次比（电池下会慢 3–4 倍）。

前面十几轮我一直在报 `2/3`、`4/5`、`9/15`——这些数字本身是对的，但**不配区间
就下不了结论**。这张表就是把"我调了什么"变成"我测出了什么"的那一步。

## 消融开关与已证伪项

默认已经是**测出来的最优组合**：执行路径 + 放在断言之**前**。

| 开关 | 作用 | 实测结论 |
|---|---|---|
| `--no-exec-trace` | 关掉失败摘要里的执行路径 | 它是 wrong-value 类 bug 唯一的定位证据（这类 bug 没有可用的 traceback 帧）。关掉只为复现基线 |
| `--no-exec-first` | 执行路径退回断言**下面** | **位置就是权重**：同一句话挂在 50% → 85%（到访 `fmt.py`），轮数中位 11 → 8 |
| `--offpath` | "你改的文件不在失败执行路径里" | **无效**：每局都触发，到访率 45%，反而低于不提醒的 50%。"别去哪"进不了决策 |
| `--read-gate` | "改之前必须先 read_file" | **无可测差别**（85% vs 80%、8 vs 8 轮、1 vs 1），多花一轮。读过照样抄错 old，它治的不是那个病 |
| `--no-noop-gate` | 允许"只改引号/空白"的编辑 | 默认禁止，但**效果未验证**：60 局复核后空改拦 0 次（见 RESULTS 十九轮附记）。当时"6 局只换引号"是 `--width 58` 截断造成的误读，真实形态是 `old == new` |
| `--repo-map` | 结构地图注入 system | **无效**：t6 0/10 → 0/10，轮数中位 8 → 7（一动没动） |
| `--stack` | traceback 调用栈帧 | wrong-value 类 bug **没有栈**（异常在测试 assert 上产生）。只对抛异常的任务有用 |
| `--native` | 原生 tool calling | **证伪**：模型不肯输出 `<tool_call>` 包裹，拿不到 `tool_calls` |

判据都在跑之前写死在 `RESULTS.md` 里。**同一批次只许改一个变量**，
否则测出来的是几个变量的和，谁也不知道是哪一条起了作用——这也是
`arms.py` 每次跑多条臂、相邻两臂只差一个变量的原因。

### 一次跑完一组对照（别一个变量跑一轮）

```bash
python lab/arms.py --task t6_report --runs 10 --arms best,nofirst,notrace
python lab/inspect_edits.py --arm best --path fmt.py    # 纯读归档，不跑模型
```

`traces/` 会把每批 trace 按「任务__臂名__轮次」归档——`sandbox/<task>_r<n>`
不归档，会被下一批原地覆盖（我因此丢过两批数据）。

### 归因表怎么读（顺序不能反）

0. `n` 大于你跑的次数 → 同名臂跑过两遍被叠计，脚本已按「同任务/同臂/同轮次只认最后一条」去重。
1. **闸拦 / 提醒 = 0** → 这条干预没被触发过，它不可能有效果，先修触发条件。
2. **轮数中位没变** → 信号没进入决策。**这一列比通过率更早给答案**（repo map 就是这么判死的）。
3. 通过率差异要压在 95% 区间上看，n=10 时 10% 和 20% 是同义词。

## 护栏（二十二道闸，每一道都由一次真实翻车换来的）

**翻车一（42 分钟）**：7B 在 `t2_money` 的 `turn 6` 把三行新代码插进一个**没有缩进**
的位置，`edit_file` 回了 "OK"，文件从此语法坏掉；之后 33 轮所有 `run_tests` 都是
`ERROR collecting`，模型误以为在推进，反复发同一份编辑。

**翻车二（4.7 分钟，24 轮）**：加了闸之后它不再对着坏文件复读，改成在
`round(d, 2)` 和 `float(round(d, 2))` 之间 **A→B→A→B 振荡**——每次调用都不一样，
"连续相同"检测抓不到；而真正的答案（`ROUND_HALF_UP`）写在断言行里，
被埋在了 3000 字输出的底部。

**翻车三（17 轮全废）**：它已经改对了 `round_cents`（想到了 `ROUND_HALF_UP`），
只差 `split_bill`。从 `turn 8` 开始连发 17 次一模一样的调用，每次都收到同一句
"格式不对"。事后 dump 原始字节才发现根因：**模型没写 `</tool>` 闭合标签**，
而解析器死等闭合标签。终端上看起来是完整的，实际不是。

**翻车四（16 轮 epsilon 追逐）**：解析修好后它开始真改代码，方向却是给 `each`
加减 `0.0000000001` → `0.000000000000001`，每轮误差从 0.0149 变成 0.01489999999，
它以为"快好了"。**它每轮只看到一个绝对值，没有能力判断自己是在变好还是在变坏。**

**翻车五（24 轮，t5_parser 的方差失败）**：题本身不难，它其实已经摸到了正解
（`out[k.strip()] = v.strip()` + 跳空段），6 轮就能过。但 `--runs 3` 里有一次它
整轮 **24 次编辑全部失败**，一次 `run_tests` 都没跑。dump 轨迹后发现：`old` 用了
**8 个空格缩进**，而文件里是 **4 个**——它照着 `read_file` 输出里带行号前缀的
`  12|     for seg ...` 一起抄，抄成了双倍缩进。报错说"没有匹配到"，它就读一遍
文件、再抄一遍同样的错，来回 12 次。

**翻车六（还剩下 24 轮里的 16 轮，护栏自锁）**：修完缩进再跑，那两次通过只用 5–6 轮，
但仍有一次 24 轮不过——**换了一种走法**：它在同一个表达式上换值
（`... if v else None` ↔ `... if v else ''`），第 9 轮再改回 `None` 时被
`seen_calls` 拦下（拦得对）。然后是致命的：拦截文案让它"去 read_file 看测试"，
它照做了，**却被"和上一轮完全一样"连拦 15 次**——因为被拦的调用不推进 `last_sig`，
`last_sig` 还冻在更早那次 `read_file` 上。

**闸门给出的出路，正是闸门自己堵上的那条。** 这条比前面五次都值得记：前面是
"模型不会"，这次是 **harness 自己制造了一个没有出口的房间**，然后看着它在里面
转 15 圈。两条规矩由此确立：

- **拦截只针对改动型调用**。只读工具（`read_file` / `search` / `run_tests`）是脱困的
  唯一通道，永远不拦；同一个文件读到第 3 次，在内容后面追加一句"文件没变过"。
- **拦住时必须交出新信息**。光喊"你绕圈了"等于什么都没说——把最近一次失败的断言
  原文直接贴进去，再点明"连续两次只改同一个表达式，缺的是新语句而不是更好的表达式"。

**翻车七（24 轮 / 580.6s，改崩了以后没有退路）**：自锁修完再跑，拦截行为已经正确
（读文件全部放行）。但这次它死在另一个地方：第 4–12 轮它一直在往**正确方向**走，
第 10 轮却写出了 `if "=" not in seg or not k.strip():`——`k` 要到下一行才赋值，
于是 `UnboundLocalError`，**5 个用例全崩**（之前只崩 2 个）。

它不知道自己在倒退：观测里只有"有失败"三个字，没有"失败从 2 个变成 5 个、
而且是你上一轮改出来的"。更要命的是**它没有任何办法退回去**——这套 harness 里
不存在 undo，模型一旦改坏，唯一出路是"精确地反向改回去"，7B 做不到。

于是第 14–24 轮：改同一个块 → 被拦 → 读测试 → 再改 → 被拦……直到烧完 24 轮、
580 秒。**三个缺失一次补齐：**

- **回归检测**：`run_tests` 记住上一次的失败用例集合，集合一旦**变大**，直接说
  "你把 test_simple / test_whitespace_trimmed 弄坏了，这些本来是绿的"。
  差 200 行代码，但这是模型自己永远看不见的信息。
- **`undo_edit`**：每次成功改动前存一份快照（Aider 靠 git 提交、Claude Code 靠快照，
  这里一层栈就够）。改崩了可以退回上一个状态，而不是在坏地基上继续加。
- **熔断**：连续 4 次被拦且工作区一动不动，直接结束并说明"最后一次成功改动在第 N 轮"。
  干等 `max_turns` 只是把 400 秒烧成 580 秒，不产生任何信息。实测 24 轮的死循环
  在第 9 轮就被掐掉。

顺带把每轮耗时写进了 `trace.json`（`dt`）和结果行（`secs_per_turn`）：`580.6s / 24 轮`
这个数字以前只能靠反推，现在直接能看到是"轮数多"还是"每轮变慢"。

**翻车八（两次 24 轮，熔断被自己的新工具复活）**：加完 `undo_edit` 再跑，两次 FAIL
都是 24 轮——**熔断一次没触发**。看动作序列才发现模型摸到了新出口：

```
12 edit → 被拦    13 read → 放行    14 undo_edit → OK    15 run_tests
16 edit → 被拦    17 read          18 undo_edit → OK    19 run_tests   ...
```

`undo_edit` 是改动型调用，我让它在执行成功时把熔断计数清零，于是这个四拍循环可以
**无限续命**；而它每撤一次就往回退一步，越退越远离正解。

**根因是计数依据选错了。** 我按"调了什么工具"计数，模型就换一个工具绕过去——
先是 `read_file`，再是 `undo_edit`。改成按"**工作区有没有出现新状态**"计数
（对全部 `.py` 内容取哈希），任何工具都绕不过：撤回是回到**走过的**状态，不算进步。
连续 6 轮没有新状态就结束。实测那个 24 轮循环现在第 15 轮掐断。

一句话结论，值得贴在墙上：**你给模型的每一个新能力，都会变成一个逃避决定的新出口。**

**翻车九（t3_cache 8 轮全废，undo 走火）**：`undo_edit` 的 `path` 是可选参数，
不传就"撤回全局最近一次"。t3 上它第 2 轮已经把 `if now - ts > self.ttl:` 改成了
`>=`（**这就是正解**），第 3 轮测试绿了，第 4 轮它随手发了个不带 path 的
`undo_edit`——把这一行好改动悄悄撤了。之后 `old` 全部对不上、`old == new`
空操作，8 轮跑废。

**破坏性操作永远不能靠猜。** `undo_edit` 现在必须显式给 `path`，不给就报错并
列出"哪些文件有可撤回的历史"。

**顺带暴露的第二个洞（t4_dates 4 轮 → 12 轮）**：测试变绿之后它不知道收工，
跑去读 `money.py`、改 `money.py`——**偏离任务**去了别的模块，这本来是
`pass_to_pass` 要防的事故。修法：`Agent` 现在知道本任务的目标测试文件
（`target_test`），目标测试 `exit=0` 时直接在观测末尾喊一声"已经全绿，输出
`<final>done</final>` 收工"；跑到别的测试文件时明确告诉它"这不是本任务"。

**再加上一条环境事实**：Mac 用电池供电时 GPU 被限速，每轮从 3.3s 涨到 13.2s（4 倍）。
`evalrun` 现在会记录 `power` 字段并在电池模式下大声警告——跨天的耗时数字本来就没法比，
不记下来会以为是代码慢了。

| 闸 | 位置 | 挡住的失败 |
|---|---|---|
| 写后语法校验 + 自动回滚 | `tools.edit_file` | 编辑"成功"了但文件跑不起来 |
| 空操作拒绝（`old == new`） | `tools.edit_file` | 改了个"看起来变了"的东西 |
| 忽略缩进的唯一匹配兜底 | `tools._fuzzy` | 抄歪缩进，正解就在眼前却改不进去 |
| 不匹配时贴出真实原文 | `tools._nearby` | 只喊"没匹配到"，模型不知道实际长什么样 |
| 失败分级（exit=2 先说"不是测试失败"） | `tools.run_tests` | 把"加载失败"当成"逻辑改错" |
| 失败断言前置（`E assert ...` 提到最前，滤掉 dict 拆解噪音） | `tools._failure_digest` | 期望值在实际值旁边，模型却在猜 |
| 连续失败趋势判定（📉） | `tools._trend` | 看不出自己是在变好还是变坏 |
| **回归检测（失败集合变大就点名）** | `tools.run_tests` | 把 2 个失败改成了 5 个，还以为在推进 |
| **`undo_edit` 撤回上一次改动（path 必填）** | `tools.undo_edit` | 改崩之后没退路；但默认"撤最近一次"会走火 |
| **完成后收工提示 + 偏离任务提醒** | `agent.run` + `target_test` | 测试绿了还在乱改别的模块 |
| **JSON 容错（值字符串里的引号自动转义）** | `agent._repair_json` | 贴带引号的代码进 JSON，一整轮被拒 |
| **死循环熔断（连续 6 轮没有新状态即停）** | `agent.run` + `_state` | 干等上限；也堵住「换工具/撤回」绕过计数 |
| 重复调用拦截 | `agent.run` | 复读同一个动作 |
| 已走过状态拦截（专抓 A→B→A） | `agent.run` | 振荡，每次都"略有不同"所以更难抓 |
| **拦截只作用于改动型调用** | `agent.run` | 拦截把模型唯一的自救通道也堵死 |
| **拦截时把失败断言原文贴出来** | `agent.run` + `tools.last_digest` | 只喊"绕圈了"，模型不知道该改什么 |
| 标签宽容解析（大括号配平，不要求闭合） | `agent.extract_tool` | 漏写 `</tool>` 就全盘作废 |
| 解析失败回显原文 | `agent.extract_tool` | 只喊"格式不对"，模型不知道差在哪 |
| 坏格式连发拦截（给一行最小示例） | `agent.run` | 同一段坏文本重发 N 次 |
| 撞上限时归因 | `agent.diagnosis` | FAIL 之后无法复盘是语法问题还是逻辑问题 |

这些加起来不到 120 行，但它们决定了每次失败是**花 40 分钟**还是**花 4 轮**。
`--max-turns` 默认 24，够用；真需要更长的任务请显式传。

所有闸共用一个原则：**报错必须携带「我看到了什么」+「下一步做什么」**。
只描述规则、不描述现实的报错，等于什么都没说。

## 下一步（P2 消融实验的起点）

按顺序一次只改一个变量，每次改完重跑全量，把数字记进 `RESULTS.md`：

1. 文本协议 → 原生 function calling
2. 无仓库地图 → 注入 repo map
3. 无 todo 工具 → 加 todo
4. 无摘要 → 加 compaction
5. 主 agent 独干 → explore 子 agent

## 注意

- 靶场里的 bug 是刻意植入的，只用于练习"定位 → 修复 → 验证"这个闭环。
- 本地 7B 在工程基准上能拿满分，在能力探针上大概率拿不到，**这是正常的**。
  你的目标不是刷到 100%，而是让分数随你的每一次改动单调上升。
