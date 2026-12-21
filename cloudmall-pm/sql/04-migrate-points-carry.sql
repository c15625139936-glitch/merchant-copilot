-- ============================================================
-- cloudmall-pm / sql/04-migrate-points-carry.sql
-- 只为「已经建好库、里面有真实订单」的环境用：加一列，不动数据。
-- 新装库不需要跑这个（01-schema.sql 里已带 points_carry）。
--
-- 用法（在 cloudmall-pm 目录下）：
--   mysql -uroot cloudmall --force < sql/04-migrate-points-carry.sql
--
-- 报 ERROR 1060 (Duplicate column name) 说明已经加过了，可以忽略。
-- ============================================================

-- 修 BUG-111：积分按单取整会把每单的小数尾数永久丢掉。
-- 加一列存「不足 1 分的余额」，下次确认收货时累加，凑够 1 分再发。
ALTER TABLE `member`
  ADD COLUMN points_carry DECIMAL(10,2) NOT NULL DEFAULT 0.00
  COMMENT '积分不足 1 分的余额结转（修 BUG-111：按单截断会累计少发）'
  AFTER points;

-- 回填：老数据没有结转余额，一律从 0 开始（历史的差额不追溯发，见 docs/07 的取舍说明）
UPDATE `member` SET points_carry = 0.00 WHERE points_carry IS NULL;

-- 验证：应看到 points_carry 这一列
SHOW COLUMNS FROM `member` LIKE 'points_carry';