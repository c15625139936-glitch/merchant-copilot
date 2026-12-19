# PixelQuest 实验 · 0 元本地版执行手册

配套腾讯云《数据库工程师·实验手册》的本地替代路线。**本仓库只放脚本与手册，不放课程原物料**（PDF / schema.sql / CSV 版权归腾讯云，请用课程页下载的 `assets-CN`）。

八个实验的整体设计见 `../tencentdb-ops/docs/09-官方实验手册0元版.md`；本文是**逐步执行卡**，每一步都写明「命令 → 原理 → 回贴怎么判读」。

## 0. 准备

```bash
# 拉最新代码
cd ~/merchant-copilot && git pull --rebase origin main

# 解压课程物料（如果你还没解压）
mkdir -p ~/pixelquest-lab && cd ~/pixelquest-lab
unzip -q ~/Downloads/tc-db-associate-lab-materials-cn.zip

# 给导入器执行权限
chmod +x ~/merchant-copilot/pixelquest-lab/scripts/load_pixelquest.sh
```

导入器默认去 `~/pixelquest-lab/assets-CN` 找物料；放在别处就传环境变量：
`PIXELQUEST_ASSETS=/path/to/assets-CN`。

---

## 第 1 步 · 导入数据

```bash
~/merchant-copilot/pixelquest-lab/scripts/load_pixelquest.sh
```

**为什么这么做**

课程物料里的 `load-seed.sh` 用 `-p${PASS}` 传密码。MySQL 客户端的规则是：`-p` 后紧跟密码，`-p` 后为空等于"交互式索要密码"。你的 root 是空密码，所以那个脚本会停在 `Enter password:` 上挂住。本仓库的导入器改成 `--password=` 形式（空值也安全），并顺手做了三件手工容易漏的事：打开 `local_infile`、灌完按当天日期平移时间轴、打印验收数字。

**回贴怎么判读**

正常输出长这样，四段各看一个点：

```
[1/4] 打开服务端 local_infile ...
[2/4] 建库建表（drop 后重建...）
[3/4] 灌数据：players 1万 / inventory 5万 / match_history 20万 ...
[4/4] 平移时间轴（数据冻结在 2026-01-01）+ 验收 ...
shift_days  earliest             latest
       352  2026-06-22 00:03:10  2026-12-18 23:59:48
tbl                n
players        10000
items             20
player_inventory 50000
match_history   200000
last_30d
   33149
```

| 看什么 | 正常值 | 异常意味着 |
| --- | --- | --- |
| `[1/4]` 有没有 ⚠ | 没有 | 有 ⚠ 说明权限不足，后面报 `3948` 就回头用高权限账号开 `local_infile` |
| `shift_days` | 300–400 | 是 0 说明数据已经是今天的（重复执行），不是错 |
| `latest` | 今天日期 | 停在 2025-12-31 说明 UPDATE 没执行 |
| 四表行数 | 10000/20/50000/200000 | 少行 = CSV 有脏行，或少的是 0 说明 `LOAD DATA` 静默失败 |
| `last_30d` | 约 33000 | 0 = 时间没平移；200000 = 平移把全部数据压进 30 天了（`@shift` 算错） |

**原理补充**：为什么必须平移？`generate_seed_data.py` 把"现在"硬编码成 `datetime(2026, 1, 1)`，所以 20 万条对局全在 2025-07 ~ 2025-12。而 Lab1 的慢查询是 `played_at > NOW() - INTERVAL 30 DAY`，不平移就命中 0 行——慢查询会 0.3ms 返回，Lab4 就无从谈起。

---

## 第 2 步 · 三种方式连接

```bash
# ① 交互式（等价于云上的 DMC 网页控制台）
mysql -h 127.0.0.1 -P 3306 -u root pixelquest
```

进去后执行 `SELECT COUNT(*) FROM match_history;` 再 `exit`。

```bash
# ② 一次性 CLI（等价于云上的 mysql 客户端连接）
mysql -h 127.0.0.1 -P 3306 -u root pixelquest -e "SELECT username,country,vip_tier FROM players LIMIT 5;"
```

```bash
# ③ Python 业务脚本（等价于云上跑后端代码）
cd ~/pixelquest-lab/assets-CN/lab-code
export DB_HOST=127.0.0.1 DB_PORT=3306 DB_USER=root DB_PASS='' DB_NAME=pixelquest
python3 lab1/lab1_game_backend.py
```

**为什么用 `-h 127.0.0.1`**：不带 `-h` 时 mysql 走 unix socket，路径不一致会报 `ERROR 2002`。带上 `-h` 强制走 TCP，和云上实例的行为一致（云上本来就没有 socket）。

**回贴怎么判读**

```
[    0.4 ms] login by username               rows=1
[    0.6 ms] profile inventory               rows=5
[    1.1 ms] top VIPs by country             rows=10
[  118.7 ms] recent matches for player [SLOW] rows=6
```

| 行 | 判读 |
| --- | --- |
| 第 1 行 `rows=1` | `username` 有唯一索引，等值查询命中 1 行 |
| 第 2 行 `rows=5` | 一名玩家平均 5 件装备，JOIN 走 `idx_player` |
| 第 3 行 `rows=10` | `LIMIT 10` 生效 |
| 第 4 行 `rows=6`、耗时 100ms 量级 | **这是 Lab4 的猎物**：`match_history` 没有 `(player_id, played_at)` 索引，扫 20 万行只出 6 行 |
| 第 4 行 `rows=0` | 时间没平移，回第 1 步 |
| 报 `Access denied` | `DB_PASS` 没清空或 root 有密码，改成实际密码 |

---

## 第 3 步 · 备份（云上叫"自动备份"）

```bash
mkdir -p ~/pixelquest-lab/sql
mysqldump -h 127.0.0.1 -P 3306 -u root \
  --single-transaction --source-data=2 --databases pixelquest \
  > ~/pixelquest-lab/sql/pixelquest_$(date +%F).sql

head -30 ~/pixelquest-lab/sql/pixelquest_*.sql | grep -E "CHANGE|GTID|CREATE DATABASE"
```

**为什么加这两个参数**

- `--single-transaction`：InnoDB 下用一致性快照导出，不锁表。云上备份"业务无感"就是这个原理。
- `--source-data=2`：在 dump 头部写一条注释形式的 binlog 位点。**这是 PITR 的锚点**——将来拿这份备份做回档，就从这个位点往后回放 binlog。不加这个参数，备份只能恢复到"备份那一刻"，加了你才有"任意秒"的能力。

**回贴怎么判读**

看到类似这样即可：

```
-- CHANGE REPLICATION SOURCE TO SOURCE_LOG_FILE='mysql-bin.000003', SOURCE_LOG_POS=1234;
CREATE DATABASE /*!32312 IF NOT EXISTS*/ `pixelquest` /*!40100 DEFAULT CHARACTER SET utf8mb4 */;
```

| 现象 | 含义 |
| --- | --- |
| 有 `CHANGE REPLICATION SOURCE TO ... LOG_POS=数字` | 位点锚点写进去了，可做 PITR |
| 没有这一行 | 漏了 `--source-data=2`，重导 |
| 文件几十 MB、grep 到 `CREATE DATABASE` | 备份含建库语句，恢复时不必先建库 |
| 报 `mysqldump: Got error: 1044` | 账号没有 `SELECT, LOCK TABLES, SHOW VIEW` 权限 |

**顺手验证备份可用**（很多人只备份不演练）：

```bash
mysql -h 127.0.0.1 -P 3306 -u root -e "CREATE DATABASE IF NOT EXISTS pq_restore_check;"
sed 's/`pixelquest`/`pq_restore_check`/g' ~/pixelquest-lab/sql/pixelquest_*.sql \
  | mysql -h 127.0.0.1 -P 3306 -u root
mysql -h 127.0.0.1 -P 3306 -u root pq_restore_check -e "SELECT COUNT(*) FROM match_history;"
mysql -h 127.0.0.1 -P 3306 -u root -e "DROP DATABASE pq_restore_check;"
```

**判读**：`COUNT(*)` 必须等于 200000。这是"备份能恢复"的唯一证据——只看 dump 文件大小不算。

---

## 常见报错速查

| 报错 | 原因 | 修法 |
| --- | --- | --- |
| `ERROR 3948 Loading local data is disabled` | 服务端 `local_infile=OFF` | `mysql ... -e "SET GLOBAL local_infile=ON"` |
| `ERROR 2002` socket | 没带 `-h` | 一律 `-h 127.0.0.1` |
| `ERROR 1045 Access denied` | 密码/CAM 式权限 | 核对 `DB_PASS`；若是账号被要求 SSL，见 `docs/09` 的三码分层 |
| `ERROR 1062 Duplicate entry` | 重复灌数 | 导入器自带 DROP，重跑即可 |
| 停在 `Enter password:` | 裸 `-p` | 用 `--password=xxx` |
| `rows=0`（慢查询） | 时间未平移 | 重跑导入器第 4 段 |

---

## 实验记录

| 实验 | 状态 | 记录 |
| --- | --- | --- |
| Lab1 实例与连接 | ✅ 完成 2026-12-18 | [`docs/L1-本地实验记录.md`](docs/L1-本地实验记录.md) |
| Lab2 只读实例与缓存 | ✅ 完成 2026-12-19 | [`docs/L2-本地实验记录.md`](docs/L2-本地实验记录.md) |
| Lab3 迁移演练 | ✅ 完成 2026-12-19 | [`docs/L3-本地实验记录.md`](docs/L3-本地实验记录.md) |
| Lab4 慢查询与索引 | ✅ 完成 2026-12-19 | [`docs/L4-本地实验记录.md`](docs/L4-本地实验记录.md) |
| Lab5 主备切换与 RTO/RPO | ✅ 完成 2026-12-19 | [`docs/L5-本地实验记录.md`](docs/L5-本地实验记录.md) |
| Lab6 安全加固与合规审计 | ✅ 完成 2026-12-19 | [`docs/L6-本地实验记录.md`](docs/L6-本地实验记录.md) · [`MLPS 映射`](submissions/lab6/MLPS-2.0-L3-mapping.md) |
| Lab7 TDSQL-C 与分布式分片 | ✅ 完成 2026-12-19 | [`docs/L7-本地实验记录.md`](docs/L7-本地实验记录.md) |
| Lab8 PostgreSQL + 备份恢复 | ✅ 完成 2026-12-19 | [`docs/L8-本地实验记录.md`](docs/L8-本地实验记录.md) |
| **总结 · 能力链与考纲覆盖** | ✅ 完成 2026-12-19 | [`docs/L0-八实验总结与考纲覆盖.md`](docs/L0-八实验总结与考纲覆盖.md) |

> 八个实验全部完成。**从哪开始读**：先看 [`docs/L0-八实验总结与考纲覆盖.md`](docs/L0-八实验总结与考纲覆盖.md) 的覆盖率表和 22 条速查卡，再按需回看各 Lab 细节。

## 后面的实验

| 实验 | 入口 |
| --- | --- |
| Lab2 Redis + 只读实例 | `lab-code/lab2/*`，`DB_PORT_RW_SPLIT=3307` |
| Lab3 迁移演练 | 需先建 3310/3311 两个实例，见 `docs/09` 第二节 |
| Lab4 慢查询调优 | 慢日志 + `EXPLAIN ANALYZE` + 加索引对比 |
| Lab5 主备切换 | 3310↔3311，测 RTO |
| Lab6 安全合规 | 三账号 + `REQUIRE SSL` + TDE + `general_log` + 脱敏视图（见 `docs/L6`） |
| Lab7 分片模拟 | 三 schema（`pq_shard0/1/2`）+ 路由与聚合陷阱（见 `docs/L7`） |
| Lab8 PostgreSQL | `brew install postgresql@16` |

每完成一个实验，把输出贴回来，先判读再进下一个。