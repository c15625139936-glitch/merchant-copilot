-- ============================================================
-- cloudmall-pm / sql/06-migrate-backfill-subsidy.sql
-- 修 BUG-113：历史合单那笔的「平台承担额」回填了，但没补对应的补差流水，
--            导致 R6b / R6c 报警（这是新红线第一次真实抓人，抓得对）。
--
-- 用法（在 ~/merchant-copilot 下）：
--   mysql -uroot cloudmall --force < cloudmall-pm/sql/06-migrate-backfill-subsidy.sql
--
-- 业务含义：这是一张「补差调整单」。
--   当时（旧代码）把积分抵扣的 5.00 元从商家应收里扣了，且没补给商家、也没进抽佣基数。
--   现在按新口径一次性补：补差 5.00（= 2.30 + 2.32 + 0.38），
--   同时补对应的佣金差额 0.23（= 0.12 + 0.11，自营商家的抽佣率是 0 所以没有）。
--   真实系统里这就是月结时的一张调整单，不是 UPDATE 旧流水。
-- ============================================================

-- ------------------------------------------------------------
-- 1. 补差：三个子订单，各自的平台承担额（积分抵扣分摊）
--    biz_no 用 BF- 前缀，和真实支付单号区分开，一眼能看出是事后补的
-- ------------------------------------------------------------
INSERT INTO fund_flow (biz_no, order_id, payment_order_id, merchant_id, action, wallet, direction, amount)
SELECT CONCAT('BF-', o.order_no, '-SUB'), o.id, o.payment_order_id, o.merchant_id,
       'SUBSIDY', 'PLATFORM', 'OUT', o.platform_discount
FROM `order` o
WHERE o.order_no IN ('O261221165417260','O261221165417617','O261221165417695')
  AND o.platform_discount > 0
  AND NOT EXISTS (SELECT 1 FROM fund_flow f WHERE f.biz_no = CONCAT('BF-', o.order_no, '-SUB') AND f.action='SUBSIDY');

-- ------------------------------------------------------------
-- 2. 佣金差额：应收佣金 = (实付 + 平台承担) × 比例，旧流水只按实付算
--    差额 = ROUND((pay + platform_discount) × rate, 2) - 已记佣金
-- ------------------------------------------------------------
INSERT INTO fund_flow (biz_no, order_id, payment_order_id, merchant_id, action, wallet, direction, amount)
SELECT CONCAT('BF-', o.order_no, '-COM'), o.id, o.payment_order_id, o.merchant_id,
       'COMMISSION', 'PLATFORM', 'OUT',
       ROUND((o.pay_amount + o.platform_discount) * m.commission_rate, 2)
         - COALESCE((SELECT SUM(amount) FROM fund_flow f WHERE f.order_id = o.id AND f.action='COMMISSION'), 0)
FROM `order` o JOIN merchant m ON m.id = o.merchant_id
WHERE o.order_no IN ('O261221165417260','O261221165417617','O261221165417695')
  AND ROUND((o.pay_amount + o.platform_discount) * m.commission_rate, 2)
      - COALESCE((SELECT SUM(amount) FROM fund_flow f WHERE f.order_id = o.id AND f.action='COMMISSION'), 0) > 0
  AND NOT EXISTS (SELECT 1 FROM fund_flow f WHERE f.biz_no = CONCAT('BF-', o.order_no, '-COM') AND f.action='COMMISSION');

-- ------------------------------------------------------------
-- 3. 验证：R6b / R6c 应该都空了
-- ------------------------------------------------------------
SELECT o.order_no, o.pay_amount, o.platform_discount,
       ROUND(o.pay_amount + o.platform_discount, 2) AS `应收`,
       ROUND((o.pay_amount + o.platform_discount) * m.commission_rate, 2) AS `应收佣金`,
       COALESCE((SELECT SUM(amount) FROM fund_flow f WHERE f.order_id=o.id AND f.action='COMMISSION'),0) AS `佣金流水合计`,
       COALESCE((SELECT SUM(amount) FROM fund_flow f WHERE f.order_id=o.id AND f.action='SUBSIDY'),0) AS `补差流水合计`
FROM `order` o JOIN merchant m ON m.id=o.merchant_id
WHERE o.status IN ('COMPLETED','REFUNDED')
ORDER BY o.id;