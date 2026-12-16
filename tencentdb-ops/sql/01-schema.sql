-- 01-schema.sql
-- 掌柜台 · 经营库上云：建库建表（MySQL 8.0，utf8mb4）
-- 故意留了 4 处索引缺口，慢查询实验要用；修复脚本在 02-index-fix.sql

CREATE DATABASE IF NOT EXISTS merchant_ops
  DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE merchant_ops;

DROP TABLE IF EXISTS order_items;
DROP TABLE IF EXISTS refunds;
DROP TABLE IF EXISTS orders;
DROP TABLE IF EXISTS traffic_daily;
DROP TABLE IF EXISTS skus;
DROP TABLE IF EXISTS shops;

-- 店铺：20 家产业带工厂店
CREATE TABLE shops (
  shop_id     INT UNSIGNED NOT NULL,
  shop_name   VARCHAR(64)  NOT NULL,
  region      VARCHAR(32)  NOT NULL,
  category    VARCHAR(32)  NOT NULL,
  open_date   DATE         NOT NULL,
  PRIMARY KEY (shop_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='店铺主数据';

-- SKU：商品
CREATE TABLE skus (
  sku_id      VARCHAR(16)  NOT NULL,
  shop_id     INT UNSIGNED NOT NULL,
  title       VARCHAR(255) NOT NULL,
  category    VARCHAR(32)  NOT NULL,
  price_cents INT UNSIGNED NOT NULL,
  cost_cents  INT UNSIGNED NOT NULL,
  stock       INT          NOT NULL DEFAULT 0,
  created_at  DATETIME     NOT NULL,
  PRIMARY KEY (sku_id),
  KEY idx_shop (shop_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='商品主数据';

-- 订单头
CREATE TABLE orders (
  order_id         BIGINT UNSIGNED NOT NULL,
  shop_id          INT UNSIGNED    NOT NULL,
  buyer_id         INT UNSIGNED    NOT NULL,
  status           TINYINT         NOT NULL COMMENT '1待付 2已付 3已发 4完成 5取消',
  pay_amount_cents BIGINT          NOT NULL DEFAULT 0,
  created_at       DATETIME        NOT NULL,
  paid_at          DATETIME        NULL,
  PRIMARY KEY (order_id),
  KEY idx_shop_created (shop_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='订单头';

-- 订单明细
CREATE TABLE order_items (
  item_id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  order_id         BIGINT UNSIGNED NOT NULL,
  sku_id           VARCHAR(16)     NOT NULL,
  qty              SMALLINT        NOT NULL DEFAULT 1,
  unit_price_cents INT UNSIGNED    NOT NULL,
  PRIMARY KEY (item_id),
  KEY idx_order (order_id),
  KEY idx_sku (sku_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='订单明细';

-- 退款
CREATE TABLE refunds (
  refund_id    BIGINT UNSIGNED NOT NULL,
  order_id     BIGINT UNSIGNED NOT NULL,
  sku_id       VARCHAR(16)     NOT NULL,
  reason_code  TINYINT         NOT NULL COMMENT '1质量 2物流 3描述不符 4价格 5服务',
  amount_cents BIGINT          NOT NULL,
  created_at   DATETIME        NOT NULL,
  PRIMARY KEY (refund_id),
  KEY idx_sku_created (sku_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='退款';

-- 流量日表（埋点汇总，宽表）
CREATE TABLE traffic_daily (
  stat_date DATE         NOT NULL,
  shop_id   INT UNSIGNED NOT NULL,
  sku_id    VARCHAR(16)  NOT NULL,
  uv        INT          NOT NULL DEFAULT 0,
  pv        INT          NOT NULL DEFAULT 0,
  add_cart  INT          NOT NULL DEFAULT 0,
  gmv_cents BIGINT       NOT NULL DEFAULT 0,
  PRIMARY KEY (stat_date, shop_id, sku_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='流量日表';

-- 校验：六张表都在、都没有数据
SELECT table_name, table_rows
FROM information_schema.tables
WHERE table_schema = 'merchant_ops'
ORDER BY table_name;