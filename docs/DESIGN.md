# AegisDQ design

Source of truth for scope: `aegisdq_implementation_plan.md`. This file records how it is built.

## Data path
Postgres `source_db` -> Parquet in the lake (MinIO) -> DuckDB `raw` -> dbt staging (3 models) -> dbt marts (2 models)
-> Soda checks -> dead-letter quarantine -> "last good" warehouse snapshot in the lake.

## Healing path
Failed Dagster run -> failure sensor -> `POST /api/v1/incidents` -> LangGraph agent
(diagnose with MCP tools -> draft SQL -> validate SQL -> test in sandbox, at most 3 tries)
-> patch committed on a Git branch, diff stored -> a person approves -> merge to `main`
-> approval sensor -> idempotent backfill -> incident resolved.

## Decisions
| # | Decision | Why |
|---|---|---|
| 1 | Chaos changes the Postgres source, never the warehouse | It behaves like a real upstream change |
| 2 | Raw Soda checks only warn; checks on built tables block | A healed model must work while raw data stays changed |
| 3 | The raw schema contract is generated from the last good snapshot | It updates itself once a change has been healed |
| 4 | Sandbox builds `+model+`, not only `+model` | Tables that depend on the fix are tested too |
| 5 | Sandbox also checks lost rows, changed columns and changed values | A fix that silently drops cancelled orders, or maps the wrong column, passes plain dbt tests |
| 6 | A rule-based drafter works without a key; Groq is used when `GROQ_API_KEY` is set | Free, and usable offline |
| 7 | The dbt project runs from a separate runtime Git repo | Fix branches never touch this source repo |
| 8 | Backfill is started by a Dagster sensor with `run_key = patch_id` | Dagster launches one run per key, so repeats are harmless |
| 9 | Null and duplicate rows go to `quarantine.dead_letter_rows` | Missing values cannot be invented; nothing disappears silently |
| 10 | Tool samples mask personal columns | Samples may be sent to an outside LLM |
| 11 | All usage reporting by dbt, Dagster, Soda and Streamlit is off | Project details stay on this machine |

## Fixed failure modes
| Command | Change in Postgres | Error type | Fix |
|---|---|---|---|
| `chaos rename` | `orders.amount` becomes `order_total` | SCHEMA_DRIFT | Map the new name back |
| `chaos type` | `customers.signup_date` text becomes integer `YYYYMMDD` | TYPE_MISMATCH | Convert it back |
| `chaos nulls` | 30% of `payments.amount` set to null | NULL_SPIKE | Filter and quarantine |
| `chaos duplicates` | 5% of `orders` rows repeated | DUPLICATE_PK | Keep the newest and quarantine extras |

## Tasks
1. Settings, incident contract, lake storage
2. Generator and chaos injector
3. Warehouse loading and cloning, dbt project, dbt runner, failure classification
4. Soda checks and quarantine
5. Dagster assets, sensors, backfill
6. Git repo wrapper, SQL safety validator
7. MCP tools, drafters, sandbox, LangGraph agent
8. Incident store, API, metrics
9. Streamlit panel
10. Docker Compose, Makefile, end-to-end tests, live timing
11. Plain-language diagrams, README, review
