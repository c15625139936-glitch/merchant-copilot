-- ============================================================
-- cloudmall-pm / sql/02-seed.sql
-- 演示数据：3 个可营业商家（1 自营 + 2 入驻）+ 1 个待审核商家
-- 9 个商品 / 9 个 SKU / 5 个促销 / 1 张券 / 3 个会员
-- 促销时间用相对日期，任何一天跑都有效
-- ============================================================
USE cloudmall;

SET FOREIGN_KEY_CHECKS = 0;
TRUNCATE TABLE merchant; TRUNCATE TABLE shop; TRUNCATE TABLE page_schema;
TRUNCATE TABLE product; TRUNCATE TABLE sku; TRUNCATE TABLE cart_item;
TRUNCATE TABLE promotion; TRUNCATE TABLE coupon_template; TRUNCATE TABLE user_coupon;
TRUNCATE TABLE `member`; TRUNCATE TABLE points_log;
SET FOREIGN_KEY_CHECKS = 1;

-- ---------- 商家：四项资质齐全才 PASS ----------
INSERT INTO merchant (id,name,type,audit_status,license_no,category_qual,brand_qual,legal_person_id,commission_rate,wx_sub_mchid) VALUES
(1,'云mall自营旗舰店','SELF','PASS','91440300MA5F000001','全类目','自有品牌','4403**********0011',0.0000,'1900000001'),
(2,'山野茶铺','THIRD','PASS','91330100MA2B000002','食品经营许可','品牌授权书A-102','3301**********0022',0.0500,'1900000002'),
(3,'极简家居','THIRD','PASS','91310115MA1K000003','家居用品','品牌授权书B-207','3101**********0033',0.0500,'1900000003'),
(4,'未过审小店','THIRD','AUDITING','91320500MA1M000004',NULL,NULL,NULL,0.0500,NULL);

-- ---------- 店铺 ----------
INSERT INTO shop (id,merchant_id,name,freight_json,service_phone) VALUES
(1,1,'云mall自营旗舰店','{"mode":"BY_AMOUNT","free_over":99,"fee":8}','400-000-0001'),
(2,2,'山野茶铺','{"mode":"FLAT","free_over":0,"fee":6}','400-000-0002'),
(3,3,'极简家居','{"mode":"BY_AMOUNT","free_over":299,"fee":15}','400-000-0003');

-- ---------- 装修页：组件树就是 JSON，不建组件表 ----------
INSERT INTO page_schema (id,shop_id,name,scene,components,status) VALUES
(1,NULL,'平台首页 v3','HOME',
 '[{"type":"searchBar","placeholder":"搜商品"},{"type":"banner","img":"b1.jpg","link":"activity:1"},{"type":"navGrid","items":["新品","秒杀","积分商城","领券"]},{"type":"goodsGrid","skuIds":[4,5,7,9],"cols":2},{"type":"couponBar","templateId":1}]',
 'PUBLISHED'),
(2,1,'自营店铺首页 v1','HOME',
 '[{"type":"shopHeader","name":"云mall自营旗舰店"},{"type":"fullReduceBar","promotionId":1},{"type":"goodsGrid","skuIds":[1,2,3],"cols":3}]',
 'PUBLISHED');

-- ---------- 商品 ----------
INSERT INTO product (id,merchant_id,shop_id,title,category_id,tags,limit_per_user,status) VALUES
(1,1,1,'云mall 定制帆布包',101,'["新品","包邮"]',5,'ON_SALE'),
(2,1,1,'联名陶瓷马克杯',101,'["热销"]',NULL,'ON_SALE'),
(3,1,1,'办公桌面收纳套装',102,'["组合装"]',3,'ON_SALE'),
(4,2,2,'明前龙井 250g',201,'["春茶","礼盒"]',NULL,'ON_SALE'),
(5,2,2,'2019 老白茶饼',201,'["陈茶"]',2,'ON_SALE'),
(6,2,2,'青瓷茶具礼盒',202,'["礼盒"]',NULL,'ON_SALE'),
(7,3,3,'水洗亚麻四件套',301,'["秒杀"]',1,'ON_SALE'),
(8,3,3,'雪松香薰蜡烛',302,'["新品"]',NULL,'ON_SALE'),
(9,3,3,'白蜡木边几',303,'["大件"]',NULL,'ON_SALE');

-- ---------- SKU ----------
INSERT INTO sku (id,product_id,spec,price,stock,sku_code) VALUES
(1,1,'{"颜色":"米白"}',79.00,200,'SKU-FB-01'),
(2,1,'{"颜色":"墨绿"}',79.00,120,'SKU-FB-02'),
(3,2,'{"容量":"350ml"}',49.00,150,'SKU-MG-01'),
(4,3,'{"套装":"三件套"}',159.00,80,'SKU-OR-01'),
(5,4,'{"规格":"250g"}',168.00,100,'SKU-TE-01'),
(6,5,'{"规格":"357g"}',228.00,60,'SKU-TE-02'),
(7,6,'{"套装":"一壶四杯"}',99.00,120,'SKU-TE-03'),
(8,7,'{"尺寸":"1.8m"}',399.00,40,'SKU-HM-01'),
(9,8,'{"香型":"雪松"}',89.00,200,'SKU-HM-02'),
(10,9,'{"尺寸":"60cm"}',599.00,25,'SKU-HM-03');

-- ---------- 促销：5 条，故意做成「同组互斥 + 跨组叠加」的典型局面 ----------
INSERT INTO promotion (id,merchant_id,type,name,rule_json,scope_json,start_at,end_at,priority,exclusive_group,stackable,status) VALUES
(1,1,'FULL_REDUCE','自营店满 199 减 30','{"threshold":199,"reduce":30}','{"scope":"SHOP"}',DATE_SUB(NOW(),INTERVAL 7 DAY),DATE_ADD(NOW(),INTERVAL 30 DAY),100,'ORDER',1,'ONLINE'),
(2,2,'FULL_DISCOUNT','茶铺全场 9 折','{"rate":0.90}','{"scope":"SHOP"}',DATE_SUB(NOW(),INTERVAL 7 DAY),DATE_ADD(NOW(),INTERVAL 30 DAY),200,'ORDER',1,'ONLINE'),
(3,3,'FLASH_SALE','四件套限时秒杀 299','{"flashPrice":299.00}','{"skuIds":[8]}',DATE_SUB(NOW(),INTERVAL 1 DAY),DATE_ADD(NOW(),INTERVAL 3 DAY),300,'ITEM',0,'ONLINE'),
(4,NULL,'FULL_REDUCE','平台满 500 减 80（平台补贴）','{"threshold":500,"reduce":80}','{"scope":"PLATFORM"}',DATE_SUB(NOW(),INTERVAL 7 DAY),DATE_ADD(NOW(),INTERVAL 30 DAY),50,'ORDER',1,'ONLINE'),
(5,NULL,'POINTS_DEDUCT','100 积分抵 1 元','{"pointsPerYuan":100}','{"scope":"PLATFORM"}',DATE_SUB(NOW(),INTERVAL 30 DAY),DATE_ADD(NOW(),INTERVAL 300 DAY),10,'NONE',1,'ONLINE');

-- ---------- 券 ----------
INSERT INTO coupon_template (id,promotion_id,name,amount,threshold,total,issued,per_user,valid_days) VALUES
(1,NULL,'新人满 100 减 15',15.00,100.00,1000,0,1,30);

-- ---------- 会员 ----------
INSERT INTO `member` (id,nickname,phone,level,points,tags,source) VALUES
(1,'林小满','138****0001',3,1200,'["高价值","复购"]','MINIAPP'),
(2,'周小舟','139****0002',1,300,'["新客"]','MINIAPP'),
(3,'陈默','137****0003',5,5000,'["高价值","大件偏好"]','APP');

INSERT INTO points_log (member_id,change_val,balance,biz_type,biz_no) VALUES
(1,1200,1200,'ADMIN',NULL),
(2,300,300,'ADMIN',NULL),
(3,5000,5000,'ADMIN',NULL);

-- ---------- 给会员 1 发一张券（演示用） ----------
INSERT INTO user_coupon (member_id,template_id,status,expire_at)
VALUES (1,1,'UNUSED',DATE_ADD(NOW(),INTERVAL 30 DAY));
UPDATE coupon_template SET issued = 1 WHERE id = 1;

SELECT '--- seed 完成 ---' AS stage,
  (SELECT COUNT(*) FROM merchant) AS 商家,
  (SELECT COUNT(*) FROM product)  AS 商品,
  (SELECT COUNT(*) FROM sku)      AS SKU,
  (SELECT COUNT(*) FROM promotion) AS 促销,
  (SELECT COUNT(*) FROM `member`) AS 会员;