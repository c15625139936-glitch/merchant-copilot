-- ============================================================
-- cloudmall-pm / sql/07-migrate-commission-rev.sql
-- 修 BUG-115：退款必须冲回已收佣金
--
-- 用法（在 ~/merchant-copilot 下）：
--   mysql -uroot cloudmall --force < cloudmall-pm/sql/07-migrate-commission-rev.sql
--
-- 两件事：
--   1. fund_flow 的 action 枚举加一个 COMMISSION_REV（反向流水）
--   2. 给「已经退过款、但佣金没冲回」的历史订单补一笔反向流水
-- ============================================================

-- ------------------------------------------------------------
-- 1. 加枚举
-- ------------------------------------------------------------
ALTER TABLE fund_flow
  MODIFY COLUMN action ENUM('FREEZE','UNFREEZE','COMMISSION','COMMISSION_REV','SUBSIDY','REFUND','BILL') NOT NULL
  COMMENT 'REV 结尾 = 反向流水';

-- ------------------------------------------------------------
-- 2. 历史补冲回
--    目标净佣金 = ROUND(全额佣金 × (1 − 累计退款/实付), 2)
--    应冲回     = 当前净佣金 − 目标净佣金
--    这笔钱是「平台该少收的」，所以在平台账上记 OUT。
-- ------------------------------------------------------------
INSERT INTO fund_flow (biz_no, order_id, merchant_id, action, wallet, direction, amount)
SELECT CONCAT('BF-', t.order_no, '-REV'), t.order_id, t.merchant_id,
       'COMMISSION_REV', 'PLATFORM', 'OUT', ROUND(t.`净佣金` - t.`目标净佣金`, 2)
FROM (
  SELECT o.id AS order_id, o.order_no, o.merchant_id,
         ROUND(COALESCE((SELECT SUM(f.amount) FROM fund_flow f
                         WHERE f.order_id = o.id AND f.action='COMMISSION'), 0)
             - COALESCE((SELECT SUM(f.amount) FROM fund_flow f
                         WHERE f.order_id = o.id AND f.action='COMMISSION_REV'), 0), 2) AS `净佣金`,
         ROUND(ROUND((o.pay_amount + o.platform_discount) * m.commission_rate, 2)
               * (1 - LEAST(COALESCE((SELECT SUM(a.amount) FROM after_sale a
                                      WHERE a.order_id = o.id AND a.status <> 'REJECTED'), 0)
                            / NULLIF(o.pay_amount, 0), 1)), 2) AS `目标净佣金`
  FROM `order` o JOIN merchant m ON m.id = o.merchant_id
  WHERE o.status IN ('COMPLETED','REFUNDED','AFTER_SALE')
) t
WHERE t.`净佣金` - t.`目标净佣金` > 0.005
  AND NOT EXISTS (SELECT 1 FROM fund_flow f
                  WHERE f.biz_no = CONCAT('BF-', t.order_no, '-REV') AND f.action='COMMISSION_REV');

-- ------------------------------------------------------------
-- 3. 验证：R6b 应该空了
-- ------------------------------------------------------------
SELECT o.order_no, o.pay_amount, o.platform_discount,
       COALESCE((SELECT SUM(a.amount) FROM after_sale a WHERE a.order_id=o.id AND a.status<>'REJECTED'),0) AS `已退`,
       ROUND(ROUND((o.pay_amount+o.platform_discount)*m.commission_rate,2)
             * (1 - LEAST(COALESCE((SELECT SUM(a.amount) FROM after_sale a WHERE a.order_id=o.id AND a.status<>'REJECTED'),0)
                          / NULLIF(o.pay_amount,0), 1)), 2) AS `应收佣金`,
       COALESCE((SELECT SUM(f.amount) FROM fund_flow f WHERE f.order_id=o.id AND f.action='COMMISSION'),0)
       - COALESCE((SELECT SUM(f.amount) FROM fund_flow f WHERE f.order_id=o.id AND f.action='COMMISSION_REV'),0) AS `实际净佣金`
FROM `order` o JOIN merchant m ON m.id=o.merchant_id
WHERE o.status IN ('COMPLETED','REFUNDED','AFTER_SALE')
ORDER BY o.id;