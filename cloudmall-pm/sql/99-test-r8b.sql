-- ============================================================
-- 断言的自我测试：证明 R8b 抓得住，且 R8 抓不住整单售后
-- 用法：mysql -uroot cloudmall < cloudmall-pm/sql/99-test-r8b.sql
--       或  python3 scripts/ci_assert.py --selftest
-- 全程在事务里（临时表不触发隐式提交），最后 ROLLBACK，数据库不会有任何改变。
-- 机器判定只看第 4 步的 SELFTEST=PASS。
-- ============================================================

SELECT '=== 第 1 步：造一条明显超额的「整单售后」（金额 = 订单实付 × 2）===' AS step;

START TRANSACTION;

INSERT INTO after_sale (after_sale_no, order_id, order_item_id, type, reason, amount, status)
SELECT 'T-R8B-0001', o.id, NULL, 'REFUND_ONLY', 'assert self-test', ROUND(o.pay_amount * 2, 2), 'DONE'
FROM `order` o
WHERE o.pay_amount > 0
ORDER BY o.id
LIMIT 1;

SELECT '=== 第 2 步：R8（行维度）应返回 0 行 —— 这就是它的盲区 ===' AS step;

CREATE TEMPORARY TABLE t_r8 AS
SELECT * FROM (
  SELECT i.id AS `订单行ID`, o.order_no AS `订单号`, i.sku_id AS `SKU`,
         i.pay_amount AS `该行实付`,
         COALESCE(SUM(CASE WHEN a.status = 'DONE' THEN a.amount END), 0) AS `已退成功`,
         COALESCE(SUM(CASE WHEN a.status IN ('APPLY','AUDITING','APPROVED','RETURNING','REFUNDING')
                           THEN a.amount END), 0) AS `处理中`,
         ROUND(COALESCE(SUM(a.amount), 0) - i.pay_amount, 2) AS `超额`
  FROM order_item i
  JOIN `order` o ON o.id = i.order_id
  LEFT JOIN after_sale a ON a.order_item_id = i.id AND a.status <> 'REJECTED'
  GROUP BY i.id, o.order_no, i.sku_id, i.pay_amount
) t
WHERE t.`已退成功` + t.`处理中` > t.`该行实付` + 0.005;

SELECT * FROM t_r8;

SELECT '=== 第 3 步：R8b（订单维度）应命中 1 行 —— 这才叫抓得住 ===' AS step;

CREATE TEMPORARY TABLE t_r8b AS
SELECT * FROM (
  SELECT o.order_no AS `订单号`, o.pay_amount AS `订单实付`,
         COALESCE(SUM(CASE WHEN a.status = 'DONE' THEN a.amount END), 0) AS `已退成功`,
         COALESCE(SUM(CASE WHEN a.status IN ('APPLY','AUDITING','APPROVED','RETURNING','REFUNDING')
                           THEN a.amount END), 0) AS `处理中`,
         COALESCE(SUM(CASE WHEN a.order_item_id IS NULL THEN 1 ELSE 0 END), 0) AS `整单售后单数`,
         ROUND(COALESCE(SUM(a.amount), 0) - o.pay_amount, 2) AS `超额`
  FROM `order` o
  LEFT JOIN after_sale a ON a.order_id = o.id AND a.status <> 'REJECTED'
  GROUP BY o.id, o.order_no, o.pay_amount
) t
WHERE t.`已退成功` + t.`处理中` > t.`订单实付` + 0.005;

SELECT * FROM t_r8b;

SELECT '=== 第 4 步：机器判定（R8 必须 0 行、R8b 必须至少 1 行）===' AS step;

SELECT CONCAT('SELFTEST=',
              IF((SELECT COUNT(*) FROM t_r8) = 0 AND (SELECT COUNT(*) FROM t_r8b) > 0,
                 'PASS', 'FAIL')) AS `自测结论`;

ROLLBACK;

SELECT '=== 第 5 步：已回滚，确认库里没有测试单（应为 0）===' AS step;
SELECT COUNT(*) AS `残留测试单数` FROM after_sale WHERE after_sale_no LIKE 'T-R8B-%';

SELECT '判定：第 2 步 0 行 + 第 3 步至少 1 行 = R8 有盲区、R8b 补上了；第 5 步 0 = 环境干净。' AS `结论`;