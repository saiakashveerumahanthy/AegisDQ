# Project 1: AegisDQ — Implementation Plan (4 Weeks)

**Objective:** Build an autonomous, self-healing ELT data pipeline and schema drift remediation engine that detects failures, diagnoses root causes via MCP tools, validates SQL/dbt fixes in an isolated sandbox, and surfaces one-click diffs for approval.

## Infrastructure & Services (`docker-compose.yml`)
* **`postgres`**: Dual-purpose DB (`source_db` for simulated operational data, `aegis_meta` for incidents and audit logs).
* **`minio`**: Local S3-compatible object store for Parquet/DuckDB warehouse files.
* **`dagster-webserver` & `dagster-daemon`**: Orchestration and failure sensors.
* **`aegis-api`**: FastAPI service hosting the MCP tool server and LangGraph remediation agent.
* **`aegis-ui`**: Streamlit control plane for viewing diffs and approving fixes.

## Day-1 Interface Contract (Dev 1 $\leftrightarrow$ Dev 2)
Agree on the `IncidentEvent` JSON payload emitted by Dagster to `POST /api/v1/incidents`:
* `incident_id` (UUID)
* `asset_key` (string)
* `dbt_model_path` (string)
* `error_type` (`SCHEMA_DRIFT` | `NULL_SPIKE` | `TYPE_MISMATCH` | `DUPLICATE_PK`)
* `error_log` (string)
* `failed_check_yaml` (string)

## Week-by-Week Execution

### Week 1: Foundations
* **Developer 1 (Data Engineering):**
  * Stand up `docker-compose.yml` (`postgres`, `minio`, `dagster`).
  * Build `Faker` e-commerce generator (`orders`, `payments`, `customers`).
  * Create 5-model dbt project (Raw $\rightarrow$ Staging $\rightarrow$ Marts) running on DuckDB.
* **Developer 2 (AI & Backend):**
  * Scaffold FastAPI app + PostgreSQL incident tables (`incidents`, `patches`, `audit_logs`).
  * Build read-only MCP tools: `get_dbt_lineage()`, `inspect_schema()`, `sample_rows()`.
  * Initialize local Git repo to simulate PR branches.

### Week 2: Core Logic
* **Developer 1 (Data Engineering):**
  * Wire dbt models into Dagster Software-Defined Assets.
  * Add Soda Core quality checks (schema, null %, uniqueness).
  * Build **Chaos Injector CLI** with 4 deterministic failure modes (rename column, cast string-to-int, inject 30% nulls, duplicate PKs).
* **Developer 2 (AI & Backend):**
  * Implement LangGraph remediation agent (Diagnose $\rightarrow$ Draft SQL $\rightarrow$ Validate $\rightarrow$ Test).
  * Add `sqlglot` AST syntax/safety validator.
  * Build **Sandbox Runner** that clones DuckDB, applies the proposed SQL patch, and executes `dbt build --select +model`.

### Week 3: Integration
* **Developer 1 (Data Engineering):**
  * Build Dagster `run_failure_sensor` to POST `IncidentEvent` to `aegis-api`.
  * Implement idempotent backfill job triggered after patch approval.
* **Developer 2 (AI & Backend):**
  * Connect webhook $\rightarrow$ Agent $\rightarrow$ Sandbox Runner.
  * On sandbox pass, auto-commit patch to a local Git branch and store unified diff in Postgres.

### Week 4: UI & Hardening
* **Developer 1 (Data Engineering):**
  * Write `pytest` E2E suite triggering all 4 chaos scenarios and asserting green recovery.
  * Add dead-letter quarantine table for bad rows.
* **Developer 2 (AI & Backend):**
  * Build Streamlit UI: pipeline health, root-cause summary, side-by-side SQL diff, "Approve & Merge" button.
  * Add Langfuse/Prometheus logging for token cost and MTTR.

## Definition of Done
Running `make chaos-rename` breaks the pipeline, triggers an autonomous diagnosis, passes 12+ `dbt test` checks in the sandbox, and heals the production table after clicking "Approve" in under 90 seconds.