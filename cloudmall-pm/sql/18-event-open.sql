-- 18-event-open.sql  M22.1
-- 起因：M22 把前端支付上报从 pay_success 改成了 pay_click，入口白名单放行了，
-- 但 event_log.event_type 还是 ENUM（不含 pay_click），MySQL 严格模式下 INSERT 报 1265，
-- 前端 fetch().catch(()=>{}) 把 500 吞了 —— 于是"合法事件"被静默丢掉：pay_click 一条都没有。
--
-- 结论：**事件类型本来就是开放集合**，每加一种事件就去 ALTER 表，是把"业务扩展"
-- 变成了"DDL 变更"；而 ENUM 的失败方式还是静默的。改成 VARCHAR(32)。

ALTER TABLE event_log
  MODIFY event_type VARCHAR(32) NOT NULL
  COMMENT '事件类型：page_view/item_view/add_cart/checkout/order_submit/pay_success/refund_apply/pay_click...';
