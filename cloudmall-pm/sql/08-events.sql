-- ============================================================
-- 11. 埋点事件表（M11）
-- 一条事件 = 一次"用户干了什么"的不可变记录。
-- 设计要点见 docs/11-埋点与漏斗.md，三个决定口径的列：
--   session_id  会话，UV/漏斗/跳出率的分母都靠它
--   biz_no      业务单号（订单号/支付单号），让埋点能和交易表勾稽
--   event_no    幂等键，客户端上报重复不能算两次
-- ============================================================

CREATE TABLE IF NOT EXISTS event_log (
  id          BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  event_no    VARCHAR(40) NOT NULL COMMENT '幂等键：同一次上报只入一条',
  session_id  VARCHAR(40) NOT NULL COMMENT '会话ID，前端生成，30 分钟过期',
  member_id   INT UNSIGNED DEFAULT NULL COMMENT '未登录为空',
  event_type  ENUM('page_view','item_view','add_cart','checkout','order_submit','pay_success','pay_fail','refund_apply')
              NOT NULL,
  page        VARCHAR(32) DEFAULT NULL COMMENT 'list/detail/cart/order/pay',
  sku_id      INT UNSIGNED DEFAULT NULL,
  biz_no      VARCHAR(32) DEFAULT NULL COMMENT '订单号或支付单号，用于和交易表勾稽',
  source      VARCHAR(32) DEFAULT NULL COMMENT 'direct/search/share/cps_x，归因用',
  device      ENUM('pc','mobile','miniapp') NOT NULL DEFAULT 'pc',
  ts          DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  props       JSON DEFAULT NULL,
  UNIQUE KEY uk_event_no (event_no),
  KEY idx_sess (session_id, ts),
  KEY idx_member (member_id, ts),
  KEY idx_type (event_type, ts),
  KEY idx_biz (biz_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='埋点事件（不可变，只追加）';