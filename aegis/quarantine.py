"""Dead-letter table: every raw row that did not make it into a clean table is kept here."""

import duckdb

from aegis.warehouse import RAW_TABLES

_DDL = """
create schema if not exists quarantine;
create table if not exists quarantine.dead_letter_rows (
    row_key varchar primary key, source_table varchar, key_value varchar, reason varchar,
    row_data json, quarantined_at timestamp default current_timestamp);
"""
_COLLECT = """
insert into quarantine.dead_letter_rows (row_key, source_table, key_value, reason, row_data)
with numbered as (
    select r.{key} as key_value, to_json(r) as row_data,
           row_number() over (partition by r.{key} order by r.updated_at desc) as copy_number
    from raw.{table} as r
), rejected as (
    select *, case when copy_number > 1 then 'duplicate_key' else 'rejected_by_model' end as reason
    from numbered
    where copy_number > 1
       or not exists (select 1 from staging.{model} as s where s.{key} = numbered.key_value)
)
select md5('{table}' || row_data::varchar || copy_number::varchar), '{table}', key_value::varchar, reason, row_data
from rejected
on conflict do nothing
returning 1
"""


def collect(con: duckdb.DuckDBPyConnection) -> int:
    """Store rejected rows and return how many are new. Running it again adds nothing."""
    con.execute(_DDL)
    return sum(len(con.execute(_COLLECT.format(table=table, key=key, model=model)).fetchall())
               for table, (key, model) in RAW_TABLES.items())
