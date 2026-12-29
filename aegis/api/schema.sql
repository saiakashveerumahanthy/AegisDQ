create table if not exists incidents (
    incident_id uuid primary key,
    asset_key text not null,
    dbt_model_path text not null,
    error_type text not null,
    error_log text not null,
    failed_check_yaml text not null,
    status text not null default 'OPEN' check (status in (
        'OPEN', 'DIAGNOSING', 'AWAITING_APPROVAL', 'APPROVED', 'RESOLVED', 'REJECTED', 'NEEDS_HUMAN', 'HEAL_FAILED')),
    root_cause text,
    failure_reason text,
    created_at timestamptz not null default now(),
    approved_at timestamptz,
    resolved_at timestamptz
);

-- One open incident per model and problem, even when two reports arrive at the same moment.
create unique index if not exists one_open_incident on incidents (dbt_model_path, error_type)
    where status in ('OPEN', 'DIAGNOSING', 'AWAITING_APPROVAL', 'APPROVED');

create table if not exists patches (
    patch_id uuid primary key default gen_random_uuid(),
    incident_id uuid not null references incidents,
    attempt integer not null,
    drafted_by text not null,
    root_cause text not null,
    original_sql text not null,
    patched_sql text not null,
    diff text not null,
    status text not null check (status in ('FAILED', 'READY', 'MERGED', 'REJECTED', 'LIVE')),
    problems jsonb not null,
    tests_passed integer not null,
    rows_left_out integer not null,
    sandbox_seconds real not null,
    branch text not null,
    commit_sha text not null,
    merge_sha text,
    tokens_in integer not null,
    tokens_out integer not null,
    cost_usd double precision not null,
    created_at timestamptz not null default now()
);

create table if not exists audit_logs (
    audit_id bigint generated always as identity primary key,
    incident_id uuid not null references incidents,
    event text not null,
    actor text not null,
    detail jsonb not null,
    created_at timestamptz not null default now()
);
