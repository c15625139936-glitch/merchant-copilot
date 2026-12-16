# EXPLAIN 的四个误读 · 实测版

> 对应考纲「性能调优（10%）」。本文件里所有输出都是本机 MySQL 8.4.13、`merchant_ops`（12 万单）上实跑得到的。
> 目的只有一个：**看懂 `type` 和 `rows` 到底在说什么**，别被"用了索引"骗过去。

## 误读一：`key` 不为 NULL 就以为"走了索引定位"

实测（`orders` 上已有 `idx_created(created_at)`）：

```sql
EXPLAIN SELECT COUNT(*) FROM orders WHERE DATE(created_at) = '2026-12-01';
```

```
type: index        key: idx_created     rows: 119780
Extra: Using where; Using index
```

看起来完美：用了索引、还是覆盖索引（`Using index`）。**但要扫 119,780 条索引项**——一条也没定位。

`type=index` 的全称是「**全索引扫描**」，它只是把"扫整行"换成了"扫整棵索引"，复杂度仍是 O(n)。真正的定位是 `ref` / `range` / `eq_ref`。

> 一句话记法：**`type` 说"怎么扫"，`key` 只说"扫的是哪棵树"。** 两者都要看。

要判断有没有真定位，看 `type` 和 `rows`，不看 `key`。

## 误读二：把 `rows` 当成"实际读了多少行"

游标分页（`WHERE created_at < ... ORDER BY created_at DESC LIMIT 20`）：

```
type: range   key: idx_created   rows: 59890
Extra: Using index condition; Backward index scan
```

`rows: 59890` 会让人以为读了 6 万行。**实际只读了 20 条索引项就停下**——`rows` 是优化器对"这个范围有多少行"的**估算**，不是实际访问行数。

对比一下 `LIMIT 96000, 20` 的深分页：`rows: 96020`。这个数字才是真的"要跳过 9.6 万条"，因为 `offset` 必须先数过去。

**同一个 `rows` 字段，两种含义。** 差别在于：`LIMIT n` 会提前停，`LIMIT offset, n` 不会。

## 误读三：`SHOW TABLE STATUS` 的 `Rows`

```
3306  Rows: 0        Data_length: 16384      ← 假象
3307  Rows: 119822   Data_length: 7880704
```

主库显示"空表"，实际 12 万行。原因是 **`information_schema_stats_expiry` 默认 86400 秒**：`SHOW TABLE STATUS` 读 information_schema 里的缓存统计，而这份缓存是建表那一刻（空表）留下的。优化器不走这个缓存，所以 `EXPLAIN` 的 `rows` 是正常的。

验证：

```sql
SET SESSION information_schema_stats_expiry = 0;
SHOW TABLE STATUS LIKE 'orders'\G
```

加了这个会话变量后立刻显示 `Rows: 119780`，与从库的 `Data_length` / `Index_length` 完全一致。

**结论：查"表多大/多少行"读到 0，先怀疑缓存，别怀疑表。**

## 误读四：把隐式类型转换的代价算小了

`order_items.sku_id` 是 `varchar(16)`，同一个值、只差一对引号：

| 写法 | type | key | rows | filtered | 说明 |
| --- | --- | --- | ---: | ---: | --- |
| `sku_id = 1001` | `index` | `idx_sku` | 158,077 | 10.00 | **扫全索引** |
| `sku_id = '1001'` | `ref` | `idx_sku` | 1 | 100.00 | 直接定位 |

`key_len` 两条都是 66（索引定义没变），但 `type` 从 `index` 掉成 `ref`——因为列传了数字，MySQL 必须**把每一行的列值转成数字**再比，索引顺序于是失效。

注意 `filtered: 10.00` 这个信号：优化器认为"扫完 15.8 万条大概只有 10% 命中"，它自己都知道这查询很烂，但没法不这么干。

更狠的一点：`sku_id = '1001'` 在真实数据里**一条都匹配不到**（真实编码形如 `SUP-0101`）。也就是说，**一个返回空结果的查询，传错了类型要扫 15.8 万行。**

> 排查顺序的第一问永远是：**类型对不对**。第二问才是索引有没有。

## 一张表收拢

| 你以为 | 实际 | 该看什么 |
| --- | --- | --- |
| `key` 有值 = 走索引了 | `type=index` 是全索引扫描，仍 O(n) | `type` 是不是 `ref`/`range` |
| `rows` = 实际读取行数 | 是估算；`LIMIT n` 会提前停 | 需要精确值用 `EXPLAIN ANALYZE` |
| `SHOW TABLE STATUS` = 真实行数 | I_S 缓存，默认 24 小时 | `information_schema_stats_expiry = 0` |
| 列传数字没关系 | 整列转数字比较，索引定位失效 | `type` 是不是从 `ref` 掉成 `index` |

## 需要精确数字时用 EXPLAIN ANALYZE

MySQL 8.0.18+ 提供 `EXPLAIN ANALYZE`，它会**真的执行**查询并给出实际耗时与实际行数（`actual rows=`）：

```sql
EXPLAIN ANALYZE SELECT * FROM orders WHERE created_at < '2026-11-01 00:00:00'
ORDER BY created_at DESC LIMIT 20;
```

它会显示"估算"和"实际"并排，一眼看出 `rows` 的估算性质。本机实测（12 万单、`idx_created` 已存在）：

```sql
-- 深分页：offset 96000
EXPLAIN ANALYZE SELECT * FROM orders ORDER BY created_at DESC LIMIT 96000,20;

EXPLAIN: -> Limit/Offset: 20/96000 row(s)  (cost=12098 rows=20) (actual time=89.6..89.6 rows=20 loops=1)
    -> Sort: orders.created_at DESC, limit input to 96020 row(s) per chunk
           (cost=12098 rows=119780) (actual time=84.3..87.8 rows=96020 loops=1)
        -> Table scan on orders  (cost=12098 rows=119780) (actual time=2.54..35 rows=120000 loops=1)
```

```sql
-- 游标分页：同一张表、同一个排序、同一个索引
EXPLAIN ANALYZE SELECT * FROM orders WHERE created_at < '2026-11-01 00:00:00'
ORDER BY created_at DESC LIMIT 20;

EXPLAIN: -> Limit: 20 row(s)  (cost=12098 rows=20) (actual time=4.17..4.18 rows=20 loops=1)
    -> Index range scan on orders using idx_created over (created_at < '2026-11-01 00:00:00')
       (reverse), with index condition  (cost=12098 rows=59890) (actual time=4.17..4.18 rows=20 loops=1)
```

| | offset 分页 | 游标分页 |
| --- | ---: | ---: |
| 实际耗时 | 89.6 ms | **4.18 ms** |
| 读了多少行 | **120,000**（全表）+ 排序 96,020 | **20** |
| 代价差 | — | **21×** |

注意第一份计划里的 `Table scan on orders ... rows=120000`：`idx_created` 明明存在，优化器却**主动放弃了它**。原因很物理——用索引翻 96,020 条索引项、每条再回表取整行，就是 9.6 万次随机 IO；比"全表顺序扫 12 万行 + 内存里排个序"更贵。**成本模型选的是总代价更低的那条，不是"有索引就用索引"。**

这就是"索引救不了深分页"的物理原因：`offset` 让回表次数随页码线性增长，不是索引的问题，是分页方式的问题。

代价是这个语句会真跑一遍，**别在生产上对没加 `LIMIT` 的慢查询随手执行**。

## 附：五条实测判读（干净基线）

> 前提：先 `--mode drop` 删掉三条索引，再 `--mode both` 跑一遍。中间那次带着索引跑出来的「改前」列是废数（`#2` 显示 0.2 ms `type=ref`，因为索引还在）。

| # | 病灶 | 改前 | 改后 | type 变化 | 靠什么解决 |
| --- | --- | ---: | ---: | --- | --- |
| 1 | 列上套函数 | 26.9 ms | 4.2 ms | `ALL` → `range` | **改写区间 + 索引**，缺一不可 |
| 2 | 缺索引 | 21.0 ms | 0.5 ms | `ALL`+filesort → `ref` | **纯索引**（`Backward index scan`） |
| 3 | 深分页 | 66.5 ms | 21.0 ms | `ALL`+filesort → `ALL` | **改写（延迟关联）**，索引救不了 |
| 4 | 隐式类型转换 | 37.0 ms | 0.2 ms | `index` → `ref` | **改传参类型**，不加任何索引 |
| 5 | 聚合 | 1.6 ms | 1.0 ms | `index` → `range` | **覆盖索引**，收益最小 |

三条判读：

1. **只有 `#2` 是「加索引」的单纯胜利。** 其余四条分别靠改写 SQL（`#1`、`#3`）、改传参（`#4`）、覆盖索引（`#5`）——所以 DBbrain 的索引建议必须逐条判断。
2. **`#3` 即使改写也只到 21 ms。** 延迟关联去掉了 filesort 和整行读取，但仍要跳过 96,020 条索引项；真正的解法是游标分页（89.6 ms → 4.18 ms，见上节）。
3. **同一基线的测量波动可达 1.8 倍。** `#1` 在「无索引」状态下三次跑出 17.8 / 15.2 / 26.9 ms。所以报告里别写"提升 6.4 倍"这种精确到小数点的结论，写"`type` 从 ALL 变 range、`rows` 从 119780 降到 1321"才站得住。