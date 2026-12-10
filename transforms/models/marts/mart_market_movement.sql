{{ config(materialized='table') }}

-- 1 dòng/mã có giá ở phiên mới nhất: lợi suất 4 khung cho dashboard
-- "chuyển động thị trường" (dashboard/app.py). Tính sẵn ở đây để dashboard chỉ
-- SELECT một bảng ~1.400 dòng — mỗi lần mở trang gần như không tốn compute
-- MotherDuck (quota free tính theo giờ compute, dùng chung với pipeline).
--
-- Khung tính theo LỊCH, không đếm phiên: phiên thiếu dữ liệu (vd. job ngày
-- 01/12/2026 không chạy) không làm trượt mốc so sánh.
--   r_1d  phiên mới nhất so với phiên liền trước có dữ liệu của chính mã
--   r_1w  so với phiên cuối cùng <= as_of - 7 ngày
--   r_1m  so với phiên cuối cùng <= as_of - 1 tháng
--   r_1q  so với phiên cuối cùng <= as_of - 3 tháng
-- Lợi suất dùng adj_close (đã điều chỉnh chia/thưởng/cổ tức).

with snap as (
    select max(trade_date) as as_of from {{ ref('fct_price_daily') }}
),

px as (
    select p.symbol, p.trade_date, p.adj_close
    from {{ ref('fct_price_daily') }} p, snap
    where p.trade_date >= snap.as_of - interval 4 month
),

last_px as (
    select p.symbol, p.trade_date, p.close, p.adj_close, p.avg_turnover_20d
    from {{ ref('fct_price_daily') }} p
    join snap on p.trade_date = snap.as_of
),

anchors as (
    select
        px.symbol,
        arg_max(px.adj_close, px.trade_date) filter (where px.trade_date < snap.as_of)                     as adj_prev,
        arg_max(px.adj_close, px.trade_date) filter (where px.trade_date <= snap.as_of - interval 7 day)   as adj_1w,
        arg_max(px.adj_close, px.trade_date) filter (where px.trade_date <= snap.as_of - interval 1 month) as adj_1m,
        arg_max(px.adj_close, px.trade_date) filter (where px.trade_date <= snap.as_of - interval 3 month) as adj_1q
    from px, snap
    group by px.symbol
)

select
    l.symbol,
    d.company_name,
    d.exchange,
    coalesce(d.industry_lv2, 'Chưa phân ngành')                 as industry_lv2,
    coalesce(d.industry_lv4, 'Chưa phân ngành')                 as industry_lv4,
    l.trade_date                                                as price_as_of,
    l.close                                                     as last_close,
    coalesce(s.market_cap_current, d.market_cap) / 1e9          as market_cap_bn,
    l.avg_turnover_20d / 1e9                                    as turnover_20d_bn,
    l.adj_close / nullif(a.adj_prev, 0) - 1                     as r_1d,
    l.adj_close / nullif(a.adj_1w, 0) - 1                       as r_1w,
    l.adj_close / nullif(a.adj_1m, 0) - 1                       as r_1m,
    l.adj_close / nullif(a.adj_1q, 0) - 1                       as r_1q,
    s.pe_current,
    s.pb_current,
    s.risk_gate,
    s.ratio_as_of
from last_px l
left join anchors a using (symbol)
left join {{ ref('dim_stock') }} d using (symbol)
left join {{ ref('mart_stock_scorecard') }} s using (symbol)
