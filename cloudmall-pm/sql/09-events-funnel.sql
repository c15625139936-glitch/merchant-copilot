-- ============================================================
-- M11 · 埋点看板（B10–B13）
-- 用法：python3 scripts/mall.py events
--       （等价于依次跑 08-events.sql + 本文件）
--
-- 看板 vs 断言：看板给人看趋势；断言（03-checks.sql 的 R9/R10）负责
-- "埋点有没有漏报/错报"。两者不能互相替代。
-- ============================================================

-- 先行一层"会话级视图"：把每个会话的 5 个里程碑压成 0/1 标记。
-- 好处是漏斗/转化率/归因全部可以复用，且"必须前面几级都做过"这件事
-- 变成 AND 连乘，写出来就是对的，不会漏继承约束。
CREATE OR REPLACE VIEW v_funnel_session AS
SELECT
  session_id,
  MAX(member_id IS NOT NULL)          AS is_login,
  MAX(event_type = 'page_view')       AS has_pv,
  MAX(event_type = 'item_view')       AS has_iv,
  MAX(event_type = 'add_cart')        AS has_cart,
  MAX(event_type = 'checkout')        AS has_checkout,
  MAX(event_type = 'order_submit')    AS has_order,
  MAX(event_type = 'pay_success')     AS has_paid,
  -- M18：无来源的会话不再算成 direct。COALESCE(source,'direct') 会把后端直接写的事件
  -- （S-BIZ-<pay_no>，压根没有前端）也算成"用户直接访问"，于是 direct 的转化率被
  -- 6 笔来路不明的成交抬到 23%——那个数是假的。不知道来源就叫 unknown，单独一行。
  SUBSTRING_INDEX(GROUP_CONCAT(COALESCE(source, 'unknown') ORDER BY ts, id), ',', 1) AS first_source,
  MIN(ts)                             AS started_at
FROM event_log
GROUP BY session_id;

SELECT '=== B10 流量概览：PV 是次数，UV 是会话数 ===' AS dashboard;

SELECT
  COUNT(*)                                                    AS `PV(次数)`,
  COUNT(DISTINCT session_id)                                  AS `UV(会话)`,
  COUNT(DISTINCT CASE WHEN member_id IS NOT NULL THEN session_id END) AS `登录UV`,
  ROUND(COUNT(*) / NULLIF(COUNT(DISTINCT session_id), 0), 2)  AS `人均PV`
FROM event_log
WHERE event_type = 'page_view';

SELECT '=== B10+ 跳出率：分母是"产生了落地页的会话"，不是全部会话 ===' AS dashboard;

SELECT
  COUNT(*)                                                   AS `落地会话`,
  SUM(CASE WHEN pv_cnt = 1 THEN 1 ELSE 0 END)                AS `跳出会话`,
  ROUND(100 * SUM(CASE WHEN pv_cnt = 1 THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0), 2) AS `跳出率%`
FROM (
  SELECT session_id, COUNT(*) AS pv_cnt
  FROM event_log
  WHERE event_type = 'page_view'
  GROUP BY session_id
) t;

SELECT '=== B11 漏斗：每级都是"前面全做过"的会话数（单调，绝不会后面比前面大）===' AS dashboard;

SELECT
  SUM(has_pv)                                                  AS `① 落地`,
  SUM(has_pv AND has_iv)                                       AS `② 看详情`,
  SUM(has_pv AND has_iv AND has_cart)                          AS `③ 加购`,
  SUM(has_pv AND has_iv AND has_cart AND has_order)            AS `④ 下单`,
  SUM(has_pv AND has_iv AND has_cart AND has_order AND has_paid) AS `⑤ 支付`
FROM v_funnel_session;

SELECT '=== B11+ 逐步转化率：相邻两级相除（不是每级都除首级）===' AS dashboard;

SELECT
  ROUND(100 * SUM(has_pv AND has_iv) / NULLIF(SUM(has_pv), 0), 2)                                   AS `落地→详情%`,
  ROUND(100 * SUM(has_pv AND has_iv AND has_cart) / NULLIF(SUM(has_pv AND has_iv), 0), 2)           AS `详情→加购%`,
  ROUND(100 * SUM(has_pv AND has_iv AND has_cart AND has_order)
        / NULLIF(SUM(has_pv AND has_iv AND has_cart), 0), 2)                                        AS `加购→下单%`,
  ROUND(100 * SUM(has_pv AND has_iv AND has_cart AND has_order AND has_paid)
        / NULLIF(SUM(has_pv AND has_iv AND has_cart AND has_order), 0), 2)                          AS `下单→支付%`,
  ROUND(100 * SUM(has_paid) / NULLIF(SUM(has_pv), 0), 2)                                            AS `整体转化%`
FROM v_funnel_session;

SELECT '=== B12 商品维度：详情UV vs 加购UV（曝光高、加购低 = 详情页有问题）===' AS dashboard;

SELECT
  sku_id                                                     AS `SKU`,
  COUNT(DISTINCT CASE WHEN event_type = 'item_view' THEN session_id END) AS `详情UV`,
  COUNT(DISTINCT CASE WHEN event_type = 'add_cart'  THEN session_id END) AS `加购UV`,
  ROUND(100 * COUNT(DISTINCT CASE WHEN event_type = 'add_cart' THEN session_id END)
        / NULLIF(COUNT(DISTINCT CASE WHEN event_type = 'item_view' THEN session_id END), 0), 2)
                                                             AS `加购率%`
FROM event_log
WHERE sku_id IS NOT NULL AND event_type IN ('item_view', 'add_cart')
GROUP BY sku_id
ORDER BY `详情UV` DESC
LIMIT 10;

SELECT '=== B13 渠道归因：同一会话只算一次（首次来源；unknown = 没有前端埋点的成交）===' AS dashboard;

SELECT
  first_source                         AS `来源`,
  COUNT(*)                             AS `会话数`,
  SUM(has_paid)                        AS `支付会话`,
  ROUND(100 * SUM(has_paid) / NULLIF(COUNT(*), 0), 2) AS `支付转化%`
FROM v_funnel_session
GROUP BY first_source
ORDER BY `会话数` DESC;

SELECT '=== B14 埋点可信域：多少支付会话能对上真单（看转化率前先看样本量）===' AS dashboard;

SELECT
  COUNT(DISTINCT e.session_id)                                              AS `支付会话`,
  COUNT(DISTINCT CASE WHEN p.pay_no IS NOT NULL THEN e.session_id END)      AS `其中可勾稽真单`,
  COUNT(DISTINCT CASE WHEN p.pay_no IS NULL THEN e.session_id END)         AS `无单可勾稽`,
  ROUND(100 * COUNT(DISTINCT CASE WHEN p.pay_no IS NOT NULL THEN e.session_id END)
        / NULLIF(COUNT(DISTINCT e.session_id), 0), 2)                       AS `可勾稽占比%`
FROM event_log e
LEFT JOIN payment_order p ON p.pay_no = e.biz_no AND p.paid_at IS NOT NULL
WHERE e.event_type = 'pay_success';
