import pytest

from aegis.agent.sql_safety import find_problems

ORIGINAL = "with source as (select * from {{ source('raw', 'orders') }})\nselect order_id, amount from source\n"


@pytest.mark.parametrize("sql", [
    ORIGINAL,
    ORIGINAL.replace("select *", "select * rename (order_total as amount)"),
    ORIGINAL + "qualify row_number() over (partition by order_id order by order_id) = 1",
    ORIGINAL.replace("from source\n", "from (select * from source where amount is not null) as source\n"),
])
def test_safe_changes_pass(sql):
    assert find_problems(ORIGINAL, sql) == []


@pytest.mark.parametrize("sql, reason", [
    ("selec order_id frm x", "read"),
    ("", "one SELECT"),
    (ORIGINAL + "; drop table raw.orders", "one SELECT"),
    ("drop table raw.orders", "one SELECT"),
    ("copy (select 1) to 'x.csv'", "one SELECT"),
    ("attach 'other.duckdb'", "one SELECT"),
    ("select * from read_csv('C:/secrets.csv')", "table"),
    ("select * from 'secrets.parquet'", "table"),
    ("select * from raw.customers", "table"),
    ("select * from {{ ref('dim_customers') }}", "dim_customers"),
    ("select getenv('GROQ_API_KEY') as amount from {{ source('raw', 'orders') }}", "getenv"),
    ("select (select content from read_text('a')) as x from {{ source('raw', 'orders') }}", "table"),
    ("{{ run_query('drop table x') }} select 1 as a", "template"),
    ("{% set x = env_var('HOME') %} select 1 as a", "template"),
    ("-- {{ env_var('HOME') }}\n" + ORIGINAL, "template"),
    ("select * from aegis_ref__secret", "table"),
])
def test_unsafe_sql_is_refused(sql, reason):
    problems = find_problems(ORIGINAL, sql)
    assert problems and reason in " ".join(problems)
