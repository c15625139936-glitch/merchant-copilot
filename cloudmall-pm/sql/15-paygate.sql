-- ============================================================
-- M16 下半场 · 支付协议仿真：回调报文必须"验过才入账"
--
-- 真做不了的部分：没有商户号，发不出真请求。能真做的部分：
--   待签名串怎么拼 → HMAC 签名 → 验签 → 时间窗 → 金额核对 → 幂等入账
-- 这五步就是支付对接 80% 的坑。
--
-- 一条最容易搞反的认知：
--   签名只证明"这条报文是渠道发的"，**不证明报文里的金额是对的**。
--   所以验签通过之后，必须再拿金额和本地支付单比一次（R27 盯的就是这一步）。
-- ============================================================

CREATE TABLE IF NOT EXISTS pay_notify (
  id                BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  notify_no         VARCHAR(40) NOT NULL COMMENT '渠道侧报文号（重复通知会同号）',
  channel_trade_no  VARCHAR(64) NOT NULL COMMENT '渠道交易号',
  pay_no            VARCHAR(32) NOT NULL COMMENT '我方支付单号（这是幂等的真正锚点）',
  amount            DECIMAL(10,2) NOT NULL COMMENT '报文里的金额',
  sign              VARCHAR(128) NOT NULL,
  nonce             VARCHAR(32) DEFAULT NULL,
  notify_ts         DATETIME NOT NULL COMMENT '报文时间戳（用于时间窗判断）',
  received_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  verify_result     ENUM('OK','BAD_SIGN','EXPIRED','AMOUNT_MISMATCH','DUPLICATE')
                    NOT NULL COMMENT '只有 OK 才允许入账',
  handled           TINYINT(1) NOT NULL DEFAULT 0 COMMENT '1=已入账（改了订单状态）',
  note              VARCHAR(160) DEFAULT NULL,
  KEY idx_pay (pay_no),
  KEY idx_notify_no (notify_no),
  KEY idx_result (verify_result)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='支付回调报文（收到就留痕，不论验没验过）';