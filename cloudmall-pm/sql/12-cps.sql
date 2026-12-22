-- ============================================================
-- M14 · CPS 分销：渠道 / 推广链接 / 归因 / 结算单
--
-- 四条表，一条主线：
--   cps_channel  谁在推（推客/机构，佣金率挂在这里）
--   cps_link     用什么推（渠道码 + 落地 SKU，NULL=全店）
--   cps_order    哪一单算他的（一单一条，order_no 唯一 —— 归因唯一性是硬约束）
--   cps_settle   什么时候给他钱（按月/按期结，结完不改历史，只挂反向流水）
--
-- 三个"看起来是产品问题、其实是账务问题"的决定，都写在下面：
--   ① 佣金基数 = 商品实付（不含运费）—— 运费不是收入，给佣金等于平台倒贴
--   ② 结算发生在「确认收货 + 售后期结束」之后 —— 付款就结 = 拿未来要退的钱发工资
--   ③ 已结算后再退款 → 挂反向流水，绝不修改历史结算单（和 BUG-115 同一套）
-- ============================================================

-- ------------------------------------------------------------
-- 先改枚举：CPS 佣金不是「平台向商家抽佣」，混用会让 R6b 把两笔钱算成一笔
-- 老库已存在 fund_flow，所以必须走迁移；01-schema.sql 不动（单一事实源 = 迁移脚本）
-- ------------------------------------------------------------
ALTER TABLE fund_flow MODIFY action
  ENUM('FREEZE','UNFREEZE','COMMISSION','COMMISSION_REV','SUBSIDY','REFUND','BILL','CPS_COMMISSION','CPS_REV')
  NOT NULL COMMENT 'REV 结尾 = 反向流水（冲回），不改旧流水只挂新账';

CREATE TABLE IF NOT EXISTS cps_channel (
  id          INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  channel_no  VARCHAR(32) NOT NULL,
  name        VARCHAR(64) NOT NULL,
  member_id   INT UNSIGNED DEFAULT NULL COMMENT '推客本人；NULL=机构/外部渠道',
  rate        DECIMAL(6,4) NOT NULL DEFAULT 0.0500 COMMENT '佣金率，5% 存 0.0500',
  status      ENUM('ONLINE','OFFLINE') NOT NULL DEFAULT 'ONLINE',
  created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_channel_no (channel_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='分销渠道（推客）';

CREATE TABLE IF NOT EXISTS cps_link (
  link_no     VARCHAR(32) PRIMARY KEY COMMENT '渠道码/推广链接号',
  channel_no  VARCHAR(32) NOT NULL,
  sku_id      INT UNSIGNED DEFAULT NULL COMMENT 'NULL=全店推广；有值=只推这个 SKU',
  title       VARCHAR(64) DEFAULT NULL,
  clicks      INT UNSIGNED NOT NULL DEFAULT 0,
  created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_channel (channel_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='推广链接（渠道码）';

CREATE TABLE IF NOT EXISTS cps_order (
  id               INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  order_no         VARCHAR(32) NOT NULL COMMENT '一单只能归一个渠道 —— 这里是归因唯一性的落点',
  channel_no       VARCHAR(32) NOT NULL,
  link_no          VARCHAR(32) DEFAULT NULL,
  base_amount      DECIMAL(10,2) NOT NULL COMMENT '佣金基数 = 商品实付（不含运费）',
  rate             DECIMAL(6,4) NOT NULL,
  commission_amount DECIMAL(10,2) NOT NULL COMMENT '应付佣金快照（归因时算死，不随后重算）',
  reversed_amount  DECIMAL(10,2) NOT NULL DEFAULT 0.00 COMMENT '累计冲回（按退款比例）',
  settle_amount    DECIMAL(10,2) DEFAULT NULL COMMENT '结算时快照的净额，历史结算单只认这个数',
  status           ENUM('PENDING','SETTLED','REVERSED') NOT NULL DEFAULT 'PENDING',
  settle_no        VARCHAR(32) DEFAULT NULL,
  attributed_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uk_order (order_no),
  KEY idx_channel_status (channel_no, status),
  KEY idx_settle (settle_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='归因与佣金（一单一条）';

CREATE TABLE IF NOT EXISTS cps_settle (
  settle_no    VARCHAR(32) PRIMARY KEY,
  channel_no   VARCHAR(32) NOT NULL,
  period_start DATE NOT NULL,
  period_end   DATE NOT NULL,
  order_count  INT UNSIGNED NOT NULL DEFAULT 0,
  amount       DECIMAL(10,2) NOT NULL DEFAULT 0.00 COMMENT '= 明细 settle_amount 之和',
  status       ENUM('SETTLED','PAID') NOT NULL DEFAULT 'SETTLED',
  flow_biz_no  VARCHAR(32) DEFAULT NULL COMMENT '对应的 CPS_COMMISSION 流水号（同一 biz_no）',
  created_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_settle_no (settle_no),
  KEY idx_channel (channel_no, period_end)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='分销结算单（按期）';