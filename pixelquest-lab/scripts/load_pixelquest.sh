#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# PixelQuest 一键导入器（0 元版实验室 · 第 1 步）
#
# 用法：
#   ./load_pixelquest.sh                      # 默认 127.0.0.1:3306 root 空密码
#   ./load_pixelquest.sh 127.0.0.1 3306 root '你的密码'
#   PIXELQUEST_ASSETS=~/xxx/assets-CN ./load_pixelquest.sh
#
# 做四件事：开 local_infile → 建库建表 → 灌 26 万行 CSV → 平移时间轴并验收
# 可重复执行（schema.sql 自带 DROP TABLE，时间平移是幂等的）
# ---------------------------------------------------------------------------
set -euo pipefail

HOST="${1:-127.0.0.1}"
PORT="${2:-3306}"
USER="${3:-root}"
PASS="${4:-}"
ASSETS="${PIXELQUEST_ASSETS:-$HOME/pixelquest-lab/assets-CN}"
SEED="$ASSETS/seed-data"

if [ ! -f "$SEED/schema.sql" ]; then
  echo "✗ 找不到 $SEED/schema.sql" >&2
  echo "  先解压课程物料包，或设置 PIXELQUEST_ASSETS 指向 assets-CN 目录" >&2
  exit 1
fi

# --- 0) 缺 CSV 就按固定种子生成（seed=42，结果可复现） -----------------------
if [ ! -f "$SEED/match_history.csv" ]; then
  echo "[0/4] CSV 不存在，按固定种子生成（约 10 秒）..."
  ( cd "$SEED" && python3 generate_seed_data.py )
fi

# --- 密码用 --password= 形式：裸 -p 会被当成"交互式索要密码"，空密码时挂死 ---
MYSQL=(mysql -h "$HOST" -P "$PORT" -u "$USER" "--password=$PASS" \
       --local-infile=1 --default-character-set=utf8mb4)

echo "[1/4] 打开服务端 local_infile ..."
"${MYSQL[@]}" -e "SET GLOBAL local_infile=ON" 2>/dev/null \
  || echo "      ⚠ 跳过（当前账号无 SUPER）。若下一步报 3948，换高权限账号执行 SET GLOBAL local_infile=ON;"

echo "[2/4] 建库建表（drop 后重建，pixelquest 库里的旧数据会没）..."
"${MYSQL[@]}" < "$SEED/schema.sql"

echo "[3/4] 灌数据：players 1万 / inventory 5万 / match_history 20万 ..."
"${MYSQL[@]}" pixelquest <<SQL
LOAD DATA LOCAL INFILE '$SEED/players.csv'
INTO TABLE players
FIELDS TERMINATED BY ',' OPTIONALLY ENCLOSED BY '"' LINES TERMINATED BY '\n' IGNORE 1 LINES
(username,email,country,vip_tier,created_at);

LOAD DATA LOCAL INFILE '$SEED/player_inventory.csv'
INTO TABLE player_inventory
FIELDS TERMINATED BY ',' OPTIONALLY ENCLOSED BY '"' LINES TERMINATED BY '\n' IGNORE 1 LINES
(player_id,item_id,qty,acquired_at);

LOAD DATA LOCAL INFILE '$SEED/match_history.csv'
INTO TABLE match_history
FIELDS TERMINATED BY ',' OPTIONALLY ENCLOSED BY '"' LINES TERMINATED BY '\n' IGNORE 1 LINES
(player_id,score,won,played_at);
SQL

echo "[4/4] 平移时间轴（数据冻结在 2026-01-01）+ 验收 ..."
"${MYSQL[@]}" pixelquest <<'SQL'
SET @shift = DATEDIFF(CURDATE(), (SELECT DATE(MAX(played_at)) FROM match_history));
UPDATE match_history SET played_at = DATE_ADD(played_at, INTERVAL @shift DAY);

SELECT @shift AS shift_days, MIN(played_at) AS earliest, MAX(played_at) AS latest FROM match_history;
SELECT 'players' AS tbl, COUNT(*) AS n FROM players
UNION ALL SELECT 'items', COUNT(*) FROM items
UNION ALL SELECT 'player_inventory', COUNT(*) FROM player_inventory
UNION ALL SELECT 'match_history', COUNT(*) FROM match_history;
SELECT COUNT(*) AS last_30d FROM match_history WHERE played_at > NOW() - INTERVAL 30 DAY;
SQL

echo "✓ 完成。期望：10000 / 20 / 50000 / 200000，last_30d 约 33000"