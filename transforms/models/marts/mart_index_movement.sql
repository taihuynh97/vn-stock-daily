{{ config(materialized='table') }}

-- 1 dòng/chỉ số (VNINDEX, VN30, HNXINDEX): lợi suất 4 khung theo lịch, cùng
-- định nghĩa với mart_market_movement để so mã/ngành với thị trường.

with snap as (
    select index_code, max(trade_date) as as_of
    from {{ ref('fct_index_daily') }}
    group by index_code
),

px as (
    select i.index_code, i.trade_date, i.close, a.as_of
    from {{ ref('fct_index_daily') }} i
    join snap a using (index_code)
    where i.trade_date >= a.as_of - interval 4 month
),

anchors as (
    select
        index_code,
        any_value(as_of)                                                                    as as_of,
        arg_max(close, trade_date) filter (where trade_date = as_of)                        as close,
        arg_max(close, trade_date) filter (where trade_date < as_of)                        as close_prev,
        arg_max(close, trade_date) filter (where trade_date <= as_of - interval 7 day)      as close_1w,
        arg_max(close, trade_date) filter (where trade_date <= as_of - interval 1 month)    as close_1m,
        arg_max(close, trade_date) filter (where trade_date <= as_of - interval 3 month)    as close_1q
    from px
    group by index_code
)

select
    index_code,
    as_of,
    close,
    close / nullif(close_prev, 0) - 1 as r_1d,
    close / nullif(close_1w, 0) - 1   as r_1w,
    close / nullif(close_1m, 0) - 1   as r_1m,
    close / nullif(close_1q, 0) - 1   as r_1q
from anchors
