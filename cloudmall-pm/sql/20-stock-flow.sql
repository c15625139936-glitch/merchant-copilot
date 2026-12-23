-- 20-stock-flow.sql  M26
-- 到 M25 为止，库里的库存只有一个数：sku.stock（当前值）。
-- 于是"期初 − 已售 + 回补 = 当前"这条最朴素的守恒**根本写不出来**——
-- 因为"期初"没有来源，你只能写成 当前 + 已售 − 回补，等于拿同一批数据自己减自己，
-- 变成一条永远成立的同义反复（这和 M11 的 B14 是同一个病）。
--
-- 所以先建流水，再谈守恒。四个 biz_type，一个原则：**每一次库存变动都必须有一行**。
--   IN     入库（含"上线那一刻的快照"，ref_no='SEED'）
--   SOLD   下单占用（stock 减少、locked_stock 增加）
--   BACK   售后退货回补
--   CANCEL 未支付取消释放
-- delta 直接存带符号的数，守恒式就是 SUM(delta) = sku.stock，不需要 CASE。

CREATE TABLE IF NOT EXISTS stock_flow (
  id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  sku_id      INT      NOT NULL,
  biz_type    ENUM('IN','SOLD','BACK','CANCEL') NOT NULL,
  qty         INT      NOT NULL COMMENT '本次变动件数（永远为正）',
  delta       INT      NOT NULL COMMENT '带符号：入库/回补为正，售出为负',
  ref_no      VARCHAR(48) DEFAULT NULL COMMENT '支付单号 / 售后单号 / SEED',
  note        VARCHAR(120) DEFAULT NULL,
  created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  KEY idx_sku (sku_id, created_at),
  KEY idx_ref (ref_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='库存流水：每一次变动都必须有一行，否则守恒式没有独立来源';

-- 期初快照：把 seed 那一刻的 sku.stock 记为一条 IN。
-- 幂等：每个 SKU 只写一次（ref_no='SEED'），重复执行不会把库存算两遍。
-- 这也是"上线迁移"的正确姿势：老库升级时，当前值自动成为期初，历史不需要回溯。
INSERT INTO stock_flow (sku_id, biz_type, qty, delta, ref_no, note)
SELECT s.id, 'IN', s.stock, s.stock, 'SEED', '期初快照（seed 那一刻的 sku.stock）'
FROM sku s
WHERE NOT EXISTS (SELECT 1 FROM stock_flow f WHERE f.sku_id = s.id AND f.ref_no = 'SEED');
