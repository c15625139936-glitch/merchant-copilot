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

它会显示 `(cost=... rows=59890) (actual time=0.05..0.09 rows=20 loops=1)`——**估算 59890、实际 20**，一眼就能看出 `rows` 的估算性质。

代价是这个语句会真跑一遍，**别在生产上对没加 `LIMIT` 的慢查询随手执行**。