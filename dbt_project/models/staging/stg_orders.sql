with source as (

    select * from {{ source('raw', 'orders') }}

)

select
    order_id,
    customer_id,
    status,
    cast(amount as decimal(12, 2)) as order_amount,
    order_ts as ordered_at,
    updated_at
from source
