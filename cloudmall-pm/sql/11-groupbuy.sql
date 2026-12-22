-- ============================================================
-- M13 · 拼团：三张表 + 一个"占位"字段
--
-- 拼团的全部难度集中在一个计数器上：joined_count。
-- 它必须在并发下满足两个不可能同时违反的性质：
--   ① 不超过 need_members（否则"4 人成 3 人团"）
--   ② 成团那一刻恰好等于 need_members（否则"人都到了却不成团"）
-- 满足方式不是"先查再改"，而是条件更新的一次 CAS：
--   UPDATE ... SET joined_count=joined_count+1
--   WHERE instance_no=? AND status='FORMING' AND joined_count<need_members
-- rowcount=0 就代表"名额没了"，这一次参团必须失败。
-- ============================================================

CREATE TABLE IF NOT EXISTS group_buy (
  id           INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  sku_id       INT UNSIGNED NOT NULL,
  group_price  DECIMAL(10,2) NOT NULL COMMENT '拼团价（3 人团通常比日常价低 30%~40%）',
  min_members  TINYINT NOT NULL COMMENT '成团人数',
  valid_hours  SMALLINT NOT NULL DEFAULT 24 COMMENT '开团后多少小时内必须成团',
  status       ENUM('ONLINE','OFFLINE') NOT NULL DEFAULT 'ONLINE',
  start_at     DATETIME NOT NULL,
  end_at       DATETIME NOT NULL,
  KEY idx_sku (sku_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='拼团活动（模板）';

CREATE TABLE IF NOT EXISTS group_instance (
  instance_no      VARCHAR(32) PRIMARY KEY COMMENT '团号，一次参团唯一',
  group_buy_id     INT UNSIGNED NOT NULL,
  leader_member_id INT UNSIGNED NOT NULL,
  need_members     TINYINT NOT NULL,
  joined_count     TINYINT NOT NULL DEFAULT 0 COMMENT '有效占位数（PENDING+PAID），释放时要减回来',
  status           ENUM('FORMING','SUCCESS','FAILED') NOT NULL DEFAULT 'FORMING',
  expire_at        DATETIME NOT NULL,
  success_at       DATETIME DEFAULT NULL,
  created_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_status_expire (status, expire_at),
  KEY idx_leader (leader_member_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='团实例（一个团）';

CREATE TABLE IF NOT EXISTS group_member (
  id          INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  instance_no VARCHAR(32) NOT NULL,
  member_id   INT UNSIGNED NOT NULL,
  order_no    VARCHAR(32) DEFAULT NULL COMMENT '参团生成的订单（先占位后下单，可能短暂为空）',
  pay_no      VARCHAR(32) DEFAULT NULL,
  is_leader   TINYINT(1) NOT NULL DEFAULT 0,
  status      ENUM('PENDING','PAID','RELEASED','REFUNDED') NOT NULL DEFAULT 'PENDING'
              COMMENT 'PENDING=已占位未付款 RELEASED=超时被释放 REFUNDED=团失败已退款',
  joined_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_inst_member (instance_no, member_id) COMMENT '同一个团同一人只能一次（第二道幂等）',
  KEY idx_member (member_id),
  KEY idx_order (order_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='参团记录';

-- ------------------------------------------------------------
-- 种子：蜡烛（SKU 9，89 元 / 极简家居）做 59 元 3 人团
-- 拼团价用促销引擎表达（type=GROUP_BUY，rule={"groupPrice":59}），
-- 这样金额链路完全复用 place_order，R2/R4 自动继续成立。
-- 已知缺口：这个促销对"所有买 SKU 9 的人"都生效，没有"必须参团"的准入校验。
-- ------------------------------------------------------------
INSERT IGNORE INTO group_buy (id, sku_id, group_price, min_members, valid_hours, status, start_at, end_at)
VALUES (1, 9, 59.00, 3, 24, 'ONLINE', '2026-01-01 00:00:00', '2030-12-31 23:59:59');

INSERT IGNORE INTO promotion
  (id, merchant_id, type, name, rule_json, scope_json, start_at, end_at, priority, exclusive_group, stackable, status)
VALUES
  (6, 3, 'GROUP_BUY', '蜡烛 59 元 3 人团', '{"groupPrice":59.00}', '{"skuIds":[9]}',
   '2026-01-01 00:00:00', '2030-12-31 23:59:59', 20, 'ITEM', 0, 'ONLINE');