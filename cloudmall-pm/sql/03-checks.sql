-- ============================================================
-- cloudmall-pm / sql/03-checks.sql
-- 两部分：
--   A. 七条「质量红线」校验 —— 每条都应该是 0 行 / 通过
--   B. 七张看板的指标口径 —— 每个指标写清分子分母，口径不同结果不同
-- 用法：mysql ... < 03-checks.sql   或  脚本 mall.py check / dash
-- ============================================================
USE cloudmall;

-- ============================================================
-- A. 质量红线（对应课件第 4 章「质量红线 → 达成标准 → 检查点 → 目标值 100%」）
-- ============================================================

SELECT '=== R1 库存红线：不得为负、不得超卖 ===' AS red_line;
SELECT id AS `sku_id`, sku_code, stock, locked_stock
FROM sku WHERE stock < 0 OR locked_stock < 0 OR locked_stock > stock;

SELECT '=== R2 金额守恒：商品 + 运费 - 优惠 - 积分 = 实付 ===' AS red_line;
SELECT order_no, goods_amount, freight_amount, promo_amount, points_amount, pay_amount,
       ROUND(goods_amount + freight_amount - promo_amount - points_amount, 2) AS `应为实付`
FROM `order`
WHERE ABS((goods_amount + freight_amount - promo_amount - points_amount) - pay_amount) > 0.005;

SELECT '=== R3 拆单守恒：同一支付单下各子订单实付之和 = 支付单总额 ===' AS red_line;
SELECT p.pay_no, p.total_amount AS `支付单金额`,
       SUM(o.pay_amount) AS `子订单合计`,
       ROUND(SUM(o.pay_amount) - p.total_amount, 2) AS `差额`
FROM payment_order p JOIN `order` o ON o.payment_order_id = p.id
WHERE p.status IN ('PAID','PARTIAL_REFUND','REFUNDED')
GROUP BY p.id, p.pay_no, p.total_amount
HAVING ABS(SUM(o.pay_amount) - p.total_amount) > 0.005;

SELECT '=== R4 分摊守恒：订单行优惠分摊之和 = 订单优惠总额 ===' AS red_line;
SELECT o.order_no, o.promo_amount, ROUND(SUM(i.discount_alloc), 2) AS `分摊合计`,
       ROUND(SUM(i.discount_alloc) - o.promo_amount, 2) AS `差额`
FROM `order` o JOIN order_item i ON i.order_id = o.id
GROUP BY o.id, o.order_no, o.promo_amount
HAVING ABS(SUM(i.discount_alloc) - o.promo_amount) > 0.005;

SELECT '=== R5 状态留痕：每个订单的当前状态必须有流转日志，且日志链首尾能对上 ===' AS red_line;
SELECT o.order_no, o.status AS `当前状态`,
       (SELECT from_status FROM order_status_log l WHERE l.order_id = o.id ORDER BY l.id LIMIT 1) AS `首条from`,
       (SELECT to_status   FROM order_status_log l WHERE l.order_id = o.id ORDER BY l.id DESC LIMIT 1) AS `末条to`,
       (SELECT COUNT(*)    FROM order_status_log l WHERE l.order_id = o.id) AS `日志条数`
FROM `order` o
WHERE o.status <> 'PENDING_PAY'
  AND (SELECT to_status FROM order_status_log l WHERE l.order_id = o.id ORDER BY l.id DESC LIMIT 1) <> o.status;

SELECT '=== R6a 资金对账：逐订单「冻结 = 解冻 + 已退 + 仍在冻结余额」 ===' AS red_line;
-- 余额 > 0 的订单，状态只允许是 PAID / SHIPPED（钱还在商家二级商户号里冻着）
SELECT * FROM (
  SELECT o.order_no, o.status,
         COALESCE(f.frozen,0)   AS `冻结`,
         COALESCE(f.unfrozen,0) AS `已解冻`,
         COALESCE(f.refunded,0) AS `已退`,
         ROUND(COALESCE(f.frozen,0) - COALESCE(f.unfrozen,0) - COALESCE(f.refunded,0), 2) AS `仍冻结余额`
  FROM `order` o
  LEFT JOIN (
    SELECT order_id,
           SUM(CASE WHEN action='FREEZE'   AND direction='IN'  THEN amount END) AS frozen,
           SUM(CASE WHEN action='UNFREEZE' AND direction='IN'  THEN amount END) AS unfrozen,
           SUM(CASE WHEN action='REFUND'   AND direction='OUT' THEN amount END) AS refunded
    FROM fund_flow GROUP BY order_id
  ) f ON f.order_id = o.id
  WHERE o.status IN ('PAID','SHIPPED','COMPLETED','REFUNDED','AFTER_SALE','PARTIAL_REFUND')
) t
WHERE t.`仍冻结余额` > 0.005 AND t.status NOT IN ('PAID','SHIPPED');

SELECT '=== R6b 佣金对账：佣金应 = 应收 × 抽佣比例 ×（1 − 退款率），双向守 ===' AS red_line;
-- 两个方向都要守：
--   ① 少收：佣金按 pay_amount 算（漏了平台补贴）→ 实际 < 应收
--   ② 多收：退款了但没冲回佣金 → 实际 > 应收
-- 「实际」= COMMISSION − COMMISSION_REV（反向流水只挂新账，不改旧流水）
-- M20 提醒：新增 PARTIAL_REFUND 状态后，下面的 WHERE 必须同步带上它——
-- 否则「部分退款」的单会从佣金对账里整批消失，而那正是最容易算错佣金的一类。
SELECT * FROM (
  SELECT o.order_no, o.pay_amount, o.platform_discount AS `平台承担`,
         COALESCE((SELECT SUM(a.amount) FROM after_sale a
                   WHERE a.order_id = o.id AND a.status <> 'REJECTED'), 0) AS `已退`,
         m.commission_rate,
         ROUND(ROUND((o.pay_amount + o.platform_discount) * m.commission_rate, 2)
               * (1 - LEAST(COALESCE((SELECT SUM(a.amount) FROM after_sale a
                                      WHERE a.order_id = o.id AND a.status <> 'REJECTED'), 0)
                            / NULLIF(o.pay_amount, 0), 1)), 2) AS `应收佣金`,
         COALESCE((SELECT SUM(amount) FROM fund_flow f WHERE f.order_id = o.id AND f.action='COMMISSION'), 0)
         - COALESCE((SELECT SUM(amount) FROM fund_flow f WHERE f.order_id = o.id AND f.action='COMMISSION_REV'), 0) AS `实际净佣金`
  FROM `order` o JOIN merchant m ON m.id = o.merchant_id
  WHERE o.status IN ('COMPLETED','REFUNDED','AFTER_SALE','PARTIAL_REFUND')
) t
WHERE ABS(t.`实际净佣金` - t.`应收佣金`) > 0.005;

SELECT '=== R6c 承担方对账：订单上的平台承担额必须 = 实际落给商家的补差流水 ===' AS red_line;
SELECT o.order_no, o.platform_discount AS `订单平台承担`,
       COALESCE((SELECT SUM(amount) FROM fund_flow f WHERE f.order_id=o.id AND f.action='SUBSIDY'), 0) AS `补差流水`,
       ROUND(o.platform_discount - COALESCE((SELECT SUM(amount) FROM fund_flow f WHERE f.order_id=o.id AND f.action='SUBSIDY'), 0), 2) AS `差额`
FROM `order` o
WHERE o.platform_discount > 0
  AND ABS(o.platform_discount - COALESCE((SELECT SUM(amount) FROM fund_flow f WHERE f.order_id=o.id AND f.action='SUBSIDY'), 0)) > 0.005;

SELECT '=== R6d 承担方守恒：商家承担 + 平台承担 + 积分抵扣 = 优惠总额 + 积分抵扣 ===' AS red_line;
-- 换成人话：goods - pay + freight 必须正好等于「商家承担 + 平台承担」，一分不差
SELECT order_no, goods_amount, freight_amount, pay_amount,
       merchant_discount, platform_discount,
       ROUND(goods_amount + freight_amount - pay_amount
             - merchant_discount - platform_discount, 2) AS `不守恒差额`
FROM `order`
WHERE ABS(goods_amount + freight_amount - pay_amount
          - merchant_discount - platform_discount) > 0.005;

SELECT '=== R7 售后红线：单笔退款金额不得超过该行实付 ===' AS red_line;
SELECT a.after_sale_no, a.amount AS `申请退款`, i.pay_amount AS `该行实付`,
       ROUND(a.amount - i.pay_amount, 2) AS `超额`
FROM after_sale a JOIN order_item i ON i.id = a.order_item_id
WHERE a.amount > i.pay_amount + 0.005;

SELECT '=== R8 累计退款红线：同一订单行的「已退 + 处理中」不得超过该行实付 ===' AS red_line;
-- R7 只防单笔超退，防不住「拆成三笔各退 40，实付只有 100」这种蚂蚁搬家。
-- 判定把处理中的单一起算进去：等它退成功了就已经晚了。
-- 注：整单售后（order_item_id IS NULL）不在本条范围，由下面的 R8b 按订单维度守。
SELECT * FROM (
  SELECT i.id AS `订单行ID`, o.order_no AS `订单号`, i.sku_id AS `SKU`,
         i.pay_amount AS `该行实付`,
         COALESCE(SUM(CASE WHEN a.status='DONE' THEN a.amount END), 0) AS `已退成功`,
         COALESCE(SUM(CASE WHEN a.status IN ('APPLY','AUDITING','APPROVED','RETURNING','REFUNDING')
                           THEN a.amount END), 0) AS `处理中`,
         ROUND(COALESCE(SUM(a.amount), 0) - i.pay_amount, 2) AS `超额`
  FROM order_item i
  JOIN `order` o ON o.id = i.order_id
  LEFT JOIN after_sale a ON a.order_item_id = i.id AND a.status <> 'REJECTED'
  GROUP BY i.id, o.order_no, i.sku_id, i.pay_amount
) t
WHERE t.`已退成功` + t.`处理中` > t.`该行实付` + 0.005;

SELECT '=== R8b 整单售后红线：订单维度「已退 + 处理中」不得超过该订单实付 ===' AS red_line;
-- R8 只管到"行"，整单售后（order_item_id IS NULL）在行维度上是隐形的：
--   一条 order_item_id=NULL、amount=整单实付的售后，R8 的 LEFT JOIN 根本挂不上任何行 → R8 永远空。
-- 这条把同一订单下的「行售后 + 整单售后」合并到订单维度再判一次，
-- 顺带守住"既整单退、又按行退同一批货"这种重复退款。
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

SELECT '=== R9 埋点勾稽：每条事件带的业务单号必须真实存在（防错报/伪造）===' AS red_line;
-- 埋点最常见的两种脏：① 前端把订单号写错 ② 测试环境事件混进生产
-- 判据不是"事件数对不对"，而是"事件指向的单据存不存在"，这条永远可判。
-- biz_no 语义不同：order_submit → order.order_no；pay_success → payment_order.pay_no；
-- refund_apply → after_sale.after_sale_no（M18 起退款也埋点，所以这里必须认识它，
-- 否则退款的埋点一上线就会被这条判成"指向不存在的单据"）。
-- 支付单只判 paid_at 不为空：部分退款后 status 会变成 PARTIAL_REFUND，但那仍然是真支付。
SELECT e.id AS `事件ID`, e.event_type AS `类型`, e.biz_no AS `业务单号`,
       CASE e.event_type
         WHEN 'pay_success' THEN (SELECT COUNT(*) FROM payment_order p
                                   WHERE p.pay_no = e.biz_no AND p.paid_at IS NOT NULL)
         WHEN 'refund_apply' THEN (SELECT COUNT(*) FROM after_sale a
                                    WHERE a.after_sale_no = e.biz_no)
         ELSE (SELECT COUNT(*) FROM `order` o WHERE o.order_no = e.biz_no)
       END AS `单据命中数`
FROM event_log e
WHERE e.event_type IN ('order_submit', 'pay_success', 'refund_apply')
  AND e.biz_no IS NOT NULL
  AND (CASE e.event_type
         WHEN 'pay_success' THEN (SELECT COUNT(*) FROM payment_order p
                                   WHERE p.pay_no = e.biz_no AND p.paid_at IS NOT NULL)
         WHEN 'refund_apply' THEN (SELECT COUNT(*) FROM after_sale a
                                    WHERE a.after_sale_no = e.biz_no)
         ELSE (SELECT COUNT(*) FROM `order` o WHERE o.order_no = e.biz_no)
       END) = 0;

SELECT '=== R10 埋点漏斗完整：有支付事件的会话，必须先有下单事件 ===' AS red_line;
-- 这条抓"埋点漏报"，不是抓业务错误：
-- 支付发生了却没有 order_submit，说明那段代码没埋点，漏斗会凭空少一截。
SELECT e.session_id AS `会话`, e.ts AS `支付时间`,
       (SELECT COUNT(*) FROM event_log x
         WHERE x.session_id = e.session_id AND x.event_type = 'order_submit') AS `该会话下单事件数`
FROM event_log e
WHERE e.event_type = 'pay_success'
  AND NOT EXISTS (SELECT 1 FROM event_log x
                  WHERE x.session_id = e.session_id AND x.event_type = 'order_submit');

-- ============================================================
-- B. 七张看板（口径写死在这里，避免「同一个词两套算法」）
-- ============================================================

SELECT '=== B1 经营看板：GMV 三个口径的差别 ===' AS dashboard;
SELECT
  -- 口径① 下单金额：所有成功提交的订单（排除已取消），含未支付；用 goods_amount(原价)，
  -- 不能用 pay_amount——否则口径①和②永远相等，这张看板就白做了
  (SELECT COALESCE(SUM(goods_amount),0) FROM `order` WHERE status <> 'CANCELLED')    AS `下单金额`,
  -- 口径② 成交额：已支付（含后续退款），按下单时间归因
  (SELECT COALESCE(SUM(pay_amount),0) FROM `order` WHERE paid_at IS NOT NULL)          AS `成交额`,
  -- 口径③ 实收：成交额 - 已退款成功金额
  (SELECT COALESCE(SUM(pay_amount),0) FROM `order` WHERE paid_at IS NOT NULL)
  - (SELECT COALESCE(SUM(amount),0) FROM after_sale WHERE status='DONE')               AS `实收`,
  (SELECT COUNT(*) FROM `order` WHERE status <> 'CANCELLED')                           AS `订单数`,
  -- 注意：这一列数的是「子订单」，不是「支付单」。合单 1 张支付单会出 3 行，别和 B2 的支付单数混看。
  (SELECT COUNT(*) FROM `order` WHERE paid_at IS NOT NULL)                              AS `已支付子订单数`;

SELECT '=== B2 交易看板：支付成功率（分母是「发起支付」，不是「下单」）===' AS dashboard;
SELECT COUNT(*) AS `支付单总数`,
       SUM(status IN ('PAID','PARTIAL_REFUND','REFUNDED')) AS `支付成功数`,
       ROUND(100 * SUM(status IN ('PAID','PARTIAL_REFUND','REFUNDED')) / NULLIF(COUNT(*),0), 2) AS `支付成功率百分比`
FROM payment_order;

SELECT '=== B3 交易看板：客单价（分母是「去重支付买家数」）===' AS dashboard;
SELECT ROUND(COALESCE(SUM(pay_amount),0),2) AS `成交额`,
       COUNT(DISTINCT member_id) AS `支付买家数`,
       ROUND(SUM(pay_amount) / NULLIF(COUNT(DISTINCT member_id),0), 2) AS `客单价`
FROM `order` WHERE paid_at IS NOT NULL;

SELECT '=== B4 商品看板：动销率 = 有销量 SKU / 在售 SKU ===' AS dashboard;
SELECT (SELECT COUNT(*) FROM product WHERE status='ON_SALE') AS `在售商品`,
       (SELECT COUNT(DISTINCT i.sku_id) FROM order_item i JOIN `order` o ON o.id=i.order_id WHERE o.paid_at IS NOT NULL) AS `有销量SKU`,
       (SELECT COUNT(*) FROM sku s JOIN product p ON p.id=s.product_id WHERE p.status='ON_SALE') AS `在售SKU`,
       ROUND(100 * (SELECT COUNT(DISTINCT i.sku_id) FROM order_item i JOIN `order` o ON o.id=i.order_id WHERE o.paid_at IS NOT NULL)
             / NULLIF((SELECT COUNT(*) FROM sku s JOIN product p ON p.id=s.product_id WHERE p.status='ON_SALE'),0), 2) AS `动销率百分比`;

SELECT '=== B5 售后看板：退款率（按支付时间归因，不是退款时间）===' AS dashboard;
SELECT ROUND(COALESCE(SUM(a.amount),0),2) AS `退款金额`,
       (SELECT ROUND(COALESCE(SUM(pay_amount),0),2) FROM `order` WHERE paid_at IS NOT NULL) AS `成交额`,
       ROUND(100 * COALESCE(SUM(a.amount),0)
             / NULLIF((SELECT SUM(pay_amount) FROM `order` WHERE paid_at IS NOT NULL),0), 2) AS `退款率百分比`,
       COUNT(*) AS `售后单数`
FROM after_sale a WHERE a.status='DONE';

SELECT '=== B6 履约看板：支付到发货的小时数 P50 / P90（不是平均值）===' AS dashboard;
WITH t AS (
  SELECT TIMESTAMPDIFF(MINUTE, paid_at, shipped_at)/60 AS hrs,
         ROW_NUMBER() OVER (ORDER BY TIMESTAMPDIFF(MINUTE, paid_at, shipped_at)) AS rn,
         COUNT(*) OVER () AS n
  FROM `order` WHERE paid_at IS NOT NULL AND shipped_at IS NOT NULL
)
SELECT ROUND(AVG(hrs),2) AS `平均小时`,
       ROUND(MAX(CASE WHEN rn = CEIL(n*0.50) THEN hrs END),2) AS P50,
       ROUND(MAX(CASE WHEN rn = CEIL(n*0.90) THEN hrs END),2) AS P90,
       MAX(n) AS `样本数`
FROM t;

SELECT '=== B7 营销看板：促销命中分布（按层归因；金额列含叠加，勿跨层相加）===' AS dashboard;
SELECT `促销层级`, `促销`, COUNT(*) AS `命中订单行数`,
       ROUND(SUM(discount_alloc),2) AS `命中行整行优惠(含叠加)`
FROM (
  -- 单品级
  SELECT '单品级' AS `促销层级`,
         COALESCE(p.name, CONCAT('促销#', JSON_UNQUOTE(JSON_EXTRACT(i.promo_snapshot,'$.itemPromoId')))) AS `促销`,
         i.discount_alloc
  FROM order_item i
  JOIN `order` o ON o.id=i.order_id AND o.status <> 'CANCELLED'
  LEFT JOIN promotion p ON JSON_UNQUOTE(JSON_EXTRACT(i.promo_snapshot,'$.itemPromoId')) = CAST(p.id AS CHAR)
  WHERE JSON_TYPE(JSON_EXTRACT(i.promo_snapshot,'$.itemPromoId')) <> 'NULL'
  UNION ALL
  -- 店铺级订单促销
  SELECT '店铺级订单',
         COALESCE(p.name, CONCAT('促销#', JSON_UNQUOTE(JSON_EXTRACT(i.promo_snapshot,'$.shopPromoId')))),
         i.discount_alloc
  FROM order_item i
  JOIN `order` o ON o.id=i.order_id AND o.status <> 'CANCELLED'
  LEFT JOIN promotion p ON JSON_UNQUOTE(JSON_EXTRACT(i.promo_snapshot,'$.shopPromoId')) = CAST(p.id AS CHAR)
  WHERE JSON_TYPE(JSON_EXTRACT(i.promo_snapshot,'$.shopPromoId')) <> 'NULL'
  UNION ALL
  -- 平台级订单促销
  SELECT '平台级订单',
         COALESCE(p.name, CONCAT('促销#', JSON_UNQUOTE(JSON_EXTRACT(i.promo_snapshot,'$.platformPromoId')))),
         i.discount_alloc
  FROM order_item i
  JOIN `order` o ON o.id=i.order_id AND o.status <> 'CANCELLED'
  LEFT JOIN promotion p ON JSON_UNQUOTE(JSON_EXTRACT(i.promo_snapshot,'$.platformPromoId')) = CAST(p.id AS CHAR)
  WHERE JSON_TYPE(JSON_EXTRACT(i.promo_snapshot,'$.platformPromoId')) <> 'NULL'
  UNION ALL
  -- 三层都没命中
  SELECT '未命中任何促销', '—', i.discount_alloc
  FROM order_item i
  JOIN `order` o ON o.id=i.order_id AND o.status <> 'CANCELLED'
  WHERE COALESCE(JSON_TYPE(JSON_EXTRACT(i.promo_snapshot,'$.itemPromoId')),'NULL') = 'NULL'
    AND COALESCE(JSON_TYPE(JSON_EXTRACT(i.promo_snapshot,'$.shopPromoId')),'NULL') = 'NULL'
    AND COALESCE(JSON_TYPE(JSON_EXTRACT(i.promo_snapshot,'$.platformPromoId')),'NULL') = 'NULL'
) t
GROUP BY `促销层级`, `促销`
ORDER BY `命中订单行数` DESC, `促销层级`;

SELECT '=== B7+ 平台视角：补差支出（平台补贴的钱从哪出）===' AS dashboard;
SELECT COALESCE(SUM(amount),0) AS `补差合计`,
       COUNT(*)                 AS `补差笔数`,
       COUNT(DISTINCT merchant_id) AS `涉及商家数`
FROM fund_flow WHERE action='SUBSIDY';

SELECT '=== B7++ 补差明细：哪一单、哪个商家、多少钱 ===' AS dashboard;
SELECT f.biz_no AS `流水号`, f.order_id AS `子订单ID`, f.merchant_id AS `商家`,
       f.amount AS `补差金额`, f.created_at AS `记账时间`
FROM fund_flow f WHERE f.action='SUBSIDY' ORDER BY f.id;

SELECT '=== B9 承担方看板：优惠到底谁出的钱（按订单表，不按行快照）===' AS dashboard;
-- 这是回答「平台补贴多少、商家让利多少」唯一可信的口径。
-- B7 的金额列是「整行优惠」，含叠加，只能看促销热度，不能当钱看。
SELECT COALESCE(SUM(goods_amount),0)      AS `商品原价`,
       COALESCE(SUM(merchant_discount),0) AS `商家承担优惠`,
       COALESCE(SUM(platform_discount),0) AS `平台承担优惠`,
       COALESCE(SUM(points_amount),0)     AS `其中积分抵扣`,
       COALESCE(SUM(freight_amount),0)    AS `运费`,
       COALESCE(SUM(pay_amount),0)        AS `买家实付`,
       ROUND(COALESCE(SUM(goods_amount + freight_amount - pay_amount
                         - merchant_discount - platform_discount),0),2) AS `勾稽差额(应为0)`
FROM `order` WHERE status <> 'CANCELLED';

SELECT '=== B8 配置体检：哪些促销配置永远不会生效 ===' AS dashboard;
SELECT * FROM (
  -- 订单一层的优惠（满减/折扣）被配进单品互斥组：引擎的订单级只认 ORDER 组
  SELECT p.id AS `促销ID`, p.name AS `促销`, p.type AS `类型`,
         p.exclusive_group AS `互斥组`,
         CONCAT('scope=', JSON_UNQUOTE(JSON_EXTRACT(p.scope_json,'$.scope'))) AS `作用域`,
         '层级错配：订单级优惠配进单品互斥组，两条计算路径都不会走到' AS `问题`
  FROM promotion p
  WHERE p.exclusive_group='ITEM'
    AND p.type IN ('FULL_REDUCE','FULL_DISCOUNT')
    AND JSON_UNQUOTE(JSON_EXTRACT(p.scope_json,'$.scope')) IN ('SHOP','PLATFORM')
  UNION ALL
  -- 单品层的优惠被配进订单互斥组
  SELECT p.id, p.name, p.type, p.exclusive_group,
         CONCAT('skuIds=', JSON_UNQUOTE(JSON_EXTRACT(p.scope_json,'$.skuIds'))),
         '层级错配：单品优惠配进订单互斥组，单品路径不会走到'
  FROM promotion p
  WHERE p.exclusive_group='ORDER'
    AND p.type IN ('FLASH_SALE','GROUP_BUY')
) x ORDER BY `促销ID`;

SELECT '=== R11 幂等凭证对账：order_request 指向的支付单必须真实存在 ===' AS red_line;
-- 幂等表是"我已经给你创建过这张单了"的承诺。承诺指向不存在的支付单 = 用户看到成功、
-- 系统里没有单 —— 典型事故形态：幂等记录先写、事务后失败（或清理脚本删了单据没删凭证）。
SELECT r.request_id AS `请求ID`, r.pay_no AS `支付单号`, r.created_at AS `凭证时间`
FROM order_request r
LEFT JOIN payment_order p ON p.pay_no = r.pay_no
WHERE p.id IS NULL;

SELECT '=== R12 拼团人数守恒：joined_count 必须等于"有效占位"人数 ===' AS red_line;
-- joined_count 是拼团的唯一判据（成不成团、还能不能进人全看它）。它一旦和明细表对不上，
-- 就会出现两种事故：数比人多（名额白丢、永远成不了团）或人比数多（4 人挤进 3 人团）。
-- 有效占位 = PENDING（占位未付）+ PAID（已付）。
SELECT i.instance_no AS `团号`, i.joined_count AS `计数器`,
       SUM(CASE WHEN m.status IN ('PENDING','PAID') THEN 1 ELSE 0 END) AS `有效占位`,
       i.need_members AS `成团人数`, i.status AS `团状态`
FROM group_instance i
LEFT JOIN group_member m ON m.instance_no = i.instance_no
GROUP BY i.instance_no, i.joined_count, i.need_members, i.status
HAVING i.joined_count <> SUM(CASE WHEN m.status IN ('PENDING','PAID') THEN 1 ELSE 0 END);

SELECT '=== R13 成团一致性：SUCCESS 团必须全员已付，FAILED 团不得留已付的人 ===' AS red_line;
-- 这条是"钱和货"的边界：
--   SUCCESS 但有人没付 → 成团发货了却收不到钱；
--   FAILED 但有人付了   → 钱收了团没成，必须退款，留着他就是资金占用。
SELECT i.instance_no AS `团号`, i.status AS `团状态`, m.member_id AS `会员`,
       m.status AS `成员状态`, m.order_no AS `订单`, m.pay_no AS `支付单`,
       CASE WHEN i.status='SUCCESS' THEN '成团团里有未付款成员'
            ELSE '失败团里有已付款成员（未退款）' END AS `问题`
FROM group_instance i
JOIN group_member m ON m.instance_no = i.instance_no
WHERE (i.status='SUCCESS' AND m.status <> 'PAID')
   OR (i.status='FAILED'  AND m.status='PAID');

SELECT '=== R13b 成团团人数不得少于门槛，失败团不得"其实已经够了" ===' AS red_line;
SELECT i.instance_no AS `团号`, i.status AS `团状态`,
       i.joined_count AS `有效人数`, i.need_members AS `成团人数`
FROM group_instance i
WHERE (i.status='SUCCESS' AND i.joined_count < i.need_members)
   OR (i.status='FAILED'  AND i.joined_count >= i.need_members);

SELECT '=== R14 拼团单价一致性：拼团订单的行实付必须等于活动价 ===' AS red_line;
-- 拼团价是靠 promotion(type=GROUP_BUY) 算出来的，不是靠"前端传 59"。
-- 所以这条断言的真正作用是：证明"活动价确实从库里读、并真的落到订单行上"。
--
-- ⚠ 别拿 unit_price 比：unit_price 是**原价快照**（89.00），优惠金额落在
--   discount_alloc 里，实付 = item_amount − discount_alloc。第一版写成
--   `oi.unit_price <> g.group_price` → CI 立刻红 4 行，但业务其实是对的：
--   断言看错了列，不是数据错了。**红的时候先怀疑断言，再怀疑代码。**
SELECT i.instance_no AS `团号`, g.sku_id AS `SKU`, g.group_price AS `活动价`,
       oi.qty AS `件数`, oi.unit_price AS `原价快照`, oi.discount_alloc AS `行优惠`,
       ROUND(oi.item_amount - oi.discount_alloc, 2) AS `行实付`, m.order_no AS `订单`
FROM group_member m
JOIN group_instance i ON i.instance_no = m.instance_no
JOIN group_buy g      ON g.id = i.group_buy_id
JOIN `order` o        ON o.order_no = m.order_no
JOIN order_item oi    ON oi.order_id = o.id AND oi.sku_id = g.sku_id
WHERE ABS((oi.item_amount - oi.discount_alloc) - g.group_price * oi.qty) > 0.005;


SELECT '=== R15 佣金守恒：佣金 = 基数×费率，冲回 = 佣金×退款比例 ===' AS red_line;
-- 两件事一起守，因为它们是同一个错的两面：
--   ① 基数错（把运费算进佣金基数）→ 佣金虚高，平台倒贴运费
--   ② 退款了没冲回 → 佣金给多了，且只在财务对账时才炸
-- 冲回口径写死为「佣金 × 累计退款 ÷ 商品实付（不含运费）」，容差 0.011（两次四舍五入）。
-- 分母用商品实付而不是订单实付：佣金基数里没有运费，冲回也不该用运费去摊。
SELECT * FROM (
  SELECT c.order_no AS `订单`, c.channel_no AS `渠道`,
         c.base_amount AS `佣金基数`, c.rate AS `费率`, c.commission_amount AS `实记佣金`,
         ROUND(c.base_amount * c.rate, 2) AS `应计佣金`,
         c.reversed_amount AS `实记冲回`,
         ROUND(c.commission_amount * LEAST(COALESCE(a.refunded,0) / NULLIF(o.pay_amount - o.freight_amount,0), 1), 2) AS `应冲回`,
         COALESCE(a.refunded,0) AS `已退`, o.pay_amount - o.freight_amount AS `商品实付`
  FROM cps_order c
  JOIN `order` o ON o.order_no = c.order_no
  LEFT JOIN (SELECT order_id, SUM(amount) AS refunded FROM after_sale
             WHERE status <> 'REJECTED' GROUP BY order_id) a ON a.order_id = o.id
) t
WHERE ABS(t.`实记佣金` - t.`应计佣金`) > 0.005
   OR ABS(t.`实记冲回` - t.`应冲回`) > 0.011;

SELECT '=== R16 归因唯一与完整：一条归因记录必须指向真实订单和真实渠道 ===' AS red_line;
-- 归因是所有分账的起点：指向不存在的订单 = 给一笔不存在的生意发钱；
-- 指向不存在的渠道 = 钱无处可打。一单多条由 UNIQUE KEY 挡住，这里查的是"指向对不对"。
SELECT * FROM (
  SELECT c.order_no AS `订单`, c.channel_no AS `渠道`, '孤儿归因：订单不存在' AS `问题`
  FROM cps_order c LEFT JOIN `order` o ON o.order_no = c.order_no
  WHERE o.id IS NULL
  UNION ALL
  SELECT c.order_no, c.channel_no, '孤儿归因：渠道不存在'
  FROM cps_order c LEFT JOIN cps_channel ch ON ch.channel_no = c.channel_no
  WHERE ch.id IS NULL
) x;

SELECT '=== R17 结算单勾稽：结算金额 = 明细快照之和，且笔数对得上 ===' AS red_line;
-- 结算单是"给推客打款的凭证"。它必须等于明细 settle_amount 之和 —— 而且明细是用
-- 当时的净额快照的，事后退款不会改写它（改写了就等于偷偷改历史凭证）。
SELECT s.settle_no AS `结算单`, s.channel_no AS `渠道`,
       s.amount AS `单据金额`, COALESCE(SUM(c.settle_amount),0) AS `明细合计`,
       s.order_count AS `单据笔数`, COUNT(c.id) AS `明细笔数`,
       ROUND(s.amount - COALESCE(SUM(c.settle_amount),0), 2) AS `金额差`
FROM cps_settle s
LEFT JOIN cps_order c ON c.settle_no = s.settle_no
GROUP BY s.settle_no, s.channel_no, s.amount, s.order_count
HAVING ABS(s.amount - COALESCE(SUM(c.settle_amount),0)) > 0.005
    OR COUNT(c.id) <> s.order_count;

SELECT '=== R17b 结算流水对账：每张结算单必须有一笔同额 CPS_COMMISSION ===' AS red_line;
-- 文档说"结算了"但没流水 = 钱没出去，推客端显示已结算 —— 最典型的"状态和钱不一致"。
SELECT s.settle_no AS `结算单`, s.amount AS `单据金额`,
       COALESCE(f.amount,0) AS `佣金流水`,
       CASE WHEN f.id IS NULL THEN '缺流水' ELSE '金额不符' END AS `问题`
FROM cps_settle s
LEFT JOIN fund_flow f ON f.biz_no = s.settle_no AND f.action = 'CPS_COMMISSION'
WHERE f.id IS NULL OR ABS(f.amount - s.amount) > 0.005;

SELECT '=== R18 全退必冲回：整单退完的佣金记录必须是 REVERSED ===' AS red_line;
-- 钱全退了、佣金还挂着 PENDING/SETTLED —— 这条断言就是"退货冲回"这条业务规则的代码形态。
SELECT c.order_no AS `订单`, c.status AS `佣金状态`,
       COALESCE(a.refunded,0) AS `已退`, o.pay_amount AS `订单实付`,
       c.commission_amount AS `佣金`
FROM cps_order c
JOIN `order` o ON o.order_no = c.order_no
LEFT JOIN (SELECT order_id, SUM(amount) AS refunded FROM after_sale
           WHERE status <> 'REJECTED' GROUP BY order_id) a ON a.order_id = o.id
WHERE COALESCE(a.refunded,0) >= o.pay_amount - 0.005
  AND c.status <> 'REVERSED';


SELECT '=== R19 差异必须有人认领：每条差异都要有处理动作和时间戳 ===' AS red_line;
-- 「只比对不处理」是对账模块最常见的死法：每天生成 30 条红字，两周后没人看。
-- handle_action 默认 NONE，所以这条断言的结构意义是：**数据库层面不允许挂着不管**。
SELECT d.batch_no AS `批次`, d.diff_type AS `类型`, d.pay_no AS `支付单`,
       d.diff_amount AS `差额`, d.handle_action AS `动作`, d.status AS `状态`,
       CASE WHEN d.handle_action='NONE' THEN '未指派处理动作'
            ELSE '已 HANDLED 但没有处理时间' END AS `问题`
FROM recon_diff d
WHERE d.handle_action = 'NONE'
   OR (d.status = 'HANDLED' AND d.handled_at IS NULL);

SELECT '=== R20a 账单勾稽：单据总额/笔数必须等于明细合计 ===' AS red_line;
-- 同一份账单"抬头"和"明细"对不上，说明解析或入库有丢行——后面所有差异都是错的。
SELECT b.batch_no AS `批次`, b.total_amount AS `单据总额`, b.row_count AS `单据笔数`,
       COALESCE(SUM(r.amount),0) AS `明细合计`, COUNT(r.id) AS `明细笔数`,
       ROUND(b.total_amount - COALESCE(SUM(r.amount),0), 2) AS `金额差`
FROM recon_batch b
LEFT JOIN recon_bill_row r ON r.batch_no = b.batch_no
GROUP BY b.batch_no, b.total_amount, b.row_count
HAVING ABS(b.total_amount - COALESCE(SUM(r.amount),0)) > 0.005
    OR COUNT(r.id) <> b.row_count;

SELECT '=== R20b 差异与标记一致：MATCH 行不得有差异，非 MATCH 行必须有差异 ===' AS red_line;
-- 抓的是"算出来没落库"和"落库了没标记"：两者都会让看板骗人。
-- 注意只判"有/无"，不判"几条"——一行可能同时金额不符 + 状态不符，那是两条差异。
SELECT * FROM (
  SELECT r.batch_no AS `批次`, r.channel_trade_no AS `渠道流水`, r.match_result AS `标记`,
         COUNT(d.id) AS `差异条数`,
         '标了 MATCH 却有差异' AS `问题`
  FROM recon_bill_row r
  JOIN recon_diff d ON d.batch_no = r.batch_no AND d.channel_trade_no = r.channel_trade_no
  WHERE r.match_result = 'MATCH'
  GROUP BY r.batch_no, r.channel_trade_no, r.match_result
  UNION ALL
  SELECT r.batch_no, r.channel_trade_no, r.match_result, 0,
         '标了差异却没有差异行'
  FROM recon_bill_row r
  WHERE r.match_result <> 'MATCH'
    AND NOT EXISTS (SELECT 1 FROM recon_diff d
                    WHERE d.batch_no = r.batch_no AND d.channel_trade_no = r.channel_trade_no)
) x;

SELECT '=== R21 四类差异必须齐全（否则注入没生效，其它断言在放假）===' AS red_line;
-- 这条是"断言的断言"：证明脚手架真的造出了四类差异。
-- 一个永远抓不到东西的红线，比没有红线更危险——它会让你以为自己在守。
SELECT t.need AS `缺失类别`, b.batch_no AS `最近批次`
FROM (SELECT 'AMOUNT' AS need UNION ALL SELECT 'STATUS' UNION ALL SELECT 'SHORT' UNION ALL SELECT 'LONG') t
CROSS JOIN (SELECT batch_no FROM recon_batch ORDER BY id DESC LIMIT 1) b
LEFT JOIN (SELECT DISTINCT diff_type FROM recon_diff
           WHERE batch_no = (SELECT batch_no FROM recon_batch ORDER BY id DESC LIMIT 1)) d
       ON d.diff_type = t.need
WHERE d.diff_type IS NULL;

SELECT '=== B16 对账看板：四类差异与处理动作分布 ===' AS dashboard;
SELECT d.batch_no AS `批次`, d.diff_type AS `类型`, d.handle_action AS `动作`,
       COUNT(*) AS `笔数`, ROUND(SUM(d.diff_amount),2) AS `差额合计`
FROM recon_diff d
WHERE d.batch_no = (SELECT batch_no FROM recon_batch ORDER BY id DESC LIMIT 1)
GROUP BY d.batch_no, d.diff_type, d.handle_action
ORDER BY FIELD(d.diff_type,'AMOUNT','STATUS','SHORT','LONG');


-- ============================================================
-- M16 上半场 · 商户进件（R22–R24）
-- ============================================================

SELECT '=== R22 提交之后必需材料不得缺失或过期（进件不许"带病提交"）===' AS red_line;
-- 为什么这条要站在"提交后"而不是"开户后"：材料缺失在提交那一刻就已经是错的，
-- 等开户再查，中间几天渠道已经按错材料审了一轮，返工成本完全不一样。
-- 状态口径：UPLOADED=商家传了，PASS=渠道复核通过；两者都算"有"，MISSING/REJECTED 都不算。
SELECT a.apply_no AS `申请单`, a.status AS `进件状态`, m.doc_type AS `缺失材料`,
       m.status AS `材料状态`, m.expire_at AS `有效期`,
       CASE WHEN m.expire_at IS NOT NULL AND m.expire_at < CURDATE() THEN '材料已过期'
            ELSE '材料未上传/未通过' END AS `问题`
FROM mch_apply a
JOIN mch_material m ON m.apply_no = a.apply_no
WHERE a.status IN ('SUBMITTED','REVIEWING','SIGNED','OPENED','FROZEN')
  AND m.required = 1
  AND (m.status NOT IN ('UPLOADED','PASS')
       OR (m.expire_at IS NOT NULL AND m.expire_at < CURDATE()));

SELECT '=== R23 状态迁移必须在白名单内（状态机不是注释，是约束）===' AS red_line;
-- 日志里出现白名单外的迁移，只有两种原因：有人直接 UPDATE 了状态表，
-- 或者代码里加了一条没登记的新路径。两种都必须当场暴露——否则这张状态机就是装饰。
SELECT l.apply_no AS `申请单`, l.from_status AS `从`, l.to_status AS `到`,
       l.operator AS `操作人`, l.created_at AS `时间`
FROM mch_apply_log l
LEFT JOIN (
            SELECT 'NONE' AS f, 'DRAFT' AS t
  UNION ALL SELECT 'DRAFT','SUBMITTED'
  UNION ALL SELECT 'SUBMITTED','REVIEWING'
  UNION ALL SELECT 'REVIEWING','REJECTED'
  UNION ALL SELECT 'REJECTED','SUBMITTED'
  UNION ALL SELECT 'REVIEWING','SIGNED'
  UNION ALL SELECT 'SIGNED','OPENED'
  UNION ALL SELECT 'OPENED','FROZEN'
  UNION ALL SELECT 'FROZEN','OPENED'
) w ON w.f = l.from_status AND w.t = l.to_status
WHERE w.f IS NULL;

SELECT '=== R24 OPENED 必须真的能收款：有 ENABLE 的渠道商户号 + 商家侧二级商户号回填 ===' AS red_line;
-- "状态改成 OPENED"和"能收款"是两件事。这条要的是三处同时为真：
-- 进件 OPENED、channel_mch 有 ENABLE 记录、merchant.wx_sub_mchid 非空。
-- 任何一处空着，下单时就会报"商户未开通"，而这时人工看后台状态是"已开通"——最难查的一类故障。
SELECT a.apply_no AS `申请单`, a.merchant_id AS `商家`, a.status AS `进件状态`,
       COALESCE(cm.status,'无记录') AS `渠道记录`, cm.channel_mch_id AS `渠道商户号`,
       COALESCE(m.wx_sub_mchid,'NULL') AS `商家二级商户号`,
       CASE WHEN cm.id IS NULL THEN '没有 channel_mch 记录'
            WHEN cm.status <> 'ENABLE' THEN '渠道记录不是 ENABLE'
            ELSE '商家侧二级商户号没回填' END AS `问题`
FROM mch_apply a
LEFT JOIN channel_mch cm
       ON cm.merchant_id = a.merchant_id AND cm.status = 'ENABLE'
LEFT JOIN merchant m ON m.id = a.merchant_id
WHERE a.status = 'OPENED'
  AND (cm.id IS NULL OR cm.status <> 'ENABLE'
       OR m.wx_sub_mchid IS NULL OR m.wx_sub_mchid = '');

SELECT '=== B17 进件看板：每个申请卡在哪一步、缺什么 ===' AS dashboard;
SELECT a.apply_no AS `申请单`, a.merchant_id AS `商家`, a.status AS `状态`,
       a.reject_code AS `驳回码`,
       SUM(CASE WHEN m.required=1 AND m.status NOT IN ('UPLOADED','PASS') THEN 1 ELSE 0 END) AS `缺必需材料`,
       COUNT(m.id) AS `材料项`,
       a.created_at AS `建单时间`, a.opened_at AS `开通时间`
FROM mch_apply a
LEFT JOIN mch_material m ON m.apply_no = a.apply_no
GROUP BY a.apply_no, a.merchant_id, a.status, a.reject_code, a.created_at, a.opened_at
ORDER BY a.id DESC;


-- ============================================================
-- M16 下半场 · 支付回调协议（R25–R28）
-- ============================================================

SELECT '=== R25 同一支付单只允许一条"验签通过且已入账"的通知 ===' AS red_line;
-- 渠道重发通知是常态（超时重试、多机房各发一次）。幂等失效的典型症状就是这里出现 2 条，
-- 而金额看板会跟着翻倍——所以这条盯的是"钱被算了两遍"的源头。
SELECT n.pay_no AS `支付单`, COUNT(*) AS `入账通知条数`,
       GROUP_CONCAT(n.notify_no ORDER BY n.id) AS `报文号`
FROM pay_notify n
WHERE n.verify_result = 'OK' AND n.handled = 1
GROUP BY n.pay_no
HAVING COUNT(*) > 1;

SELECT '=== R26 没验过的通知一律不许入账（BAD_SIGN/EXPIRED/AMOUNT_MISMATCH/DUPLICATE）===' AS red_line;
-- "验签失败也先把单置成已付，反正用户说付了" —— 这是支付模块最贵的一行代码。
SELECT n.notify_no AS `报文号`, n.pay_no AS `支付单`, n.verify_result AS `验签结果`,
       n.handled AS `已入账`, n.amount AS `报文金额`, n.note AS `说明`
FROM pay_notify n
WHERE n.verify_result <> 'OK' AND n.handled = 1;

SELECT '=== R27 入账金额必须等于订单金额（签名只证来源，不证金额）===' AS red_line;
-- 这是本模块最容易被跳过的一步：验签通过就入账。渠道自己算错、或者有人拿旧报文重签，
-- 签名全都是"真的"，唯一能拦住的是本地金额核对。
SELECT n.pay_no AS `支付单`, n.amount AS `报文金额`, p.total_amount AS `订单金额`,
       ROUND(n.amount - p.total_amount, 2) AS `差额`, n.notify_no AS `报文号`
FROM pay_notify n
JOIN payment_order p ON p.pay_no = n.pay_no
WHERE n.verify_result = 'OK' AND n.handled = 1
  AND ABS(n.amount - p.total_amount) > 0.005;

SELECT '=== R28 验签通过却没入账：报文说 OK，支付单还是 INIT ===' AS red_line;
-- 抓"静默丢单"：回调处理到一半抛异常、或者入账后回写失败。
-- 用户已经付了钱，后台显示待支付，客服只能手工补单——线上最典型的一类资损投诉。
SELECT n.pay_no AS `支付单`, n.notify_no AS `报文号`, n.amount AS `报文金额`,
       p.status AS `支付单状态`, n.received_at AS `收报文时间`
FROM pay_notify n
JOIN payment_order p ON p.pay_no = n.pay_no
WHERE n.verify_result = 'OK' AND n.handled = 1 AND p.status = 'INIT';

SELECT '=== B18 支付回调看板：四种结果各多少条、真入账几条 ===' AS dashboard;
SELECT n.verify_result AS `验签结果`, COUNT(*) AS `报文数`,
       SUM(n.handled) AS `入账数`, ROUND(SUM(n.amount),2) AS `报文金额合计`
FROM pay_notify n
GROUP BY n.verify_result
ORDER BY FIELD(n.verify_result,'OK','DUPLICATE','AMOUNT_MISMATCH','BAD_SIGN','EXPIRED');


-- ============================================================
-- M17 · 埋点与业务事件接通（R29–R31）
-- ============================================================

SELECT '=== R29 业务单必须被埋点覆盖：每张已支付单都要有一条 pay_success ===' AS red_line;
-- 这是"业务 → 埋点"方向，R9 管的是反方向（事件指向的单据必须存在）。
-- 两个方向都要守：只守反向，数据干净但漏斗缺格；只守正向，漏斗完整但事件可能是假的。
-- 典型漏法：支付走的是老接口、回调里没埋点、或者埋点代码在 try 里被吞了。
-- 判据刻意用 status（与 B2 同口径），不用 paid_at：paid_at 只有 pay_order 会写，
-- 拿它当"已支付"的定义等于"只有走过 pay_order 的单才算数"——而 pay_order 正是
-- 写埋点的那段代码。环路自证，打点被删了这条也不会红。
SELECT p.pay_no AS `支付单`, p.total_amount AS `金额`, p.paid_at AS `支付时间`,
       p.status AS `支付单状态`
FROM payment_order p
WHERE p.status IN ('PAID', 'PARTIAL_REFUND', 'REFUNDED')
  AND NOT EXISTS (SELECT 1 FROM event_log e
                  WHERE e.event_type = 'pay_success' AND e.biz_no = p.pay_no);

SELECT '=== R30 漏斗末两格只许业务打点写（event_no 命名约定）===' AS red_line;
-- "下单/支付"这两格一旦是合成或伪造就废了：漏斗末端会好看，但转化率是编的。
-- 判据用命名约定（业务打点固定 EV-<类型>-<单号>，合成器用 EV<8位随机>）：
-- 谁往这两格里塞来路不明的事件，这里立刻红。
SELECT e.event_no AS `事件号`, e.event_type AS `类型`,
       e.biz_no AS `业务单号`, e.session_id AS `会话`
FROM event_log e
WHERE e.event_type IN ('order_submit', 'pay_success')
  AND e.event_no NOT LIKE 'EV-%-%';

SELECT '=== R31 同一业务单同一类型只能一条事件（重报不得灌成两倍）===' AS red_line;
-- 前端重试、页面刷新、双发都会让同一次行为报两遍。
-- event_no 的唯一索引是代码层的守，这条是数据层的守——两者必须都在。
SELECT biz_no AS `业务单号`, event_type AS `类型`, COUNT(*) AS `条数`,
       GROUP_CONCAT(event_no ORDER BY id) AS `事件号`
FROM event_log
WHERE biz_no IS NOT NULL
  AND event_type IN ('order_submit', 'pay_success')
GROUP BY biz_no, event_type
HAVING COUNT(*) > 1;

SELECT '=== B19 业务→埋点覆盖率：付了钱的单，有多少留下了事件 ===' AS dashboard;
SELECT
  (SELECT COUNT(*) FROM payment_order
    WHERE status IN ('PAID', 'PARTIAL_REFUND', 'REFUNDED'))                     AS `已支付单`,
  (SELECT COUNT(DISTINCT biz_no) FROM event_log
    WHERE event_type = 'pay_success' AND biz_no IS NOT NULL)                    AS `有支付事件`,
  ROUND(100 * (SELECT COUNT(DISTINCT biz_no) FROM event_log
                WHERE event_type = 'pay_success' AND biz_no IS NOT NULL)
        / NULLIF((SELECT COUNT(*) FROM payment_order
                  WHERE status IN ('PAID', 'PARTIAL_REFUND', 'REFUNDED')), 0), 2) AS `覆盖率%`,
  (SELECT COUNT(*) FROM event_log WHERE event_type = 'order_submit')             AS `下单事件`,
  (SELECT COUNT(*) FROM event_log WHERE event_type = 'pay_success')              AS `支付事件`,
  (SELECT COUNT(*) FROM event_log WHERE session_id LIKE 'SYN%')                  AS `合成会话事件`;

SELECT '=== R32 有落地页就必须有来源：unknown 里不许混进真实浏览 ===' AS red_line;
-- M17 把"没有前端埋点的成交"标成 unknown（以前塞进 direct，把 direct 的转化率抬成假的）。
-- 但 unknown 只该装"后端自己写的事件"（S-BIZ-<pay_no>，没有落地页）。
-- 如果某个 unknown 会话居然有 page_view，说明前端埋点把 utm/source 丢了——
-- 那是采集端的问题，比归因不准更严重：它会让所有渠道报告一起失真。
SELECT session_id AS `会话`, first_source AS `首次来源`, has_pv AS `有落地页`,
       has_paid AS `有支付`, started_at AS `开始时间`
FROM v_funnel_session
WHERE first_source = 'unknown' AND has_pv = 1;

SELECT '=== R33 售后必须有埋点：每张已完成的售后单都要有一条 refund_apply ===' AS red_line;
-- 与 R29 对称。退款是最容易漏埋点的一段：它常常由运营在后台点一下，
-- 前端根本不经过，于是"退款率"只能用订单表反推，售后体验那条线永远看不见。
-- 判据用 status='DONE'：处理中的售后单还没有结果，不该被判违规。
SELECT a.after_sale_no AS `售后单`, a.amount AS `退款金额`,
       a.type AS `类型`, a.done_at AS `完成时间`
FROM after_sale a
WHERE a.status = 'DONE'
  AND NOT EXISTS (SELECT 1 FROM event_log e
                  WHERE e.event_type = 'refund_apply' AND e.biz_no = a.after_sale_no);

SELECT '=== B20 售后埋点覆盖率：退了钱的单，有多少留下了事件 ===' AS dashboard;
SELECT
  (SELECT COUNT(*) FROM after_sale WHERE status = 'DONE')                        AS `已完成售后`,
  (SELECT COUNT(DISTINCT biz_no) FROM event_log
    WHERE event_type = 'refund_apply' AND biz_no IS NOT NULL)                    AS `有退款事件`,
  ROUND(100 * (SELECT COUNT(DISTINCT biz_no) FROM event_log
                WHERE event_type = 'refund_apply' AND biz_no IS NOT NULL)
        / NULLIF((SELECT COUNT(*) FROM after_sale WHERE status = 'DONE'), 0), 2) AS `覆盖率%`,
  (SELECT ROUND(COALESCE(SUM(amount), 0), 2) FROM after_sale WHERE status = 'DONE') AS `退款金额`,
  (SELECT COUNT(*) FROM event_log WHERE event_type = 'refund_apply')              AS `退款事件条数`;

SELECT '=== B21 渠道成交额：归不到任何渠道的 GMV 有多少 ===' AS dashboard;
-- 和 B13（按会话数看）互补：B13 回答"哪个渠道来的人多"，这里回答"钱从哪个渠道来"。
-- unknown 那一行就是"这笔钱我们不知道是谁带来的"——不是零，是账上的一个洞，
-- 所以必须单列，不能并进 direct（M18 之前的错法）。
SELECT f.first_source                                              AS `来源`,
       COUNT(DISTINCT e.biz_no)                                    AS `支付单`,
       ROUND(SUM(p.total_amount), 2)                               AS `成交额`,
       ROUND(100 * SUM(p.total_amount)
             / NULLIF((SELECT SUM(p2.total_amount) FROM event_log e2
                       JOIN payment_order p2 ON p2.pay_no = e2.biz_no
                       WHERE e2.event_type = 'pay_success'), 0), 2)    AS `占比%`
FROM event_log e
JOIN payment_order p   ON p.pay_no = e.biz_no
JOIN v_funnel_session f ON f.session_id = e.session_id
WHERE e.event_type = 'pay_success'
GROUP BY f.first_source
ORDER BY `成交额` DESC;

SELECT '=== R34 归因守恒：各渠道成交额之和必须等于已支付单总额（差 0）===' AS red_line;
-- 这是 B21 的勾稽式：左边是"按渠道加起来的钱"，右边是"支付单上的钱"。
-- 差一分就说明有一笔成交归不到渠道、或者被重复归因了。
-- 只判断不展示：差额为 0 时返回空，红了才出现那一行。
SELECT ROUND(
         (SELECT COALESCE(SUM(p.total_amount), 0) FROM payment_order p
           WHERE p.status IN ('PAID', 'PARTIAL_REFUND', 'REFUNDED'))
       - (SELECT COALESCE(SUM(p.total_amount), 0) FROM event_log e
            JOIN payment_order p ON p.pay_no = e.biz_no
           WHERE e.event_type = 'pay_success'), 2) AS `差额`
FROM (SELECT 1 AS x) z
HAVING `差额` <> 0;

SELECT '=== R35 售后迁移必须在「该类型自己的」白名单里 ===' AS red_line;
-- 与 R23（进件迁移白名单）同一套思路：状态字段谁都能 UPDATE，
-- 唯一能证明"只走了该走的路"的东西，是一条条日志。
-- M20 把它升级成按 type 分叉：只看 from/to 的话，"换货单走到 REFUNDING"
-- 也能全绿——而换货进了 REFUNDING 就会写一条 REFUND，账上凭空多一笔退款。
-- 白名单不看业务类型，等于允许了错的行为。
SELECT l.after_sale_id AS `售后ID`, a.type AS `售后类型`,
       l.from_status AS `从`, l.to_status AS `到`, l.operator AS `操作方`, l.ts AS `时间`
FROM after_sale_log l
JOIN after_sale a ON a.id = l.after_sale_id
WHERE NOT (
      (l.from_status = 'NONE' AND l.to_status = 'APPLY')                       -- 出生那一行，三类都一样
   OR (a.type = 'REFUND_ONLY'  AND l.from_status = 'APPLY'     AND l.to_status IN ('AUDITING','CLOSED'))
   OR (a.type = 'REFUND_ONLY'  AND l.from_status = 'AUDITING'  AND l.to_status IN ('APPROVED','REJECTED'))
   OR (a.type = 'REFUND_ONLY'  AND l.from_status = 'APPROVED'  AND l.to_status = 'REFUNDING')
   OR (a.type = 'REFUND_ONLY'  AND l.from_status = 'REFUNDING' AND l.to_status IN ('DONE','CLOSED'))
   OR (a.type = 'RETURN_REFUND' AND l.from_status = 'APPLY'     AND l.to_status IN ('AUDITING','CLOSED'))
   OR (a.type = 'RETURN_REFUND' AND l.from_status = 'AUDITING'  AND l.to_status IN ('APPROVED','REJECTED'))
   OR (a.type = 'RETURN_REFUND' AND l.from_status = 'APPROVED'  AND l.to_status = 'RETURNING')
   OR (a.type = 'RETURN_REFUND' AND l.from_status = 'RETURNING' AND l.to_status IN ('REFUNDING','CLOSED'))
   OR (a.type = 'RETURN_REFUND' AND l.from_status = 'REFUNDING' AND l.to_status IN ('DONE','CLOSED'))
   OR (a.type = 'EXCHANGE'      AND l.from_status = 'APPLY'     AND l.to_status IN ('AUDITING','CLOSED'))
   OR (a.type = 'EXCHANGE'      AND l.from_status = 'AUDITING'  AND l.to_status IN ('APPROVED','REJECTED'))
   OR (a.type = 'EXCHANGE'      AND l.from_status = 'APPROVED'  AND l.to_status = 'RETURNING')
   OR (a.type = 'EXCHANGE'      AND l.from_status = 'RETURNING' AND l.to_status IN ('DONE','CLOSED'))
);

SELECT '=== R36 状态与完成时间必须一致（DONE 才有 done_at）===' AS red_line;
-- 典型的"补数据"事故：为了让报表好看，手工 UPDATE done_at 却没改状态；
-- 或者把状态改成 DONE 忘了写时间。两种都会让"退款时长"失真。
SELECT a.after_sale_no AS `售后单`, a.status AS `状态`, a.done_at AS `完成时间`
FROM after_sale a
WHERE (a.status = 'DONE'  AND a.done_at IS NULL)
   OR (a.status <> 'DONE' AND a.done_at IS NOT NULL);

SELECT '=== R37 unknown 必须可解释：没有来源的支付事件要说清是哪一类 ===' AS red_line;
-- M19 把 unknown 拆成 SERVER（后端链路写的）和 CLIENT（前端上报但 utm 丢了）。
-- 如果某条支付事件既归不到渠道、又没写 channel_kind，那它就彻底不可解释了——
-- 既不能算渠道功劳，也不能算产品缺陷，只能算数据黑洞。
SELECT e.biz_no AS `支付单`, e.session_id AS `会话`,
       COALESCE(JSON_UNQUOTE(JSON_EXTRACT(e.props, '$.channel_kind')), '缺失') AS `渠道类型`
FROM event_log e
JOIN v_funnel_session f ON f.session_id = e.session_id
WHERE e.event_type = 'pay_success'
  AND f.first_source = 'unknown'
  AND JSON_EXTRACT(e.props, '$.channel_kind') IS NULL;

SELECT '=== B22 售后时长：从申请到到账几小时（P50 / P90，不是平均）===' AS dashboard;
-- 只有状态机才可能算出这个数。以前 INSERT 时直接 DONE，created_at 和 done_at 同一秒，
-- 永远得 0——那不是"退得快"，是"没有过程"。
SELECT COUNT(*)                                                       AS `已完成售后`,
       ROUND(AVG(TIMESTAMPDIFF(MINUTE, a.created_at, a.done_at)) / 60, 2) AS `平均小时`,
       ROUND(MAX(CASE WHEN p.rk = CEIL(p.n * 0.5)  THEN p.h END), 2)  AS `P50`,
       ROUND(MAX(CASE WHEN p.rk = CEIL(p.n * 0.9)  THEN p.h END), 2)  AS `P90`
FROM after_sale a
JOIN (SELECT id, TIMESTAMPDIFF(MINUTE, created_at, done_at) / 60 AS h,
             ROW_NUMBER() OVER (ORDER BY TIMESTAMPDIFF(MINUTE, created_at, done_at)) AS rk,
             COUNT(*) OVER () AS n
      FROM after_sale WHERE status = 'DONE') p ON p.id = a.id
WHERE a.status = 'DONE';

SELECT '=== B23 没有来源的成交，是哪一类（SERVER=后端链路 / CLIENT=前端丢了 utm）===' AS dashboard;
-- B21 只告诉你 unknown 有多少钱，这里回答"这些钱为什么没有来源"。
-- SERVER 是产品形态（拼团/分销/回调没有页面可挂），CLIENT 才是真缺陷（采集端弄丢了）。
SELECT COALESCE(JSON_UNQUOTE(JSON_EXTRACT(e.props, '$.channel_kind')), '缺失') AS `写入方`,
       COUNT(DISTINCT e.biz_no)                AS `支付单`,
       ROUND(SUM(p.total_amount), 2)           AS `成交额`,
       ROUND(100 * SUM(p.total_amount)
             / NULLIF((SELECT SUM(p2.total_amount) FROM event_log e2
                        JOIN payment_order p2 ON p2.pay_no = e2.biz_no
                        JOIN v_funnel_session f2 ON f2.session_id = e2.session_id
                       WHERE e2.event_type = 'pay_success'
                         AND f2.first_source = 'unknown'), 0), 2) AS `占 unknown 的%`
FROM event_log e
JOIN payment_order p    ON p.pay_no = e.biz_no
JOIN v_funnel_session f ON f.session_id = e.session_id
WHERE e.event_type = 'pay_success' AND f.first_source = 'unknown'
GROUP BY `写入方`
ORDER BY `成交额` DESC;

SELECT '=== R38 换货不得产生退款流水：那不是退款，是替换 ===' AS red_line;
-- 换货和退货退款在财务上是两件事：钱没退，货换了一件，佣金照收。
-- 一旦换货单写了 REFUND 流水，账上会多出一笔"平台退给会员"的支出，
-- 而会员实际一分钱没收到——对账时会变成一笔永远对不上的差异。
SELECT a.after_sale_no AS `换货单`, a.status AS `状态`,
       f.action AS `资金动作`, f.amount AS `金额`
FROM after_sale a
JOIN fund_flow f ON f.biz_no = a.after_sale_no
WHERE a.type = 'EXCHANGE' AND f.action IN ('REFUND', 'COMMISSION_REV');

SELECT '=== R39 order.status=REFUNDED 必须是「全部行都退满」 ===' AS red_line;
-- M20 起部分退款单独记 PARTIAL_REFUND。如果一张单只退了一行却被标成
-- REFUNDED，那么"同单还能不能再退"就失去了判断依据——而 R8 只算金额不超，
-- 拦不住"状态说退完了、其实还有行没退"。
-- 判据：该单每一行的累计退款（剔除 REJECTED）都要 >= 该行实付。
SELECT o.order_no AS `订单`, o.status AS `状态`,
       ROUND(SUM(i.pay_amount), 2) AS `实付合计`,
       ROUND(SUM(COALESCE((SELECT SUM(a.amount) FROM after_sale a
                            WHERE a.order_item_id = i.id
                              AND a.status <> 'REJECTED'), 0)), 2) AS `已退合计`
FROM `order` o
JOIN order_item i ON i.order_id = o.id
WHERE o.status = 'REFUNDED'
GROUP BY o.id, o.order_no, o.status
HAVING SUM(CASE WHEN COALESCE((SELECT SUM(a.amount) FROM after_sale a
                                WHERE a.order_item_id = i.id
                                  AND a.status <> 'REJECTED'), 0) >= i.pay_amount
                 THEN 0 ELSE 1 END) > 0;

SELECT '=== R40 PARTIAL_REFUND 必须真的退过一部分（不是随手标的状态）===' AS red_line;
-- 反向的一致性：状态说有部分退款，账上却一分没退，说明状态被手工改过，
-- 或者退款流程中途失败却没回滚状态。两种都会让"还能退多少"算错。
SELECT o.order_no AS `订单`, o.status AS `状态`,
       ROUND(COALESCE(SUM(a.amount), 0), 2) AS `已退`
FROM `order` o
LEFT JOIN after_sale a ON a.order_id = o.id AND a.status <> 'REJECTED'
WHERE o.status = 'PARTIAL_REFUND'
GROUP BY o.id, o.order_no, o.status
HAVING COALESCE(SUM(a.amount), 0) <= 0;

SELECT '=== B24 售后类型分布：三类各多少单、多久办完 ===' AS dashboard;
-- 三类走的站数不同（仅退款 4 站、退货退款 5 站、换货 4 站但不经资金），
-- 放在一起看平均时长是没有意义的——所以按类型分开算。
SELECT a.type                                                          AS `类型`,
       COUNT(*)                                                        AS `单数`,
       ROUND(SUM(CASE WHEN a.type = 'EXCHANGE' THEN 0 ELSE a.amount END), 2) AS `退款金额`,
       ROUND(AVG(CASE WHEN a.status = 'DONE'
                      THEN TIMESTAMPDIFF(MINUTE, a.created_at, a.done_at) / 60 END), 2) AS `平均小时`
FROM after_sale a
GROUP BY a.type
ORDER BY `单数` DESC;

SELECT '=== B25 部分退款监控：还有多少没退完 ===' AS dashboard;
-- 商家最想知道的两个数：有多少单只退了一部分（还会再来找），
-- 以及这些单里还剩多少钱没退（最坏情况要准备多少现金）。
SELECT COUNT(DISTINCT o.id)                                          AS `部分退款订单`,
       COUNT(DISTINCT o.member_id)                                   AS `涉及会员`,
       ROUND(SUM(o.pay_amount), 2)                                   AS `这些单实付`,
       ROUND(SUM(o.pay_amount) - COALESCE(SUM(r.got), 0), 2)         AS `剩余可退`
FROM `order` o
LEFT JOIN (SELECT order_id, SUM(amount) AS got FROM after_sale
           WHERE status <> 'REJECTED' GROUP BY order_id) r ON r.order_id = o.id
WHERE o.status = 'PARTIAL_REFUND';


-- ============================================================
-- M21 · 数据可信度：把"100%"拆成"能追到人的"和"只有兜底的"
-- ============================================================

SELECT '=== B26 支付会话来路：这些钱里有几笔真能追到一个人 ===' AS dashboard;
-- B14 一直显示 100%，但那个 100% 是同义反复：pay_success 的 session_id 和 biz_no
-- 都是从同一个 pay_no 拼出来的（S-BIZ-<pay_no>），join 键自己跟自己。
-- 它证明的是"字符串接得上字符串"，不是"这笔钱追得到谁"。
-- 真正的判据只有一条：**这张支付单上有没有记着一个前端会话**。
--   CLIENT       = 有 → 能接回"逛→加购→下单"，渠道/漏斗/人群都算得动
--   BIZ_FALLBACK = 没有 → 事件挂在孤立会话上，金额只能进 unknown
-- 所以这张表不叫"覆盖率"，叫"来路"：它给的是一个诚实的比例，不是一个满分。
SELECT CASE WHEN p.session_id IS NULL OR p.session_id LIKE 'S-BIZ-%'
                 THEN 'BIZ_FALLBACK' ELSE 'CLIENT' END                 AS `来路`,
       COUNT(*)                                                     AS `支付单`,
       ROUND(SUM(p.total_amount), 2)                                 AS `金额`,
       ROUND(100 * SUM(p.total_amount)
             / NULLIF((SELECT SUM(p2.total_amount) FROM payment_order p2
                        WHERE p2.status IN ('PAID','PARTIAL_REFUND','REFUNDED')), 0), 2) AS `占比%`
FROM payment_order p
WHERE p.status IN ('PAID', 'PARTIAL_REFUND', 'REFUNDED')
GROUP BY `来路`
ORDER BY `金额` DESC;

SELECT '=== R41 兜底会话只能装业务事件：S-BIZ-* 里不许有前端行为 ===' AS red_line;
-- 比 R32 更硬的一条。R32 说的是"unknown 不许有落地页"，留了个缝：
-- 兜底会话如果被前端误用（把 S-BIZ 当 session_id 传进来），它依然算 unknown、
-- 依然没有 page_view，R32 不会红——但那条链上的加购、结算全被吞进了"系统单"。
-- 这里直接按会话名前缀判：兜底会话只有一件事该发生，就是业务打点那一条。
SELECT f.session_id AS `会话`, f.first_source AS `来源`,
       f.has_pv AS `有落地页`, f.has_iv AS `看过详情`,
       f.has_cart AS `有加购`, f.has_checkout AS `有结算`, f.has_order AS `有下单`
FROM v_funnel_session f
WHERE f.session_id LIKE 'S-BIZ-%'
  AND (f.has_pv + f.has_iv + f.has_cart + f.has_checkout) > 0;

SELECT '=== R42 来路守恒：没前端会话的钱，必须正好等于 B21 的 unknown ===' AS red_line;
-- 两张看板说的是同一件事，必须能对上：
--   左边 = 支付单上"没记前端会话"的已支付金额（B26 的 BIZ_FALLBACK）
--   右边 = 事件归因到 unknown 的金额（B21 的那一行）
-- 对不上只有两种可能，两种都是 bug：
--   左 > 右 → 有笔钱没有支付事件，从 B21 里漏掉了（R29 的漏法）；
--   左 < 右 → 有个 unknown 会话并不是兜底会话，它挂了真实成交却没有来源（前端丢了 utm）。
-- 这条断言等于给"unknown 到底是谁"上了锁：以后它涨了，一定是钱真从后端来的，
-- 不是前端把参数丢了。只判断不展示：差 0 时返回空。
SELECT ROUND(
         (SELECT COALESCE(SUM(p.total_amount), 0) FROM payment_order p
           WHERE p.status IN ('PAID','PARTIAL_REFUND','REFUNDED')
             AND (p.session_id IS NULL OR p.session_id LIKE 'S-BIZ-%'))
       - (SELECT COALESCE(SUM(p.total_amount), 0) FROM event_log e
            JOIN payment_order p ON p.pay_no = e.biz_no
            JOIN v_funnel_session f ON f.session_id = e.session_id
           WHERE e.event_type = 'pay_success' AND f.first_source = 'unknown'), 2) AS `差额`
FROM (SELECT 1 AS x) z
HAVING `差额` <> 0;


-- ============================================================
-- M22 · 看板自证：我是谁、几点算的、两个"已支付"对不对得上
-- ============================================================

SELECT '=== B27 三大守恒一览：每一行都该是 0.00 ===' AS dashboard;
-- 三条守恒涉及三个不同的"总额"，只要有一条不平衡，说明两个数是按不同口径算出来的。
-- 这类问题最阴的地方是：每个单看都"有数"，只有并排放才看出矛盾——所以并排放。
SELECT ROUND((SELECT COALESCE(SUM(p.total_amount), 0) FROM payment_order p
               WHERE p.status IN ('PAID','PARTIAL_REFUND','REFUNDED'))
             - (SELECT COALESCE(SUM(o.pay_amount), 0) FROM `order` o
                 WHERE o.paid_at IS NOT NULL), 2)                          AS `①支付单侧−订单侧`,
       ROUND((SELECT COALESCE(SUM(p.total_amount), 0) FROM payment_order p
               WHERE p.status IN ('PAID','PARTIAL_REFUND','REFUNDED'))
             - (SELECT COALESCE(SUM(p.total_amount), 0) FROM event_log e
                 JOIN payment_order p ON p.pay_no = e.biz_no
                WHERE e.event_type = 'pay_success'), 2)                    AS `②支付单侧−渠道加总`,
       ROUND((SELECT COALESCE(SUM(p.total_amount), 0) FROM payment_order p
               WHERE p.status IN ('PAID','PARTIAL_REFUND','REFUNDED')
                 AND (p.session_id IS NULL OR p.session_id LIKE 'S-BIZ-%'))
             - (SELECT COALESCE(SUM(p.total_amount), 0) FROM event_log e
                 JOIN payment_order p ON p.pay_no = e.biz_no
                 JOIN v_funnel_session f ON f.session_id = e.session_id
                WHERE e.event_type = 'pay_success' AND f.first_source = 'unknown'), 2) AS `③兜底来路−unknown`,
       (SELECT COUNT(*) FROM payment_order)                                AS `支付单行数`,
       (SELECT COUNT(*) FROM `order`)                                      AS `订单行数`;

SELECT '=== R43 两个「已支付」必须相等：支付单侧 = 订单侧（差 0）===' AS red_line;
-- R34 守的是"渠道加总 = 支付单加总"。但"已支付"在这套代码里有两个定义：
--   order.paid_at IS NOT NULL  （B1 的成交额用它）
--   payment_order.status IN (...)（B2 的成功率、B21/B26 的金额用它）
-- 只守一条，另一条就没人看。M22 之前真的漏了一次：用户在页面上手点一单，
-- 前端多报了一条 pay_success，于是渠道加总比成交额多出 87 元——
-- 而 R34 全绿，因为它两边都在看 payment_order。
-- 判据只比总差额，不猜原因：差额不为 0 就说明有一侧少算/多算了一张单。
SELECT ROUND(
         (SELECT COALESCE(SUM(p.total_amount), 0) FROM payment_order p
           WHERE p.status IN ('PAID','PARTIAL_REFUND','REFUNDED'))
       - (SELECT COALESCE(SUM(o.pay_amount), 0) FROM `order` o
           WHERE o.paid_at IS NOT NULL), 2) AS `差额`
FROM (SELECT 1 AS x) z
HAVING `差额` <> 0;

SELECT '=== R44 支付页必须先有订单：不许"没下单就点了去支付" ===' AS red_line;
-- M23 把 pay_click 接进漏斗第 ⑤ 格。漏斗能成立的前提是"每一级都包含前一级"：
-- 点了去支付却从来没有下单事件，说明两种可能，都该红：
--   ① 前端把 pay_click 报在了下单之前（顺序反了，漏斗会凭空多出人）；
--   ② 下单事件丢了（R10 的另一种形态：那一段会话是断的）。
-- 判据：任何会话不允许出现 has_pay_click 而 has_order 为假。
SELECT f.session_id AS `会话`, f.first_source AS `来源`,
       f.has_order AS `有下单`, f.has_pay_click AS `有去支付`, f.has_paid AS `有支付`
FROM v_funnel_session f
WHERE f.has_pay_click AND NOT f.has_order;

SELECT '=== R45 支付页三结局必须闭合：成功 + 通道失败 + 真放弃 = 到达 ===' AS red_line;
-- M24 的判据。B28 把"未支付"拆成两格之后，多了一个新的失败模式：
-- 某条会话有 pay_click，但既没有 pay_success 也没有 pay_fail_click —— 它落在"真放弃"格里，
-- 看上去很正常，其实可能只是**失败事件没写**（前端 catch 吞了、或通道超时没回写）。
-- 单看 SQL 分不出来，所以这条断言换一个角度：**失败事件必须挂在有 pay_click 的会话上**，
-- 顺序不能反（没人能"没点就去支付"然后失败）。
SELECT f.session_id AS `会话`, f.first_source AS `来源`,
       f.has_pay_click AS `有去支付`, f.has_pay_fail AS `有通道失败`, f.has_paid AS `有支付`
FROM v_funnel_session f
WHERE f.has_pay_fail AND NOT f.has_pay_click;

SELECT '=== R46 快照不许带着坏漏斗进历史：同一行内六格必须单调 ===' AS red_line;
-- 快照是一旦落库就"永远对":之后你改了视图、改了判据,历史行不会自己变。
-- 所以最该在写入这一刻守住的是**它自洽**——六格必须逐级不增,金额必须非负。
-- 否则半年后有人拿这条历史去画趋势,画出来的是一条不可能存在的曲线,而没人能证明它错。
SELECT s.id AS `快照ID`, DATE_FORMAT(s.snap_at, '%m-%d %H:%i') AS `时点`,
       s.f_a, s.f_b, s.f_c, s.f_d, s.f_e, s.f_f, s.gmv
FROM board_snapshot s
WHERE NOT (s.f_a >= s.f_b AND s.f_b >= s.f_c AND s.f_c >= s.f_d
           AND s.f_d >= s.f_e AND s.f_e >= s.f_f)
   OR s.gmv < 0 OR s.real_gmv < 0 OR s.unknown_gmv < 0;

SELECT '=== R47 会话必须会过期：同一会话的事件跨度不得超过 31 分钟 ===' AS red_line;
-- M25。这条看着像"数据质量"，其实守的是**会话的定义**本身：
-- 前端原来是 localStorage 生成一次永不更换，同一个人跨天跨周的行为全在一个 session 里，
-- 于是 B11 每一格都长期偏小、"新客/老客"分不开、归因只在第一次生效。
-- 上限 31 分钟 = 30 分钟滑窗 + 1 分钟余量（前端按 Date.now() 判，边界会有几十秒抖动）。
-- ⚠ 上线后旧库里那些"永不换会话"的历史会红——那不是回归，是历史真的不合规。
--   只有两种处理：重建基线库，或给一个显式的豁免期。**不要改判据。**
SELECT e.session_id AS `会话`,
       MIN(f.first_source) AS `来源`,
       DATE_FORMAT(MIN(e.ts), '%m-%d %H:%i') AS `首个事件`,
       ROUND(TIMESTAMPDIFF(SECOND, MIN(e.ts), MAX(e.ts)) / 60, 1) AS `跨度(分钟)`,
       COUNT(*) AS `事件数`
FROM event_log e
JOIN v_funnel_session f ON f.session_id = e.session_id
GROUP BY e.session_id
HAVING TIMESTAMPDIFF(SECOND, MIN(e.ts), MAX(e.ts)) > 31 * 60;

SELECT '=== B31 库存守恒：每个 SKU 的流水应该正好解释它的当前值 ===' AS dashboard;
-- M26。这是全项目最后一条"有独立来源"的守恒式。
-- 之前只有 sku.stock 一个当前值，所谓"期初−已售+回补"只能拿同一批数据自己减，
-- 写出来必然恒真（和 M11 的 B14 一个病）。有了 stock_flow，"期初"是 seed 那一刻的快照，
-- 后面每一件事都是一行，于是这条等式第一次真的有判别力。
SELECT s.id                                                        AS `SKU`,
       COALESCE(SUM(CASE WHEN f.biz_type='IN'     THEN f.qty END), 0) AS `期初`,
       COALESCE(SUM(CASE WHEN f.biz_type='SOLD'   THEN f.qty END), 0) AS `已售`,
       COALESCE(SUM(CASE WHEN f.biz_type='BACK'   THEN f.qty END), 0) AS `退货回补`,
       COALESCE(SUM(CASE WHEN f.biz_type='CANCEL' THEN f.qty END), 0) AS `取消释放`,
       s.stock                                                     AS `当前库存`,
       s.stock - COALESCE(SUM(f.delta), 0)                          AS `差额(应为0)`
FROM sku s
LEFT JOIN stock_flow f ON f.sku_id = s.id
GROUP BY s.id, s.stock
ORDER BY ABS(s.stock - COALESCE(SUM(f.delta), 0)) DESC, s.id;

SELECT '=== R48 库存流水必须能解释当前库存：SUM(delta) = sku.stock（差 0）===' AS red_line;
-- 判据故意写得极短：只要 delta 带符号，"加减抵消"这件事 SQL 自己会做。
-- 红了的两种可能：
--   ① 有人绕过了 _flow 直接 UPDATE sku.stock（包括手工 SQL、临时脚本、忘了改的旧代码）
--   ② 期初快照丢了（20-stock-flow.sql 没跑，或老库从没做过那次迁移）
-- 两种都必须人工看一眼，不能自动修 —— 因为"库存对不上"背后往往是一次真实的超卖或漏记。
SELECT s.id AS `SKU`, s.stock AS `当前库存`,
       COALESCE(SUM(f.delta), 0) AS `流水净额`,
       s.stock - COALESCE(SUM(f.delta), 0) AS `差额`
FROM sku s
LEFT JOIN stock_flow f ON f.sku_id = s.id
GROUP BY s.id, s.stock
HAVING s.stock <> COALESCE(SUM(f.delta), 0);
