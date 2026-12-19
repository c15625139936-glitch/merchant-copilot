# PixelQuest · 等保 2.0 三级 → 数据库层映射（本地 0 元版）

> **文档性质**：把 GB/T 22239-2019（等保 2.0）第三级「安全计算环境」中与数据库相关的控制点，逐条对应到本实验环境的**实际实现**与**可复现证据**。
> 本文档对应官方实验手册 Lab6 · Step 8，但**实现方式与云上完全不同**——用自建 MySQL 8.4 单机双实例替代 TDSQL-C + CAM + KMS + CLS，因此每条都标注了「与云上差异」，不把本地妥协包装成合规。
>
> **日期**：2026-12-19 ｜ **角色**：DBA ｜ **版本**：local-free-tier / v1

---

## 0. 环境与范围

| 项 | 值 |
| --- | --- |
| 主库 | `127.0.0.1:3310`，MySQL 8.4.13，datadir `/opt/homebrew/var/mysql-legacy`，server-id=10，`log-bin=legacy-bin` |
| 从库 | `127.0.0.1:3311`，MySQL 8.4.13，datadir `/opt/homebrew/var/mysql-cloud`，server-id=11，`super_read_only=ON` |
| 业务库 | `pixelquest`（players 10000 / items 20 / player_inventory 50000 / match_history 200004） |
| 缓存 | Redis 6379，无密码 |
| 对照实例 | `3306`（初始化源）、`3307`（只读实例）、`3308`（回档，未启动） |
| 云上对应物 | `pixelquest-mysql-primary` + `pixelquest-shanghai-dr` + KMS CMK + CLS 审计主题 |

**一句话说明替代关系**：

| 云上能力 | 本地替代 | 等价度 |
| --- | --- | --- |
| CAM 身份体系（云 API 平面） | 无（仅 DB 账号平面） | 缺失 |
| `REQUIRE SSL` + 证书 | 完全等价 | 100% |
| KMS CMK 静态加密 | `component_keyring_file` + 表级 `ENCRYPTION='Y'` | 算法等价，**密钥保护不等价** |
| CLS 审计日志 | `general_log` 落表 + `performance_schema` | 记录等价，**防篡改不等价** |
| 动态脱敏规则 | 视图 + 授权 | 效果等价，**覆盖范围小** |

---

## 1. 映射总表

| MLPS 2.0 条款 | 要求摘要 | PixelQuest 本地实现 | 证据 | 与云上差异 |
| --- | --- | --- | --- | --- |
| **8.1.4.1** 身份鉴别 | 唯一身份、口令复杂度、定期更换、双因素 | 6 个具名 DB 账号 + 强口令 + `caching_sha2_password`；无 MFA | `lab6/grants.txt` | **未实现 MFA**；云上为 CAM 用户 + MFA |
| **8.1.4.2** 访问控制 | 最小权限、职责分离 | `dba_admin` / `app_rw` / `audit_ro` 三账号分层，DB 级 + 表级 + 列级授权实测 | `lab6/grants.txt` | 等价；云上另有 CAM 策略层 |
| **8.1.4.3** 远程管理安全 | 加密传输、限制管理地址 | 三账号 `REQUIRE SSL`（`ssl_type=ANY`）；明文连接撞 `3159` | `lab6/ssl-status.txt`、`lab6/deny-3159.txt` | 等价 |
| **8.1.5.1** 传输完整性 | 防篡改 | TLS 1.2 `ECDHE-RSA-AES256-GCM-SHA384` / TLS 1.3 `TLS_AES_256_GCM_SHA384` | `lab6/ssl-cipher-tls12.txt`、`lab6/ssl-cipher-tls13.txt` | 等价 |
| **8.1.5.2** 静态数据保密性 | 存储加密 | InnoDB 表级 TDE（`ENCRYPTION='Y'`，AES-256），主密钥由 `component_keyring_file` 托管 | `lab6/encryption-proof.txt` | **主密钥是本地文件而非 KMS CMK**（见 §2.2） |
| **8.1.6.1** 安全审计 | 记录管理操作与高风险行为 | `general_log=ON` + `log_output=TABLE`，覆盖 Connect/Quit/DDL/DML；`log_raw` 默认打码 | `lab6/general-log-sample.txt` | 社区版**无 audit_log 插件**，只能全量记录，无法按策略筛选 |
| **8.1.6.2** 审计记录保护 | 防删除/修改/覆盖，留存 ≥6 个月 | `audit_ro` 仅有 SELECT，无 DELETE；日志表独立于业务库 | `lab6/grants.txt` | **不满足**：DBA 可一条 `SET GLOBAL general_log=OFF` 关闭并 `TRUNCATE`（见 §2.3） |
| **8.1.6.3** 审计记录访问控制 | 授权访问、时间戳完整 | 仅 `audit_ro` 可读；`event_time` 微秒精度 | `lab6/grants.txt` | 等价 |
| **8.1.7.1** 数据备份 | 定期备份、可验证恢复 | `mysqldump` 全量 11 MB + binlog 位点，`CHECKSUM` 双端比对验证 | Lab1 / Lab3 记录 | 云上为自动备份 + 7 天保留 |
| **8.1.7.2** 灾难恢复 | 异地/异机容灾、可切换 | 3310 → 3311 异步复制，实测 **RTO 60 秒 / RPO 1 行** | Lab5 记录、`lab6/replica-tde-break.txt` | 云上为跨地域只读实例 + 自动切换 |
| **8.1.10.1** 个人信息保护 | 最小化采集、展示脱敏 | `players_masked` 视图输出 `p***@pixelquest.example`；`report_ro` 无基表权限 | `lab6/masked-vs-plain.txt`、`lab6/column-priv-leak.txt` | 云上为动态脱敏规则；本地**仅覆盖已建模的视图** |

---

## 2. 逐条论证（四条重点）

### 2.1 · 8.1.4.2 访问控制：为什么 `ALL PRIVILEGES` 恰恰是反模式

建立三账号时用的语句是教科书式的「最小权限」：

```sql
CREATE USER 'dba_admin'@'%' ... ;  GRANT ALL PRIVILEGES ON *.* TO 'dba_admin'@'%' WITH GRANT OPTION;
CREATE USER 'app_rw'@'%'    ... ;  GRANT SELECT,INSERT,UPDATE,DELETE ON pixelquest.* TO 'app_rw'@'%';
CREATE USER 'audit_ro'@'%'  ... ;  GRANT SELECT ON pixelquest.* TO 'audit_ro'@'%';
                                   GRANT PROCESS, REPLICATION CLIENT ON *.* TO 'audit_ro'@'%';
```

但 `SHOW GRANTS FOR 'dba_admin'@'%'` 的输出暴露了一个**真实陷阱**：

> `ALL PRIVILEGES` 在 MySQL 8.0+ **不是"所有已知权限"的静态展开**，而是**展开成当前版本的全部 50+ 个动态权限**，其中包含 `FILE`（可读写服务器任意文件）、`SYSTEM_USER`（可提权为任意账号）、`CONNECTION_ADMIN`（可杀任何连接）、`AUDIT_ADMIN`、`SYSTEM_VARIABLES_ADMIN`（可关审计）。

**合规结论**：8.1.4.2 要求的「最小权限」在 MySQL 里不能用 `ALL PRIVILEGES` 表达——因为它随版本增长，**今天的最小权限明天就变成超权**。生产上必须显式枚举权限项。

**职责分离实证**（本次实测）：

| 账号 | 应能做 | 应被拒 | 实测结果 |
| --- | --- | --- | --- |
| `app_rw` | 四表 DML | DDL | 建表被拒 |
| `audit_ro` | 读四表 + `mysql.slow_log` | 任何写入 | `INSERT` 被拒（1142） |
| `dba_admin` | 一切 | — | 通过 |

> **踩坑记录**：把「应成功的 DELETE」和「应被拒的 DROP」写在同一条 `-e` 里时，autocommit 让 DELETE 真的提交了，`players` 少一行（10000 → 9999）。教训：**测权限边界必须包在 `START TRANSACTION … ROLLBACK` 里，或用只读副本测**。

### 2.2 · 8.1.5.2 静态加密：算法实现了，密钥保护没有

TDE 取证链（四条证据闭合）：

| 证据 | 值 |
| --- | --- |
| `information_schema.INNODB_TABLESPACES.ENCRYPTION` | `players_plain → N`，`players_enc → Y` |
| `SHOW CREATE TABLE` | 末尾 `ENCRYPTION='Y'` |
| `CHECKSUM TABLE` | 两表均 `18118048`（与原 `players` 相同）= **数据一致** |
| `grep -a -c player_000001 *.ibd` | 明文 **3**，加密 **0** = **磁盘字节不同** |

**加密成立，但 8.1.5.2 只满足了字面要求，没满足实质要求**：

- 云上 TDSQL-C 的主密钥存放在 **KMS CMK**，密钥材料永不离开 HSM，DBA 拿不到；
- 本地 `component_keyring_file` 的主密钥就是磁盘上一个**普通文件** `/opt/homebrew/var/mysql-keyring/keyring`，**任何能读该文件的人都能解密整个库**。

因此本地 TDE 的威胁模型是「防止 `.ibd` 文件被单独拷走」，**防不住主机沦陷**。这一条必须在合规文档里诚实降级为「部分满足」。

**本次实验发现的配置脆弱点（三条，都是真实隐患）**：

1. `plugin_dir` 里带 Cellar 版本号（`/opt/homebrew/Cellar/mysql@8.4/8.4.13.1_1/lib/plugin/`）→ `brew upgrade` 后组件配置**连带丢失**，加密表直接不可读。
2. 组件清单 `mysqld.my` 必须放在 **mysqld 二进制同目录**，放 `plugin_dir` 会被静默忽略（日志里连"加载尝试"都没有）。已 `chmod 444`——**清单文件可写 = 可被植入任意恶意组件**。
3. **加 TDE 会打断复制**：`ALTER TABLE … ENCRYPTION='Y'` 是 DDL，DDL 在复制里恒为语句级，备库必须**用自己的 keyring 重建加密表**，否则 `ERROR 3185 Can't find master key`，SQL 线程停摆。本次实测复现：`Exec_Source_Log_Pos` 卡在 158、1.3 MB binlog 堆积、`Seconds_Behind_Source` 显示 `NULL`（不是大数字）。

> **运维推论**：给在跑的复制链路加 TDE 前，必须先确认备库 keyring 就绪，否则一次 `ALTER` 即可停摆，且**监控上不会有醒目告警**。

### 2.3 · 8.1.6 审计：满足了"记录"，没满足"防篡改"

**能力盘点（诚实）**：MySQL 8.4 **社区版不含 `audit_log` 插件**（企业版功能），所以云上 CLS 那套"按策略采集 + 180 天留存 + 独立 ACL"无法一比一复刻。

本地实现的审计证据（实测）：

```
event_time                 user_host                            thread_id  command_type  sql
16:30:52.287593  [root] @ localhost [127.0.0.1]                    16  Connect   root@localhost on  using SSL/TLS
16:30:52.289327  root[root] @ localhost [127.0.0.1]                16  Query     CREATE DATABASE audit_test_db
16:30:52.290865  root[root] @ localhost [127.0.0.1]                16  Query     CREATE TABLE audit_test_db.t1(...)
16:30:52.299187  root[root] @ localhost [127.0.0.1]                16  Query     DROP DATABASE audit_test_db
16:30:52.306878  root[root] @ localhost [127.0.0.1]                16  Quit
```

**四条判读**：

1. `thread_id` 把「连接 → 4 条操作 → 断开」串成完整会话，审计的对象是**会话**而非孤立语句。
2. `Connect` 行自带 `using SSL/TLS`——**审计日志能自证连接是加密的**，把 8.1.4.3 与 8.1.6.1 打通。
3. `Quit` 也留痕，否则无法判断会话是否结束。
4. 整批 4 条语句集中在 **11.6 毫秒**内（`.289327 → .299187`），微秒精度才能还原操作顺序。

**两处致命缺陷，都实测过：**

**缺陷 A · 密码打码只是默认值，一个变量就能关掉**

```
log_raw = OFF（默认） →  CREATE USER 'tmp_leak'@'%' IDENTIFIED BY <secret>
log_raw = ON          →  CREATE USER 'tmp_leak2'@'%' IDENTIFIED BY 'PlainT3xt_Secret9'
```

**同一实例、同一句 SQL、同一个密码，唯一差别是 `log_raw` 的值。** 而 `log_raw` 是**动态全局变量，不需要重启**——这意味着"日志里有没有密码"取决于有没有人为了排障临时打开它。

> **合规动作**：8.1.4.1 的检查点不是"日志里有没有密码"，而是**「`@@log_raw` 是否为 0」**，这是一条可以直接写进巡检脚本的断言。

**缺陷 B · 审计开关掌握在被审计者手里**

`SET GLOBAL general_log=OFF` + `TRUNCATE TABLE mysql.general_log` 两条命令即可抹除全部记录，而执行者正是 DBA。**8.1.6.2「审计记录保护」在本地方案中不成立**。

**替代方案 `performance_schema` 更不行**，三条硬伤（均实测）：

| 硬伤 | 实测值 | 后果 |
| --- | --- | --- |
| 环形缓冲 | `events_statements_history_long_size = 10000` | QPS 100 的库 100 秒冲干净 |
| 重启清零 | 3310 重启后 Lab4 的慢 SQL 全部消失 | 无历史回溯 |
| 无账号列 | `ERROR 1054: Unknown column 'USER'`，账号只能 join `threads` 表，而 `threads` 只留存活连接 | **答不出"谁干的"** |

**结论**：`performance_schema` 是「诊断」工具（`events_statements_summary_by_digest` 就是 DBbrain 慢 SQL 榜单的同源数据），**不是审计工具**。

### 2.4 · 8.1.10.1 个人信息保护：视图能脱敏，`GRANT` 不能

**成功路径（视图 + 只授视图）**：

```sql
CREATE VIEW pixelquest.players_masked AS
SELECT player_id, username,
       CONCAT(LEFT(SUBSTRING_INDEX(email,'@',1),1),'***@',SUBSTRING_INDEX(email,'@',-1)) AS email,
       country, vip_tier, created_at
FROM pixelquest.players;

GRANT SELECT ON pixelquest.players_masked TO 'report_ro'@'%';   -- 只授视图，不授基表
```

实测：

```
report_ro → SELECT ... FROM players_masked  →  p***@pixelquest.example   ✔ 脱敏
report_ro → SELECT email FROM players       →  ERROR 1142 ... denied for table 'players'  ✔ 挡住基表
```

**失败路径（列级授权 = 假脱敏）**：

```sql
GRANT SELECT(player_id, username, email) ON pixelquest.players TO 'col_probe'@'%';
```

实测：

```
col_probe → SELECT email FROM players  →  player_000001@pixelquest.example   ✘ 完整明文
col_probe → SELECT * FROM players      →  ERROR 1142 ... denied for table 'players'
```

**`SELECT *` 被拒、`SELECT email` 拿到完整明文——两件事同时成立。**

这是本节最值得记住的一条：**列级权限管的是"能点哪些列"，不是"列里的值长什么样"。** 脱敏只能靠**视图、代理层或数据安全治理平台**，靠 `GRANT` 永远做不到。

**另一个真实权衡**：本视图保留首字母 + 域名后，10000 个 `player_00000X@…` 全部退化成同一个 `p***@pixelquest.example`，**报表彻底失去区分度**。脱敏策略必须在「隐私」与「下游可用性」之间选点——保留首尾、按长度补位、或按 `country` 分桶都是常见折中。

---

## 3. 差距清单（Gaps，诚实标注）

| # | 差距 | 条款 | 整改方向 | 风险等级 |
| --- | --- | --- | --- | --- |
| 1 | **无 MFA**，仅单因素口令 | 8.1.4.1 | 上云或接 PAM/堡垒机做二次认证 | 高 |
| 2 | **主密钥为本地明文文件**，主机沦陷即全库可解 | 8.1.5.2 | 换 `component_keyring_encrypted_file` 或接外部 KMS/HSM | 高 |
| 3 | **审计可被 DBA 一条命令关闭**，无异地留存 | 8.1.6.2 | 装 audit 插件 + 日志外发 CLS/ELK + 独立 ACL | 高 |
| 4 | 社区版无审计插件，只能全量记 `general_log`，性能与磁盘代价高 | 8.1.6.1 | 同 #3 | 中 |
| 5 | 密钥轮转未实施（无自动轮转，也无 `ALTER INSTANCE ROTATE INNODB MASTER KEY` 演练） | 8.1.5.2 | 建立 90 天轮转流程 | 中 |
| 6 | 脱敏仅覆盖已建模视图，新增表默认不脱敏 | 8.1.10.1 | 建立"新表上线必须评估脱敏"的门禁 | 中 |
| 7 | 复制链路与 TDE 冲突，需靠 `REPLICATE_WILD_IGNORE_TABLE` 排除加密表 | 8.1.7.2 | 备库独立 `plugin_dir` + 独立 keyring | 中 |
| 8 | 备份仅单机本地 `mysqldump`，无异地副本 | 8.1.7.1 | 备份异地存放 + 定期恢复演练 | 中 |
| 9 | 无 CAM 层，云 API 平面与数据平面未分离 | 8.1.4.2 | 上云或引入堡垒机单点 | 中 |

---

## 4. 本次实验暴露的三个"纸面上看不出来"的运维风险

1. **一个字母的笔误让实例在"明文密码 + 全量日志"下多跑了十几分钟**（`mysql` 打成 `ysql`，命令未执行，屏幕只显示 `command not found`，无任何告警）。
   → 安全配置必须由**配置管理与巡检脚本**执行，不能靠手敲。

2. **复制故障会伪装成健康**：`Replica_IO_Running: Yes` + `Seconds_Behind_Source: NULL` + `Last_IO_Error` 空，看起来一切正常，实际 SQL 线程已死、1.3 MB 未回放。
   → 监控必须**同时断言 `Replica_SQL_Running` 与 `Last_SQL_Error`**，单看 IO 线程等于没看。

3. **`ALL PRIVILEGES` 会随版本静默扩张**：今天够用的授权，升级后自动多出 `FILE`、`SYSTEM_USER` 等权限。
   → 权限必须显式枚举，且升级前复核 `SHOW GRANTS`。

---

## 5. 签署

| 角色 | 姓名 | 日期 |
| --- | --- | --- |
| DBA | 陈建元 | 2026-12-19 |
| 合规复核 | —（本地实验跳过） | — |
| 技术负责人 | —（本地实验跳过） | — |

> 说明：本文档为**个人实验产物**，用于备考腾讯云 TCCA 工程师级认证与自建环境合规自查，不具备正式等保测评效力。所有「与云上差异」均已显式标注，未将本地妥协表述为合规达成。