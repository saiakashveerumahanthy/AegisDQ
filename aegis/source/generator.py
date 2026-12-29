"""Creates the pretend online shop: customers, orders and payments in Postgres."""

import random
from datetime import datetime, timedelta
from decimal import Decimal

import psycopg
from faker import Faker

from aegis.config import Settings

# No primary keys on purpose: this is a copied feed, so bad data is able to arrive.
DDL = """
drop table if exists payments, orders, customers;
create table customers (
    customer_id integer, first_name text, last_name text, email text, country text,
    signup_date text, updated_at timestamp);
create table orders (
    order_id integer, customer_id integer, status text, amount numeric(12,2),
    order_ts timestamp, updated_at timestamp);
create table payments (
    payment_id integer, order_id integer, payment_method text, amount numeric(12,2),
    paid_at timestamp, updated_at timestamp);
"""
TABLES = ("customers", "orders", "payments")
START = datetime(2026, 1, 1)


def _make_rows(customers: int, orders: int, seed: int) -> dict[str, list[tuple]]:
    fake, rng = Faker(), random.Random(seed)
    fake.seed_instance(seed)
    people, sales, payments = [], [], []
    for customer_id in range(1, customers + 1):
        joined = START + timedelta(days=rng.randrange(180))
        people.append((customer_id, fake.first_name(), fake.last_name(), f"customer{customer_id}@example.com",
                       fake.country_code(), joined.strftime("%Y-%m-%d"), joined))
    for order_id in range(1, orders + 1):
        placed = START + timedelta(days=180, minutes=rng.randrange(180 * 24 * 60))
        amount = Decimal(rng.randrange(500, 50000)) / 100
        status = rng.choices(["completed", "shipped", "placed", "cancelled"], [70, 15, 10, 5])[0]
        sales.append((order_id, rng.randint(1, customers), status, amount, placed, placed))
        if status in ("completed", "shipped"):
            paid = placed + timedelta(minutes=rng.randrange(1, 600))
            first = (amount * Decimal("0.4")).quantize(Decimal("0.01"))
            parts = [first, amount - first] if rng.random() < 0.2 else [amount]
            for part in parts:
                payments.append((len(payments) + 1, order_id, rng.choice(["card", "upi", "wallet"]), part, paid, paid))
    return {"customers": people, "orders": sales, "payments": payments}


def seed_source(settings: Settings, customers: int = 500, orders: int = 5000, seed: int = 42) -> dict[str, int]:
    """Replace all source data. The same seed always gives the same data."""
    data = _make_rows(customers, orders, seed)
    with psycopg.connect(settings.postgres_url(settings.source_db)) as conn:
        conn.execute(DDL)
        for table in TABLES:
            with conn.cursor().copy(f"copy {table} from stdin") as copy:
                for row in data[table]:
                    copy.write_row(row)
    return {table: len(data[table]) for table in TABLES}
