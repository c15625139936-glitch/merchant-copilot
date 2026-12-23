-- ============================================================
-- 17-after-sale-branches.sql  M20：三类售后做全
-- ------------------------------------------------------------
-- M19 的诚实缺口里有两条是模型缺陷，不是没时间写：
--   ① EXCHANGE（换货）没有去向字段，和退款单在数据上分不开；
--   ② 白名单只看状态不看业务类型，于是"换货单也能走到 REFUNDING"——
--      那是允许了错的行为，R35 还判不出来。
--
-- 这一轮补的就是这两条。注意两个 DDL 的幂等性完全不同：
--   CREATE TABLE IF NOT EXISTS  → 随便重跑
--   ADD COLUMN                  → 不幂等（MySQL 8 没有 IF NOT EXISTS），
--                                 所以换货去向没有做成 after_sale 的新列，
--                                 而是开了一张一对一的小表（能用 IF NOT EXISTS）；
--   ALTER ... MODIFY COLUMN     → 幂等（结果相同就是幂等，不是"有没有执行过"）
-- ============================================================

-- 换货去向：一条售后单最多一条换货记录（UNIQUE KEY 保证）
-- 为什么单独开表而不是给 after_sale 加列：
--   ① ADD COLUMN 不幂等，init/ensure 重复跑会炸；
--   ② 换货才有的字段塞进售后主表，会让 90% 的行永远是 NULL——
--      表宽不是问题，问题是"读表的人不知道哪几个字段只对某一种类型有效"。
CREATE TABLE IF NOT EXISTS after_sale_exchange (
  id            INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  after_sale_id INT UNSIGNED NOT NULL,
  old_sku_id    INT UNSIGNED NOT NULL COMMENT '退回来的那件',
  new_sku_id    INT UNSIGNED NOT NULL COMMENT '换出去的那件',
  new_order_no  VARCHAR(32) DEFAULT NULL COMMENT '换货生成的新订单号（可选）',
  express_no    VARCHAR(64) DEFAULT NULL COMMENT '买家寄回的物流单号',
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_as (after_sale_id),
  KEY idx_new_sku (new_sku_id),
  CONSTRAINT fk_as_exchange FOREIGN KEY (after_sale_id) REFERENCES after_sale(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='换货去向：一条售后单一条';

-- order.status 补 PARTIAL_REFUND。
-- 以前部分退款也把整单置 REFUNDED，导致"退 30 块的单"和"全退的单"在订单表里一模一样，
-- 同单再退款会被"状态不允许售后"挡住——不是设计，是字段不够用。
-- 用 MODIFY 而不是 ADD：ENUM 的新值追加在末尾，已有行的值索引不变，重跑也安全。
ALTER TABLE `order` MODIFY COLUMN status
  ENUM('PENDING_PAY','PAID','SHIPPED','COMPLETED','CANCELLED','AFTER_SALE','REFUNDED','PARTIAL_REFUND')
  NOT NULL DEFAULT 'PENDING_PAY';