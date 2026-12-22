-- ============================================================
-- M16 上半场 · 商户进件（收款开通）状态机
--
-- 这一半"不能真做"（要营业执照原件、法人身份证、结算账户、行业资质，都是真资质），
-- 但产品视角的 80% 都在这里：**状态机 + 材料清单 + 驳回原因**。
--
-- 一条铁律：进件不是"提交一次就完了"，是"每一步都有前置条件，且每个拒绝都能回到上一步"。
--   提交  要求：必需材料齐（营业执照/法人身份证正反/结算账户）
--   审核  要求：状态是 SUBMITTED（不能在 DRAFT 上审）
--   签约  要求：审核通过（REVIEWING → SIGNED）
--   开通  要求：已签约 + 渠道回商户号（SIGNED → OPENED）
--   冻结  要求：已开通（OPENED → FROZEN），解冻走 FROZEN → OPENED
-- ============================================================

CREATE TABLE IF NOT EXISTS mch_apply (
  id            INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  apply_no      VARCHAR(32) NOT NULL,
  merchant_id   INT UNSIGNED NOT NULL,
  subject_type  ENUM('ENTERPRISE','INDIVIDUAL','MICRO') NOT NULL DEFAULT 'ENTERPRISE'
                COMMENT '企业/个体户/小微：主体类型决定要哪些材料',
  status        ENUM('DRAFT','SUBMITTED','REVIEWING','REJECTED','SIGNED','OPENED','FROZEN')
                NOT NULL DEFAULT 'DRAFT',
  reject_code   VARCHAR(16) DEFAULT NULL COMMENT '驳回码：MATERIAL/INFO/CATEGORY/RISK',
  reject_reason VARCHAR(128) DEFAULT NULL,
  submitted_at  DATETIME DEFAULT NULL,
  opened_at     DATETIME DEFAULT NULL,
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uk_apply_no (apply_no),
  KEY idx_merchant (merchant_id),
  KEY idx_status (status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='进件申请';

CREATE TABLE IF NOT EXISTS mch_material (
  id         INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  apply_no   VARCHAR(32) NOT NULL,
  doc_type   ENUM('BUSINESS_LICENSE','LEGAL_ID_FRONT','LEGAL_ID_BACK','SETTLE_ACCOUNT',
                  'CATEGORY_QUAL','BRAND_AUTH','STORE_PHOTO') NOT NULL,
  required   TINYINT(1) NOT NULL DEFAULT 1,
  status     ENUM('MISSING','UPLOADED','PASS','REJECT') NOT NULL DEFAULT 'MISSING',
  expire_at  DATE DEFAULT NULL COMMENT '资质有效期：过期 = 等于没有',
  remark     VARCHAR(128) DEFAULT NULL,
  updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  UNIQUE KEY uk_apply_doc (apply_no, doc_type)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='进件材料清单（缺什么、过期没、过没过）';

CREATE TABLE IF NOT EXISTS mch_apply_log (
  id          BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  apply_no    VARCHAR(32) NOT NULL,
  from_status VARCHAR(16) NOT NULL,
  to_status   VARCHAR(16) NOT NULL,
  operator    VARCHAR(32) NOT NULL DEFAULT 'system',
  reason      VARCHAR(128) DEFAULT NULL,
  created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_apply (apply_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='进件状态流转日志（谁、从哪到哪、为什么）';

CREATE TABLE IF NOT EXISTS channel_mch (
  id             INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  merchant_id    INT UNSIGNED NOT NULL,
  channel_no     VARCHAR(32) NOT NULL DEFAULT 'WXPAY',
  channel_mch_id VARCHAR(32) NOT NULL COMMENT '渠道二级商户号：开通后才有，是"能收款"的唯一凭据',
  sign_status    ENUM('UNSIGNED','SIGNED') NOT NULL DEFAULT 'UNSIGNED',
  status         ENUM('ENABLE','DISABLE') NOT NULL DEFAULT 'ENABLE',
  opened_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_mch_channel (merchant_id, channel_no),
  UNIQUE KEY uk_channel_mch (channel_no, channel_mch_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='渠道商户号（进件的最终落点）';