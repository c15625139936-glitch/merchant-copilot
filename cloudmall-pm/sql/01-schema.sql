-- ============================================================
-- cloudmall-pm / sql/01-schema.sql
-- 云Mall 对标商城 · 数据结构
-- 设计原则：一套表同时承载「品牌电商(B2C)」与「平台电商(B2B2C)」
--   差异只有三个开关：merchant.type / order.split_type / payment_order 与 order 的 1:N
-- MySQL 8.4 · InnoDB · utf8mb4
-- ============================================================

CREATE DATABASE IF NOT EXISTS cloudmall
  DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;
USE cloudmall;

DROP TABLE IF EXISTS stock_flow, board_snapshot, invoice_request, points_log, fund_flow, settlement,
  after_sale, shipment, order_status_log, order_item, `order`, payment_order,
  user_coupon, coupon_template, promotion, cart_item, sku, product,
  page_schema, shop, merchant, `member`;

-- ------------------------------------------------------------
-- 1. 商家（对应课件「招商入驻」：工商信息 + 类目资质 + 品牌资质 + 法人身份）
-- ------------------------------------------------------------
CREATE TABLE merchant (
  id              INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  name            VARCHAR(64)  NOT NULL,
  type            ENUM('SELF','THIRD') NOT NULL DEFAULT 'THIRD'
                  COMMENT 'SELF=自营 THIRD=入驻商家',
  audit_status    ENUM('NONE','AUDITING','PASS','REJECT') NOT NULL DEFAULT 'NONE'
                  COMMENT '入驻审核状态，四项资质齐全才可 PASS',
  license_no      VARCHAR(32)  DEFAULT NULL COMMENT '营业执照号',
  category_qual   VARCHAR(128) DEFAULT NULL COMMENT '经营类目资质',
  brand_qual      VARCHAR(128) DEFAULT NULL COMMENT '品牌授权资质',
  legal_person_id VARCHAR(32)  DEFAULT NULL COMMENT '法人身份信息（脱敏存储）',
  commission_rate DECIMAL(5,4) NOT NULL DEFAULT 0.0000 COMMENT '平台抽佣比例，自营为 0',
  wx_sub_mchid    VARCHAR(32)  DEFAULT NULL COMMENT '收付通二级商户号',
  status          ENUM('OPEN','FROZEN','CLOSED') NOT NULL DEFAULT 'OPEN',
  created_at      DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_type (type)
) COMMENT='商家/入驻主体';

-- ------------------------------------------------------------
-- 2. 店铺
-- ------------------------------------------------------------
CREATE TABLE shop (
  id              INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  merchant_id     INT UNSIGNED NOT NULL,
  name            VARCHAR(64)  NOT NULL,
  home_page_id    INT UNSIGNED DEFAULT NULL COMMENT '店铺首页装修方案',
  freight_json    JSON         DEFAULT NULL COMMENT '运费模板：{"mode":"BY_AMOUNT","free_over":99,"fee":8}',
  service_phone   VARCHAR(32)  DEFAULT NULL,
  status          ENUM('OPEN','CLOSED') NOT NULL DEFAULT 'OPEN',
  created_at      DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_merchant (merchant_id)
) COMMENT='店铺';

-- ------------------------------------------------------------
-- 3. 装修页（对应课件「20 余种装修组件」：组件树存 JSON，不建组件表）
-- ------------------------------------------------------------
CREATE TABLE page_schema (
  id          INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  shop_id     INT UNSIGNED DEFAULT NULL COMMENT 'NULL=平台首页，多商家共用',
  name        VARCHAR(64)  NOT NULL,
  scene       ENUM('HOME','ACTIVITY','CATEGORY','MINE') NOT NULL DEFAULT 'HOME',
  components  JSON         NOT NULL COMMENT '[{"type":"banner","id":"b1"},{"type":"goodsGrid","skuIds":[1,2]}]',
  version     INT UNSIGNED NOT NULL DEFAULT 1,
  status      ENUM('DRAFT','PUBLISHED','OFFLINE') NOT NULL DEFAULT 'DRAFT',
  updated_at  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  KEY idx_shop_scene (shop_id, scene)
) COMMENT='装修页：组件树用 JSON，版本化发布';

-- ------------------------------------------------------------
-- 4. 商品 / 5. SKU
-- ------------------------------------------------------------
CREATE TABLE product (
  id            INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  merchant_id   INT UNSIGNED NOT NULL,
  shop_id       INT UNSIGNED NOT NULL,
  title         VARCHAR(128) NOT NULL,
  category_id   INT UNSIGNED NOT NULL DEFAULT 0,
  tags          JSON         DEFAULT NULL COMMENT '["新品","包邮"]',
  limit_per_user INT UNSIGNED DEFAULT NULL COMMENT '限购件数，NULL=不限',
  forbid_buy    TINYINT(1)   NOT NULL DEFAULT 0 COMMENT '禁购开关',
  status        ENUM('DRAFT','ON_SALE','OFF_SALE') NOT NULL DEFAULT 'DRAFT',
  created_at    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_shop_status (shop_id, status),
  KEY idx_merchant (merchant_id)
) COMMENT='商品 SPU';

CREATE TABLE sku (
  id          INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  product_id  INT UNSIGNED NOT NULL,
  spec        JSON         DEFAULT NULL COMMENT '{"颜色":"原色","规格":"250g"}',
  price       DECIMAL(10,2) NOT NULL,
  stock       INT          NOT NULL DEFAULT 0 COMMENT '可售库存',
  locked_stock INT         NOT NULL DEFAULT 0 COMMENT '下单未支付占用',
  sku_code    VARCHAR(32)  NOT NULL,
  UNIQUE KEY uk_sku_code (sku_code),
  KEY idx_product (product_id),
  CONSTRAINT ck_stock CHECK (stock >= 0 AND locked_stock >= 0)
) COMMENT='SKU：库存扣减的最小单位';

-- ------------------------------------------------------------
-- 6. 购物车
-- ------------------------------------------------------------
CREATE TABLE cart_item (
  id         INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  member_id  INT UNSIGNED NOT NULL,
  sku_id     INT UNSIGNED NOT NULL,
  qty        INT UNSIGNED NOT NULL,
  selected   TINYINT(1) NOT NULL DEFAULT 1,
  added_at   DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_member_sku (member_id, sku_id)
) COMMENT='购物车';

-- ------------------------------------------------------------
-- 7. 促销活动（6 类 + 券 + 积分，规则存 JSON，判定逻辑在 scripts/promo_engine.py）
-- ------------------------------------------------------------
CREATE TABLE promotion (
  id              INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  merchant_id     INT UNSIGNED DEFAULT NULL COMMENT 'NULL=平台级活动',
  type            ENUM('FULL_REDUCE','FULL_DISCOUNT','FLASH_SALE','GROUP_BUY','POINTS_DEDUCT','PRE_SALE') NOT NULL,
  name            VARCHAR(64) NOT NULL,
  rule_json       JSON NOT NULL COMMENT '{"threshold":199,"reduce":30} 或 {"rate":0.90}',
  scope_json      JSON DEFAULT NULL COMMENT '{"skuIds":[...]} NULL=全店',
  start_at        DATETIME NOT NULL,
  end_at          DATETIME NOT NULL,
  priority        INT NOT NULL DEFAULT 100 COMMENT '数值越大越先算',
  exclusive_group VARCHAR(16) NOT NULL DEFAULT 'NONE'
                  COMMENT '同组互斥：ITEM/ORDER/TICKET，NONE=不参与互斥',
  stackable       TINYINT(1) NOT NULL DEFAULT 0 COMMENT '1=可与其他组叠加',
  status          ENUM('DRAFT','ONLINE','OFFLINE') NOT NULL DEFAULT 'DRAFT',
  KEY idx_time (start_at, end_at),
  KEY idx_type (type)
) COMMENT='促销活动';

CREATE TABLE coupon_template (
  id            INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  promotion_id  INT UNSIGNED DEFAULT NULL,
  name          VARCHAR(64) NOT NULL,
  amount        DECIMAL(10,2) NOT NULL COMMENT '面额',
  threshold     DECIMAL(10,2) NOT NULL DEFAULT 0 COMMENT '满减门槛',
  total         INT UNSIGNED NOT NULL DEFAULT 0,
  issued        INT UNSIGNED NOT NULL DEFAULT 0,
  per_user      INT UNSIGNED NOT NULL DEFAULT 1,
  valid_days    INT UNSIGNED NOT NULL DEFAULT 7
) COMMENT='券模板';

CREATE TABLE user_coupon (
  id         INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  member_id  INT UNSIGNED NOT NULL,
  template_id INT UNSIGNED NOT NULL,
  status     ENUM('UNUSED','USED','EXPIRED') NOT NULL DEFAULT 'UNUSED',
  used_order_id INT UNSIGNED DEFAULT NULL,
  expire_at  DATETIME NOT NULL,
  KEY idx_member_status (member_id, status)
) COMMENT='用户券';

-- ------------------------------------------------------------
-- 8. 支付单（合单支付的载体：一笔支付 → N 个商家订单）
-- ------------------------------------------------------------
CREATE TABLE payment_order (
  id             INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  pay_no         VARCHAR(32) NOT NULL,
  member_id      INT UNSIGNED NOT NULL,
  session_id     VARCHAR(64)  DEFAULT NULL
                 COMMENT 'M21：这张单从哪个浏览会话产生。NULL=后端链路下单（无前端埋点），
                          不是"忘了填"——B26 按它把钱分成 CLIENT / BIZ_FALLBACK 两堆',
  total_amount   DECIMAL(10,2) NOT NULL COMMENT '本次支付总金额 = 各子订单 pay_amount 之和',
  status         ENUM('INIT','PAID','CLOSED','REFUNDED','PARTIAL_REFUND') NOT NULL DEFAULT 'INIT',
  channel        VARCHAR(16) NOT NULL DEFAULT 'WXPAY',
  wx_transaction_id VARCHAR(64) DEFAULT NULL,
  paid_at        DATETIME DEFAULT NULL,
  created_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_pay_no (pay_no),
  KEY idx_member (member_id),
  KEY idx_session (session_id)
) COMMENT='支付单：合单支付的载体';

-- ------------------------------------------------------------
-- 9. 订单（商家维度；品牌版 split_type=SINGLE，平台版=SPLIT）
-- ------------------------------------------------------------
CREATE TABLE `order` (
  id               INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  order_no         VARCHAR(32) NOT NULL,
  payment_order_id INT UNSIGNED DEFAULT NULL,
  merchant_id      INT UNSIGNED NOT NULL,
  member_id        INT UNSIGNED NOT NULL,
  split_type       ENUM('SINGLE','SPLIT') NOT NULL DEFAULT 'SINGLE'
                   COMMENT 'SINGLE=品牌版直下 SPLIT=平台版合单拆单',
  status           ENUM('PENDING_PAY','PAID','SHIPPED','COMPLETED','CANCELLED','AFTER_SALE','REFUNDED') NOT NULL DEFAULT 'PENDING_PAY',
  goods_amount     DECIMAL(10,2) NOT NULL DEFAULT 0 COMMENT '商品原价合计',
  freight_amount   DECIMAL(10,2) NOT NULL DEFAULT 0,
  promo_amount     DECIMAL(10,2) NOT NULL DEFAULT 0 COMMENT '优惠合计（含券）',
  merchant_discount DECIMAL(10,2) NOT NULL DEFAULT 0
                   COMMENT '商家承担优惠（单品+店铺级），从商家应收里扣',
  platform_discount DECIMAL(10,2) NOT NULL DEFAULT 0
                   COMMENT '平台承担优惠（平台级满减+平台券+积分），由 SUBSIDY 补给商家',
  points_amount    DECIMAL(10,2) NOT NULL DEFAULT 0 COMMENT '积分抵扣金额',
  pay_amount       DECIMAL(10,2) NOT NULL DEFAULT 0 COMMENT '实付 = goods + freight - promo - points',
  receiver_json    JSON DEFAULT NULL,
  paid_at          DATETIME DEFAULT NULL,
  shipped_at       DATETIME DEFAULT NULL,
  completed_at     DATETIME DEFAULT NULL,
  closed_at        DATETIME DEFAULT NULL,
  created_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_order_no (order_no),
  KEY idx_payment (payment_order_id),
  KEY idx_member_status (member_id, status),
  KEY idx_merchant_paid (merchant_id, paid_at)
) COMMENT='订单（商家维度）';

CREATE TABLE order_item (
  id             INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  order_id       INT UNSIGNED NOT NULL,
  sku_id         INT UNSIGNED NOT NULL,
  product_id     INT UNSIGNED NOT NULL,
  qty            INT UNSIGNED NOT NULL,
  unit_price     DECIMAL(10,2) NOT NULL,
  item_amount    DECIMAL(10,2) NOT NULL COMMENT 'unit_price * qty',
  discount_alloc DECIMAL(10,2) NOT NULL DEFAULT 0 COMMENT '订单级优惠按比例分摊到本行',
  pay_amount     DECIMAL(10,2) NOT NULL DEFAULT 0,
  promo_snapshot JSON DEFAULT NULL COMMENT '命中促销快照，退款要用',
  KEY idx_order (order_id),
  KEY idx_sku (sku_id)
) COMMENT='订单行（优惠分摊单元）';

CREATE TABLE order_status_log (
  id          BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  order_id    INT UNSIGNED NOT NULL,
  from_status VARCHAR(16) NOT NULL,
  to_status   VARCHAR(16) NOT NULL,
  operator    VARCHAR(32) NOT NULL COMMENT 'member/system/merchant_x',
  reason      VARCHAR(128) DEFAULT NULL,
  created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_order (order_id)
) COMMENT='状态流转审计（对应 UAT 缺陷「缺少已退款场景」的根治手段）';

-- ------------------------------------------------------------
-- 10. 履约 / 售后
-- ------------------------------------------------------------
CREATE TABLE shipment (
  id             INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  order_id       INT UNSIGNED NOT NULL,
  express_company VARCHAR(32) NOT NULL,
  tracking_no    VARCHAR(64) NOT NULL,
  package_no     VARCHAR(16) NOT NULL DEFAULT 'P1' COMMENT '单包裹/批量发货的包裹序号',
  shipped_at     DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_order (order_id)
) COMMENT='发货单（支持一个订单多包裹）';

CREATE TABLE after_sale (
  id            INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  after_sale_no VARCHAR(32) NOT NULL,
  order_id      INT UNSIGNED NOT NULL,
  order_item_id INT UNSIGNED DEFAULT NULL COMMENT 'NULL=整单售后',
  type          ENUM('REFUND_ONLY','RETURN_REFUND','EXCHANGE') NOT NULL,
  reason        VARCHAR(128) DEFAULT NULL,
  amount        DECIMAL(10,2) NOT NULL DEFAULT 0 COMMENT '申请退款金额，不得超过该行实付',
  status        ENUM('APPLY','AUDITING','APPROVED','REJECTED','RETURNING','REFUNDING','DONE','CLOSED') NOT NULL DEFAULT 'APPLY',
  created_at    DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  done_at       DATETIME DEFAULT NULL,
  UNIQUE KEY uk_as_no (after_sale_no),
  KEY idx_order (order_id)
) COMMENT='售后单';

-- ------------------------------------------------------------
-- 11. 资金流水（对应收付通五动作：冻结/解冻/分账/补差/账单）
-- ------------------------------------------------------------
CREATE TABLE fund_flow (
  id               BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  biz_no           VARCHAR(32) NOT NULL COMMENT '幂等键：同一 biz_no+action 只允许一条',
  order_id         INT UNSIGNED DEFAULT NULL,
  payment_order_id INT UNSIGNED DEFAULT NULL,
  merchant_id      INT UNSIGNED DEFAULT NULL,
  action           ENUM('FREEZE','UNFREEZE','COMMISSION','COMMISSION_REV','SUBSIDY','REFUND','BILL') NOT NULL
                   COMMENT 'REV 结尾 = 反向流水（冲回），不改旧流水只挂新账',
  wallet           ENUM('MERCHANT_SUB','PLATFORM','MEMBER') NOT NULL,
  direction        ENUM('IN','OUT') NOT NULL,
  amount           DECIMAL(10,2) NOT NULL,
  status           ENUM('INIT','SUCCESS','FAILED') NOT NULL DEFAULT 'SUCCESS',
  created_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY uk_biz_action (biz_no, action),
  KEY idx_order (order_id),
  KEY idx_merchant_action (merchant_id, action)
) COMMENT='资金流水：钱不落地平台方，平台只下指令';

CREATE TABLE settlement (
  id            INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  merchant_id   INT UNSIGNED NOT NULL,
  period_start  DATE NOT NULL,
  period_end    DATE NOT NULL,
  gmv           DECIMAL(12,2) NOT NULL DEFAULT 0,
  refund_amount DECIMAL(12,2) NOT NULL DEFAULT 0,
  commission    DECIMAL(12,2) NOT NULL DEFAULT 0,
  net_amount    DECIMAL(12,2) NOT NULL DEFAULT 0 COMMENT '应结 = gmv - refund - commission',
  status        ENUM('WAIT','CONFIRMED','PAID') NOT NULL DEFAULT 'WAIT',
  UNIQUE KEY uk_merchant_period (merchant_id, period_start, period_end)
) COMMENT='对账结算单';

-- ------------------------------------------------------------
-- 12. 会员 / 积分 / 开票
-- ------------------------------------------------------------
CREATE TABLE `member` (
  id            INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  nickname      VARCHAR(32) NOT NULL,
  phone         VARCHAR(20) DEFAULT NULL,
  level         TINYINT UNSIGNED NOT NULL DEFAULT 1 COMMENT '会员等级 1-5',
  points        INT NOT NULL DEFAULT 0 COMMENT '可用积分',
  points_carry  DECIMAL(10,2) NOT NULL DEFAULT 0.00
                COMMENT '积分不足 1 分的余额结转（修 BUG-111：按单截断会累计少发）',
  tags          JSON DEFAULT NULL COMMENT '["高价值","母婴"]',
  source        VARCHAR(16) NOT NULL DEFAULT 'MINIAPP',
  registered_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_level (level)
) COMMENT='会员';

CREATE TABLE points_log (
  id         BIGINT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  member_id  INT UNSIGNED NOT NULL,
  change_val INT NOT NULL COMMENT '正=获得 负=消耗',
  balance    INT NOT NULL COMMENT '变动后余额（对账用）',
  biz_type   ENUM('ORDER_REWARD','DEDUCT','REFUND_BACK','ADMIN') NOT NULL,
  biz_no     VARCHAR(32) DEFAULT NULL,
  created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_member (member_id)
) COMMENT='积分流水';

CREATE TABLE invoice_request (
  id          INT UNSIGNED PRIMARY KEY AUTO_INCREMENT,
  order_id    INT UNSIGNED NOT NULL,
  member_id   INT UNSIGNED NOT NULL,
  title_type  ENUM('PERSONAL','COMPANY') NOT NULL DEFAULT 'PERSONAL',
  title       VARCHAR(128) NOT NULL,
  tax_no      VARCHAR(32) DEFAULT NULL,
  amount      DECIMAL(10,2) NOT NULL,
  status      ENUM('APPLY','ISSUING','ISSUED','REJECTED') NOT NULL DEFAULT 'APPLY',
  created_at  DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  KEY idx_order (order_id)
) COMMENT='开票申请';