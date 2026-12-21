-- ============================================================
-- cloudmall-pm / sql/05-migrate-discount-split.sql
-- 修 BUG-112：优惠必须按「谁承担」记账（订单表加两列 + 回填 + 修正一单脏流水）
--
-- 用法（在 ~/merchant-copilot 下）：
--   mysql -uroot cloudmall --force < cloudmall-pm/sql/05-migrate-discount-split.sql
-- 报 ERROR 1060 (Duplicate column name) 说明已经加过，忽略。
-- ============================================================

-- ------------------------------------------------------------
-- 1. 给订单加「承担方」两列
--    真实电商订单表一定有这么两个字段，因为它们回答的是财务问题：
--      merchant_discount = 商家自己出血（单品优惠 + 店铺级优惠）
--      platform_discount = 平台出血（平台级满减 + 平台券 + 积分抵扣）
-- ------------------------------------------------------------
ALTER TABLE `order`
  ADD COLUMN merchant_discount DECIMAL(10,2) NOT NULL DEFAULT 0
    COMMENT '商家承担优惠（单品+店铺级），从商家应收里扣' AFTER promo_amount,
  ADD COLUMN platform_discount DECIMAL(10,2) NOT NULL DEFAULT 0
    COMMENT '平台承担优惠（平台级满减+平台券+积分），由 SUBSIDY 补给商家' AFTER merchant_discount;

-- ------------------------------------------------------------
-- 2. 回填历史单
--    历史单在录的时候没有区分承担方，当时的真实行为是「所有优惠都从商家应收里扣」
--    （这就是 BUG-110 的原始缺陷）。所以回填口径是：
--      商家承担 = 当时的全部优惠，平台承担 = 只有可确证的积分抵扣
--    这不是"假装当时是对的"，而是"如实记录当时是怎么错的"。
-- ------------------------------------------------------------
UPDATE `order`
SET merchant_discount = promo_amount,
    platform_discount = points_amount
WHERE merchant_discount = 0 AND platform_discount = 0;

-- ------------------------------------------------------------
-- 3. 修正 BUG-112 造出的脏流水（只针对这一单，我一笔一笔写死）
--    订单 O261221182831950：商品 564.00，店铺 9 折 -56.40，平台满 500 减 80
--      正确：商家承担 56.40 / 平台承担 80.00
--      当时错记：补差流水 136.40（把商家自己打的 9 折也当成平台补贴补给了商家）
--                  佣金 28.50（按 433.60+136.40 算）
--      正确值：补差 80.00、应收 433.60+80.00=513.60、佣金 513.60×5%=25.68
-- ------------------------------------------------------------
UPDATE `order`
SET merchant_discount = 56.40,
    platform_discount = 80.00
WHERE order_no = 'O261221182831950';

UPDATE fund_flow
SET amount = 80.00
WHERE action = 'SUBSIDY' AND biz_no = 'P261221182831211-SUB-2';

UPDATE fund_flow
SET amount = 25.68
WHERE action = 'COMMISSION' AND biz_no = 'O261221182831950';

-- ------------------------------------------------------------
-- 4. 验证
-- ------------------------------------------------------------
SHOW COLUMNS FROM `order` LIKE '%discount';

SELECT order_no, goods_amount, promo_amount, merchant_discount, platform_discount, points_amount, pay_amount,
       ROUND(goods_amount + freight_amount - pay_amount - merchant_discount - platform_discount, 2) AS `不守恒差额`
FROM `order` ORDER BY id;

SELECT action, biz_no, amount FROM fund_flow
WHERE biz_no LIKE '%182831%' AND action IN ('SUBSIDY','COMMISSION');