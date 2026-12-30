with source as (

    select * from {{ source('raw', 'customers') }}

)

select
    customer_id,
    first_name,
    last_name,
    lower(email) as email,
    country,
    cast(strptime(signup_date, '%Y-%m-%d') as date) as signup_date,
    updated_at
from source
