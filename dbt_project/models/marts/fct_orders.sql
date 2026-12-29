with payments as (

    select
        order_id,
        sum(payment_amount) as paid_amount,
        count(*) as payment_count
    from {{ ref('stg_payments') }}
    group by order_id

)

select
    orders.order_id,
    orders.customer_id,
    orders.status,
    orders.ordered_at,
    orders.order_amount,
    coalesce(payments.paid_amount, 0) as paid_amount,
    coalesce(payments.payment_count, 0) as payment_count,
    coalesce(payments.paid_amount, 0) >= orders.order_amount as is_fully_paid
from {{ ref('stg_orders') }} as orders
left join payments on orders.order_id = payments.order_id
