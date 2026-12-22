# M10 · CI + Code Review

> 这一轮的目标不是"配个 yml"，是**给别人（包括三个月后的自己）一个能自动说"你改坏了"的东西**。
> 代码：`ci/ci.yml`（模板）、`scripts/ci_assert.py`、`scripts/ci_flow.py`；生效文件 `.github/workflows/ci.yml`。

---

## 事实备查

### 1. 为什么 workflow 文件要"模板 + 你手动 cp"

我的推送凭据缺 `workflow` scope，GitHub 直接拒绝：

```
refusing to allow an OAuth App to create or update workflow
.github/workflows/ci.yml without `workflow` scope
```

这不是配置错，是**权限模型**：能改 CI 就能改"什么算通过"，等于能绕过所有门禁。所以改成：我维护 `cloudmall-pm/ci/ci.yml`（普通路径，我能推），你 `cp` 到 `.github/workflows/` 再提交。

### 2. 两个 job 的分工

| job | 跑什么 | 依赖 | 为什么分开 |
|---|---|---|---|
| `static` | `py_compile scripts/*.py` + sqlglot 解析全部 sql + 促销引擎自测 | 无 | 30 秒出结果，挡掉 80% 的低级错，不占用数据库 |
| `integration` | MySQL 8.4 service → `mall.py init` → `ci_flow.py` → `ci_assert.py` → `--selftest` | MySQL | 只有它能证明"断言真的守得住" |

`integration` 里还有一条兜底：`if: failure()` 时把 `mall.py check` 全量打出来——**失败时必须能看到是哪条红线被撞破**。

### 3. 三次失败与修因（这是本轮真正的内容）

| # | 现象 | 根因 | 修法 |
|---|---|---|---|
| 1 | 第一次运行 integration 红 | yml 里 `grep -q "307.00"` 判自测。307 来自我本机"207 那单退过 100"（414+100−207）；**干净库里超额必然是 207.00** | 判定下沉到 SQL：`99-test-r8b.sql` 里用临时表算，输出 `SELFTEST=PASS`；`ci_assert.py --selftest` 只认这个标记 + 残留测试单数 = 0 |
| 2 | 第二次红：`No such file or directory: 'scripts/mall.py'` | GitHub Actions 默认在**仓库根**执行，脚本在 `cloudmall-pm/` 下 | 两个 job 都加 `defaults.run.working-directory: cloudmall-pm` |
| 3 | 第三次绿 | — | — |

**教训一句话**：**凡是"依赖本机状态"的判定，搬到 CI 必错。** 本机的 307 里有历史退款，干净库没有。

### 4. Code Review 在这个项目里长什么样

单人项目没有"别人评审"，替代品是三样东西：

| 替代品 | 落在哪 | 它替代了什么 |
|---|---|---|
| 断言门禁 | `ci_assert.py`（14 条） | 替代" reviewer 记得检查金额守恒" |
| 提交信息即结论 | `git log` 每条都是"做了什么 + 为什么" | 替代 review 意见 |
| BUG 跟踪表 | `submissions/BUG跟踪表.md`（16 条：4 报错 / 12 静默） | 替代"评审发现的问题单" |

**静默缺陷（12 条）是重点**：不报错、数据也"看着正常"，只有断言或主动构造场景才抓得到。这解释了为什么"我们的代码从来没报错"不是好消息。

---

## A 段｜一句话讲清这一轮

提示：不要写"我配了 CI"。说清**这一轮让什么变成了不可逆**。
参考方向：绿之前，任何改动都靠肉眼；绿之后，"改坏了"会被机器在 1 分钟内指出来——**回归能力先于一切新功能**。

`【我】`

---

## B 段｜概念清单

| 术语 | 我自己的白话（含反例）`【我】` | 项目落点 |
|---|---|---|
| 静态检查 vs 集成检查 | | `static` job（无库）/ `integration` job（起 MySQL） |
| 自测（selftest） | | `99-test-r8b.sql` 造一条"该被抓住"的坏数据，看断言是否报警。**反例**：断言"跑完没报错"不等于自测通过——可能是断言根本没查 |
| 门禁（gate） | | `ci_assert.py` 返回非零即失败 |
| 判定下沉 | | 判定逻辑从 yml 挪到 `scripts/`。**反例**：把 `grep "307.00"` 写在 yml 里，看起来是测试，实际是硬编码了一个本机历史值 |
| 短路失败 vs 全量暴露 | | `--force` 让 mysql 遇错继续、最后统一报（排查期用）；`strict` 立即停（建库用） |

---

## C 段｜3 个数字锚点

| # | 数字 | 含义 | 怎么复现 | 我实测 `【我】` |
|---|---|---|---|---|
| 1 | **3** | 绿之前失败了几次（硬编码 / 工作目录 / —） | 翻 `git log --grep=ci` 里的提交信息 | |
| 2 | **2** | job 数（static + integration） | `grep -c "^  [a-z]*:$" cloudmall-pm/ci/ci.yml` 或直接看 Actions 页面 | |
| 3 | **≈1m10s** | 一次完整流水线耗时 | `gh run list -L1` 的 ELAPSED 列 | |

> **第 1 个数最值钱**：三次失败是三种不同性质的错——**硬编码（依赖本机状态）**、**环境假设（工作目录）**、**判定位置（yml 里写逻辑）**。
> 面试问"你 CI 踩过什么坑"，能分类答出来才算懂 CI，而不是"配过 CI"。

---

## D 段｜踩坑记录

挑**对你冲击最大的那条**（多数人是"硬编码 307.00"），写清三件事：报错原文 / 根因 / 不修会怎样。

提示：不修会怎样 = 这条断言永远在 CI 里红，或者更糟——**你为了让 CI 变绿，把断言改成"永远成立"**，门禁从此失效。

`【我】`

---

## E 段｜诚实缺口

- **没有真实的多人体 review**：没有别人不同意你时你怎么让步。**缺的是什么能力？**（提示：不是"被批评的承受力"，是"把分歧收敛成一条可验证的判据"）
- **没有 PR 流程**：直接 push main，没有 branch protection、没有 required review。**为什么这个项目做不了？**（提示：单人仓库，自己批自己没有意义；但 branch protection 本身可以开）
- **没有覆盖率/性能基线**：断言只覆盖"钱对不对"，不覆盖"慢不慢、死没死"。**最小可行替代是什么？**
- **CI 只跑 Linux**：你本机是 Apple Silicon，`pymysql` 兜底路径在 CI 里其实没被验证过（CI 装了 mysql CLI）。**这条缺口会怎么咬人？**

---

## F 段｜自测三问

1. 如果 CI 里 `grep` 一个具体金额来判定测试通过，为什么这在干净库里必错？正确做法是什么？
2. `static` 和 `integration` 为什么必须分开？合成一个 job 会损失什么？
3. 你的 14 条断言里，哪一条是"只有故意破坏数据才会报"的？怎么证明它没失效？

（参考：第 3 问的答法是 **selftest** —— 造一条该被抓的坏数据，看断言是否报警；不报警就说明断言死了。）