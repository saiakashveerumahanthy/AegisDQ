with source as (

    select * from {{ source('raw', 'payments') }}

)

select
    payment_id,
    order_id,
    payment_method,
    cast(amount as decimal(12, 2)) as payment_amount,
    paid_at,
    updated_at
from source
