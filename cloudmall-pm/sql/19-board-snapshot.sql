-- 19-board-snapshot.sql  M24
-- 看板到这一轮为止都只有"此刻"。看不到昨天、也看不到半小时前——
-- 于是"今天的支付页放弃率比昨天高了 8 个点"这种话根本说不出口。
--
-- 做法：把每次 /api/board 算出来的关键数字落一行。三个刻意的选择：
--   1) 按**分钟**去重（uk_snap），不要按"每次请求"落行 —— 否则刷十次页面就十条一样的，
--      表会长得比业务表快，而且趋势是一堆重复点。
--   2) 只存**结果**不存过程：不落 SQL、不落明细，只落 14 个已算完的数。
--      快照表一旦能反推明细，它就会被当成"第二个数据源"，然后和主库对不上。
--   3) 漏斗六格整组落下来。只落最后一格(f_f)的话，回头问"当时是下单少还是支付页漏"
--      就永远答不出来 —— 这也是 R46 要守的东西。

CREATE TABLE IF NOT EXISTS board_snapshot (
  id            INT UNSIGNED NOT NULL AUTO_INCREMENT,
  snap_at       DATETIME     NOT NULL COMMENT '数据时点（取算这一屏的 NOW()）',
  gmv           DECIMAL(12,2) NOT NULL DEFAULT 0.00 COMMENT 'B1 成交额',
  pay_cnt       INT NOT NULL DEFAULT 0 COMMENT '支付单总数（B2 分母）',
  paid_cnt      INT NOT NULL DEFAULT 0 COMMENT '已支付支付单数（B2 分子）',
  pv            INT NOT NULL DEFAULT 0,
  uv            INT NOT NULL DEFAULT 0,
  f_a           INT NOT NULL DEFAULT 0 COMMENT '① 落地',
  f_b           INT NOT NULL DEFAULT 0 COMMENT '② 看详情',
  f_c           INT NOT NULL DEFAULT 0 COMMENT '③ 加购',
  f_d           INT NOT NULL DEFAULT 0 COMMENT '④ 下单',
  f_e           INT NOT NULL DEFAULT 0 COMMENT '⑤ 去支付',
  f_f           INT NOT NULL DEFAULT 0 COMMENT '⑥ 支付',
  real_gmv      DECIMAL(12,2) NOT NULL DEFAULT 0.00 COMMENT '真实可归因 GMV（B26）',
  unknown_gmv   DECIMAL(12,2) NOT NULL DEFAULT 0.00 COMMENT '归不到渠道的成交额（B21）',
  PRIMARY KEY (id),
  UNIQUE KEY uk_snap (snap_at),
  KEY idx_at (snap_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COMMENT='看板快照：一天一张不够、一请求一张太密，按分钟落';
