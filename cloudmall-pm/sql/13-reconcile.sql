-- ============================================================
-- M15 · 对账单比对：账单 / 差异 / 处理动作
--
-- 对账的本质不是"读文件"，是**给每一种不一致指定一个动作**。
-- 只比对不处理 = 每天生成一堆红字，一周后没人看。
-- 所以这里三张表的结构是：
--   recon_batch     一次对账（渠道 + 账期 + 账单总额）
--   recon_bill_row  渠道账单的每一行（他说的）
--   recon_diff      差异的每一行（差在哪、差多少、谁负责、怎么处理）
--
-- 四类差异是穷举的（ENUM 就是穷举）：
--   AMOUNT 金额不符      —— 他说的钱和我不一样
--   STATUS 状态不符      —— 他说失败我说成功（最危险：钱可能没到）
--   SHORT  我方有他无     —— 我记了成功，账单里没有（短款）
--   LONG   他有我无       —— 账单里有，我库里没有（长款/漏单）
-- ============================================================

CREATE TABLE IF NOT EXISTS recon_batch (
  id           INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  batch_no     VARCHAR(32) NOT NULL,
  channel_no   VARCHAR(32) NOT NULL,
  bill_date    DATE NOT NULL,
  total_amount DECIMAL(12,2) NOT NULL DEFAULT 0.00 COMMENT '账单总额，必须等于明细行合计',
  row_count    INT UNSIGNED NOT NULL DEFAULT 0,
  status       ENUM('LOADED','CHECKED','CLOSED') NOT NULL DEFAULT 'LOADED',
  created_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_batch (batch_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='对账批次';

CREATE TABLE IF NOT EXISTS recon_bill_row (
  id                 INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  batch_no           VARCHAR(32) NOT NULL,
  channel_trade_no   VARCHAR(64) NOT NULL COMMENT '渠道流水号（对账的唯一钥匙）',
  our_pay_no         VARCHAR(32) DEFAULT NULL COMMENT 'NULL = 我们库里没有这笔（长款）',
  amount             DECIMAL(10,2) NOT NULL COMMENT '渠道说的金额',
  our_amount         DECIMAL(10,2) NOT NULL DEFAULT 0.00 COMMENT '我方金额（长款为 0）',
  channel_status     VARCHAR(16) NOT NULL,
  our_status         VARCHAR(16) DEFAULT NULL,
  match_result       ENUM('MATCH','AMOUNT','STATUS','LONG') NOT NULL DEFAULT 'MATCH',
  trade_time         DATETIME DEFAULT NULL,
  UNIQUE KEY uk_batch_trade (batch_no, channel_trade_no),
  KEY idx_pay (our_pay_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='渠道账单明细';

CREATE TABLE IF NOT EXISTS recon_diff (
  id             INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  batch_no       VARCHAR(32) NOT NULL,
  diff_type      ENUM('AMOUNT','STATUS','SHORT','LONG') NOT NULL,
  channel_trade_no VARCHAR(64) DEFAULT NULL,
  pay_no         VARCHAR(32) DEFAULT NULL,
  channel_amount DECIMAL(10,2) NOT NULL DEFAULT 0.00,
  our_amount     DECIMAL(10,2) NOT NULL DEFAULT 0.00,
  diff_amount    DECIMAL(10,2) NOT NULL DEFAULT 0.00 COMMENT '渠道 − 我方（正=他多，负=他少）',
  handle_action  ENUM('NONE','POST_FIX','REVERSE','HOLD','ALERT') NOT NULL DEFAULT 'NONE'
                 COMMENT 'NONE=未处理（禁止出现，R19 会抓）',
  status         ENUM('OPEN','HANDLED') NOT NULL DEFAULT 'OPEN',
  note           VARCHAR(128) DEFAULT NULL,
  created_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  handled_at     DATETIME DEFAULT NULL,
  KEY idx_batch_type (batch_no, diff_type),
  KEY idx_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='对账差异（每行必须被指派动作）';