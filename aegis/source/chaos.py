"""Breaks the source data on purpose, in four repeatable ways."""

import psycopg

from aegis.config import Settings


class ChaosError(RuntimeError):
    pass


# name -> (check that must return true before injecting, change to make, plain description)
MODES: dict[str, tuple[str, str, str]] = {
    "rename": (
        "select exists (select from information_schema.columns where table_schema='public'"
        " and table_name='orders' and column_name='amount')",
        "alter table orders rename column amount to order_total",
        "orders.amount was renamed to order_total",
    ),
    "type": (
        "select exists (select from information_schema.columns where table_schema='public'"
        " and table_name='customers' and column_name='signup_date' and data_type='text')",
        "alter table customers alter column signup_date type integer using replace(signup_date, '-', '')::integer",
        "customers.signup_date changed from text (2026-01-31) to a whole number (20260131)",
    ),
    "nulls": (
        "select not exists (select from payments where amount is null)",
        "update payments set amount = null where payment_id in (select payment_id from payments"
        " order by md5(payment_id::text) limit (select round(count(*) * 0.30) from payments))",
        "30% of payments.amount values were emptied",
    ),
    "duplicates": (
        "select count(*) = count(distinct order_id) from orders",
        "insert into orders select * from orders where order_id in (select order_id from orders"
        " order by md5(order_id::text) limit (select round(count(*) * 0.05) from orders))",
        "5% of orders were delivered twice",
    ),
}


def inject(settings: Settings, mode: str) -> str:
    if mode not in MODES:
        raise ChaosError(f"Unknown chaos mode '{mode}'. Choose one of: {', '.join(MODES)}")
    check, change, description = MODES[mode]
    with psycopg.connect(settings.postgres_url(settings.source_db)) as conn:
        if not conn.execute(check).fetchone()[0]:
            raise ChaosError(f"'{mode}' is already in the source data. Run 'make reset' first.")
        conn.execute(change)
    return description
