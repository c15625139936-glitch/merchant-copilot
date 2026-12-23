-- ============================================================
-- 16-after-sale.sql  M19：售后状态机 + 迁移日志
-- ------------------------------------------------------------
-- 为什么现在才补：M18 之前退款是"一步到位"（INSERT 时直接 status='DONE'），
-- 因为那时候只关心"钱退了没有"。一旦要回答"退了几天"，就必须有过程。
--
-- after_sale.status 的枚举在 01-schema 里早就留好了八态，缺的只是
-- ① 一条可追溯的迁移日志 ② 一个只允许走白名单的执行器（在 mall.py 里）。
--
-- 迁移白名单（R35 会扫日志，代码和断言两处一致）：
--   APPLY     → AUDITING    商家/平台受理
--   APPLY     → CLOSED      用户撤销（还没人处理）
--   AUDITING  → APPROVED    同意退款
--   AUDITING  → REJECTED    驳回（材料不符/超时/已使用）
--   APPROVED  → RETURNING   仅退货退款：等买家把货寄回
--   RETURNING → REFUNDING   仓库签收，发起退款
--   APPROVED  → REFUNDING   仅退款：审核通过直接发起
--   REFUNDING → DONE        渠道退款到账（唯一会写 done_at 的一步）
--   REFUNDING → CLOSED      渠道失败/人工终止
-- ============================================================

CREATE TABLE IF NOT EXISTS after_sale_log (
  id          INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  after_sale_id INT UNSIGNED NOT NULL,
  from_status ENUM('NONE','APPLY','AUDITING','APPROVED','REJECTED','RETURNING','REFUNDING','DONE','CLOSED') NOT NULL,
  to_status   ENUM('NONE','APPLY','AUDITING','APPROVED','REJECTED','RETURNING','REFUNDING','DONE','CLOSED') NOT NULL,
  operator    VARCHAR(32) NOT NULL COMMENT 'member/merchant/platform/system',
  reason      VARCHAR(255) DEFAULT NULL,
  ts          DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_as_log (after_sale_id, ts),
  CONSTRAINT fk_as_log FOREIGN KEY (after_sale_id) REFERENCES after_sale(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='售后状态迁移日志：每一次状态变化一条';