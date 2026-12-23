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
  -- M23：多加一格"去支付"。pay_click 是**用户行为**（点了按钮），pay_success 是
  -- **业务结果**（钱到了）。两者之间那段才是"支付页放弃"发生的地方——
  -- 只有 5 格漏斗的时候，放弃的人根本不在漏斗里，你只看得见"下单→支付 100%"这种假象。
  MAX(event_type = 'pay_click')       AS has_pay_click,
  -- M24：同一个决策点的第三种结局。pay_click=点了、pay_fail_click=点了但通道报错、
  -- pay_success=到了。**失败不是漏斗的一级**（它不是"前进"），所以它只进 B28 的分结局，
  -- 不进 B11 的格数 —— 见 docs/28 第三节。
  MAX(event_type = 'pay_fail_click')  AS has_pay_fail,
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

SELECT '=== B11 漏斗：每级都是"前面全做过"的会话数（六格，绝不后面比前面大）===' AS dashboard;

SELECT
  SUM(has_pv)                                                  AS `① 落地`,
  SUM(has_pv AND has_iv)                                       AS `② 看详情`,
  SUM(has_pv AND has_iv AND has_cart)                          AS `③ 加购`,
  SUM(has_pv AND has_iv AND has_cart AND has_order)            AS `④ 下单`,
  SUM(has_pv AND has_iv AND has_cart AND has_order AND has_pay_click) AS `⑤ 去支付`,
  SUM(has_pv AND has_iv AND has_cart AND has_order AND has_pay_click AND has_paid) AS `⑥ 支付`
FROM v_funnel_session;

SELECT '=== B11+ 逐步转化率：相邻两级相除（不是每级都除首级）===' AS dashboard;

SELECT
  ROUND(100 * SUM(has_pv AND has_iv) / NULLIF(SUM(has_pv), 0), 2)                                   AS `落地→详情%`,
  ROUND(100 * SUM(has_pv AND has_iv AND has_cart) / NULLIF(SUM(has_pv AND has_iv), 0), 2)           AS `详情→加购%`,
  ROUND(100 * SUM(has_pv AND has_iv AND has_cart AND has_order)
        / NULLIF(SUM(has_pv AND has_iv AND has_cart), 0), 2)                                        AS `加购→下单%`,
  ROUND(100 * SUM(has_pv AND has_iv AND has_cart AND has_order AND has_pay_click)
        / NULLIF(SUM(has_pv AND has_iv AND has_cart AND has_order), 0), 2)                          AS `下单→支付页%`,
  ROUND(100 * SUM(has_pv AND has_iv AND has_cart AND has_order AND has_pay_click AND has_paid)
        / NULLIF(SUM(has_pv AND has_iv AND has_cart AND has_order AND has_pay_click), 0), 2)        AS `支付页→支付%`,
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

SELECT '=== B28 支付页三结局：到了支付页的人，成功 / 通道失败 / 真放弃 ===' AS dashboard;
-- M24：原来只有"放弃"一个 0，把"点了但渠道报错（卡住）"和"自己关掉了"混成了同一个数。
-- 这两种的处置完全相反：前者查通道（签名/超时/限额），后者优化体验（金额/方式/信任）。
-- 口径三个坑，写在这块看板自己身上：
--   1) 分母是"有 pay_click 的会话"，不是"有下单的会话"。后者数字更大更好看，但没意义。
--   2) 它只覆盖 CLIENT（浏览器）那一部分。脚本造的 8 张单压根没有 pay_click，
--      所以这里的 % **不能**拿去和 B2 的支付成功率比 —— 分母不同、读者不同。
--   3) 样本 < 30 时这行只能当"管道通了"的证据，不能当"用户行为"的结论。
--   4) 三种结局之和必须 = 到达数（R45 守）。有一条落不进任何一格的会话，就说明
--      有人既没成功也没失败也没"纯放弃"——那只可能是事件写漏了。
SELECT
  COUNT(*)                                                        AS `到达支付页会话`,
  SUM(has_pay_click AND has_paid)                                 AS `其中支付成功`,
  SUM(has_pay_click AND has_pay_fail AND NOT has_paid)            AS `通道失败`,
  SUM(has_pay_click AND NOT has_paid AND NOT has_pay_fail)        AS `真放弃`,
  ROUND(100 * SUM(has_pay_click AND NOT has_paid) / NULLIF(COUNT(*), 0), 2) AS `未支付率%`,
  CASE WHEN COUNT(*) < 30 THEN '样本不足，只看管道' ELSE '可看趋势' END AS `读法`
FROM v_funnel_session
WHERE has_pay_click;

SELECT '=== B29 快照趋势：最近 10 个数据时点，成交额自己在动吗 ===' AS dashboard;
-- 每行都是"当时算出来的数"。Δ = 与上一行（时间更早的那行）的差。
-- 第一行没有上一行，Δ 一定是 NULL —— 别把它读成 0。
SELECT DATE_FORMAT(s.snap_at, '%m-%d %H:%i')  AS `数据时点`,
       s.gmv                                  AS `成交额`,
       ROUND(s.gmv - LAG(s.gmv) OVER (ORDER BY s.snap_at), 2) AS `Δ成交额`,
       s.paid_cnt                             AS `已支付单`,
       s.f_e                                  AS `⑤去支付`,
       s.f_f                                  AS `⑥支付`,
       s.real_gmv                             AS `真实可归因`
FROM board_snapshot s
ORDER BY s.snap_at DESC
LIMIT 10;

SELECT '=== B30 同一格两个口径：会话数 ≠ 单数（别拿一个人的多次点击当多个人）===' AS dashboard;
-- 为什么需要这一块：B11 数的是**会话**。一个人在同一次访问里点三单，⑤ 也只 +1。
-- 这不是 bug，是"漏斗按人算"的定义；但如果不把单数并排摆出来，
-- 读者会以为"⑤=1 说明只有一个人来付款"，而实际上是**一个人付了三单**。
-- 注意前三格（落地/详情/加购）没有单号 —— 浏览不产生单。
-- 所以双口径只对 ④⑤⑥ 有意义，这也是"从哪一级开始才有单据"的天然分界。
SELECT
  (SELECT COUNT(*) FROM v_funnel_session WHERE has_pay_click)                     AS `⑤去支付·会话`,
  (SELECT COUNT(DISTINCT biz_no) FROM event_log
    WHERE event_type = 'pay_click' AND biz_no IS NOT NULL)                         AS `⑤去支付·单`,
  (SELECT COUNT(*) FROM v_funnel_session WHERE has_pay_click AND has_paid)        AS `⑥支付·会话`,
  (SELECT COUNT(DISTINCT biz_no) FROM event_log
    WHERE event_type = 'pay_success' AND biz_no IS NOT NULL)                       AS `⑥支付·单`;
