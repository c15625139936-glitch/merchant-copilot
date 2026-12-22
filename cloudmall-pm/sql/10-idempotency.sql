-- ============================================================
-- M12 · 幂等表（前端"连点两次"的唯一防线）
--
-- 为什么幂等要靠"表"而不是"前端禁用按钮"：
--   前端禁用挡得住手抖，挡不住重试、超时重发、双端并发。
--   真正可靠的幂等 = 客户端带一个 request_id + 服务端用唯一索引做一次 CAS。
--
-- 为什么单开一张表而不是改 `order`：
--   order 是交易单据，request 是"请求凭证"，生命周期不同（凭证要能查很久，
--   甚至要能回答"这个请求当时返回了什么"）。混在一张表里会让 order 承担两种语义。
-- ============================================================

CREATE TABLE IF NOT EXISTS order_request (
  request_id    VARCHAR(64) NOT NULL COMMENT '客户端生成的请求ID（uuid），一次提交一个',
  pay_no        VARCHAR(32) NOT NULL COMMENT '本次请求产生的支付单号',
  response_json JSON        NOT NULL COMMENT '当时的完整响应，重放时原样返回',
  created_at    DATETIME    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (request_id),
  KEY idx_pay (pay_no)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='下单请求幂等凭证（只追加，不可改）';