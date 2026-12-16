-- 02-index-fix.sql
-- 慢查询实验的索引修复。slowq_demo.py --mode both 会自动执行这三条，
-- 这里单独留一份，方便你在 DMC 里手动执行或逐条讲给别人听。

USE merchant_ops;

-- 1. 按买家查历史订单：等值列 buyer_id 在前，排序列 created_at 在后
ALTER TABLE orders  ADD INDEX idx_buyer_created (buyer_id, created_at);

-- 2. 深分页 / 按时间范围统计：created_at 单独一条
ALTER TABLE orders  ADD INDEX idx_created (created_at);

-- 3. 退款按时间段分组：原索引 (sku_id, created_at) 前导列不对，补一条时间在前的，
--    并且把 sku_id 带上，让查询成为覆盖索引（Extra: Using index）
ALTER TABLE refunds ADD INDEX idx_refunds_created (created_at, sku_id);

-- 看索引最终长什么样
SHOW INDEX FROM orders;
SHOW INDEX FROM refunds;

-- 索引不是免费的：写放大会变明显。上线前用下面两条量化代价，
-- 数字写进交付文档，别只说"加了索引变快了"。
-- SELECT * FROM sys.schema_unused_indexes;          -- 从未被用过的索引（可删）
-- SELECT * FROM sys.schema_redundant_indexes;       -- 冗余索引（可删）