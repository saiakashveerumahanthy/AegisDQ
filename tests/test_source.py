import psycopg
import pytest

from aegis.source.chaos import ChaosError, inject
from aegis.source.generator import seed_source


def rows(settings, sql):
    with psycopg.connect(settings.postgres_url(settings.source_db)) as conn:
        return conn.execute(sql).fetchall()


def types(settings, table):
    return dict(rows(settings, f"select column_name, data_type from information_schema.columns where table_name='{table}'"))


@pytest.fixture
def seeded(settings):
    seed_source(settings, customers=50, orders=200)
    return settings


def test_seed_is_repeatable_and_consistent(seeded):
    first = rows(seeded, "select * from orders order by order_id")
    seed_source(seeded, customers=50, orders=200)
    assert rows(seeded, "select * from orders order by order_id") == first
    assert len(first) == 200
    assert rows(seeded, "select count(*) from orders o left join customers c using (customer_id) where c.customer_id is null") == [(0,)]
    assert rows(seeded, "select count(*) from payments p left join orders o using (order_id) where o.order_id is null") == [(0,)]


def test_rename_changes_only_the_column_name(seeded):
    before = rows(seeded, "select order_id, amount from orders order by 1")
    inject(seeded, "rename")
    assert "amount" not in types(seeded, "orders")
    assert rows(seeded, "select order_id, order_total from orders order by 1") == before


def test_type_turns_text_dates_into_integers(seeded):
    before = rows(seeded, "select customer_id, replace(signup_date,'-','')::int from customers order by 1")
    inject(seeded, "type")
    assert types(seeded, "customers")["signup_date"] == "integer"
    assert rows(seeded, "select customer_id, signup_date from customers order by 1") == before


def test_nulls_hits_thirty_percent_of_payments(seeded):
    inject(seeded, "nulls")
    [(total, missing)] = rows(seeded, "select count(*), count(*) filter (where amount is null) from payments")
    assert missing == round(total * 0.30)


def test_duplicates_repeats_five_percent_of_orders(seeded):
    inject(seeded, "duplicates")
    assert rows(seeded, "select count(*), count(distinct order_id) from orders") == [(210, 200)]


def test_injecting_twice_or_with_unknown_name_is_refused(seeded):
    inject(seeded, "rename")
    with pytest.raises(ChaosError, match="reset"):
        inject(seeded, "rename")
    with pytest.raises(ChaosError):
        inject(seeded, "meteor")
