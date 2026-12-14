# notebooks

用真实数据练 Jupyter 的地方。不是教程仓库，是把「分析结论怎么被算出来」留在可复现的地方。

## 文件

| 文件 | 说明 |
| --- | --- |
| `01-经营数据复盘.ipynb` | 13 步走完一次完整复盘：读 CSV → 算指标 → 定位 SKU → 归因 → 画图 → 读平台 Excel → 口径一致性 → 落盘 → 断言校验 |
| `out/` | notebook 跑出来的图和结论 CSV（`nbstripout` 之后仍可重新生成） |

数据来自仓库现有的 `eval/`，不另外造样例：`eval/demo/shop_daily_14d.csv`、`eval/annotation.csv`、`eval/results/app2-v2-1214.xlsx`。

## 环境准备（macOS arm64）

```bash
cd merchant-copilot
uv venv .venv
source .venv/bin/activate
uv pip install jupyterlab ipykernel pandas openpyxl matplotlib
python -m ipykernel install --user --name merchant --display-name "merchant"
jupyter lab
```

注册独立 kernel 的目的：这个项目的依赖不要和别的项目混在一个解释器里。打开 notebook 后，右上角 kernel 选 `merchant`。

## 跑法

从上往下，每个 cell 按 `Shift + Enter`。想快速验证整份能不能复现：

```
Kernel → Restart Kernel and Run All Cells
```

`Run All` 能过，说明这份 notebook 没有隐藏的执行顺序依赖，别人拿去也能跑。

## 三个练习的参考方向

1. **退款率最高的是 CUP-02**：单 SKU 从 8.24% 涨到 33.73%（整体从 8.48% 涨到 17.13%，两个口径别混）。做法：把 `summarize` 套在 `df.groupby('sku')` 上转成 DataFrame，按 `退款率%` 排序。
2. **柱状图**：`gmv` 透视表直接 `.plot(kind='bar')`，注意字体设置要在画图之前，且去掉 `环比%` 列再画。
3. **分歧清单**：`ann['diff'] = ann.judge_score - ann.human_score`，`ann[ann['diff'].abs() >= 0.3]` 只剩 1 条（E003，平台 0.5 / 人工 0）。

## 常见问题

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| `ModuleNotFoundError`，但终端里明明装过 | kernel 和你 `pip install` 的不是同一个环境 | 看 notebook 第一个 cell 输出的 `sys.executable`，在同一个解释器里装包，或重新 `ipykernel install` |
| 图上中文变方框 | matplotlib 默认字体没有中文 | 已设 `font.sans-serif` 兜底；Mac 首选 `PingFang SC` |
| 找不到 `eval/` 目录 | 启动 jupyter 的目录不对 | notebook 已用「向上找 `eval/`」，仍失败说明不在仓库里 |
| 改了函数但结果没变 | 变量还活在 kernel 里 | `Kernel → Restart` 再跑，或用 `%autoreload 2` |
| 提交后 diff 一大片 | 输出（图、表）被存进 ipynb | `pip install nbstripout && nbstripout --install` |

## 约定

- notebook 只做探索和展示；逻辑一旦稳定，抽成 `eval/*.py`，notebook 里 import 它。判断标准：这段代码会被第二次用到吗。
- 结论里出现的数字，写成 `assert`。不是为了防别人，是防自己下个月改了一行忘记重算。