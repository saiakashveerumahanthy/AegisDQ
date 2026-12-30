# AegisDQ

AegisDQ watches a data pipeline. When the incoming data breaks it, AegisDQ finds the cause, writes a fix,
tests the fix on a private copy, and waits for you to approve it. Then it repairs the real tables.

**Think of it as a careful mechanic:** it finds the fault, tries the repair on a spare car, shows you the result,
and touches your car only after you say yes.

## The story, step by step

![From broken data to healed data](docs/diagrams/aegisdq-workflow.svg)

## What each part does

![The parts of AegisDQ](docs/diagrams/aegisdq-architecture.svg)

Interactive versions: open [the workflow](docs/diagrams/aegisdq-workflow.html) or
[the architecture](docs/diagrams/aegisdq-architecture.html) in a browser and click any box.

## Watch it work

![The control panel asking for approval](docs/panel.png)

Open http://127.0.0.1:8601 and click one of the four "Break something" cards. The page tells the whole story live:
the pipeline stops, AegisDQ writes a repair, tests it on a private copy, and asks you. Click **Approve the repair**
and the pipeline heals. **Start fresh** puts everything back for the next show. No terminal is needed.

## Try it

You need Docker Desktop. On Windows use `.\make`; on Mac or Linux use `make`.

| Command | What it does |
|---|---|
| `.\make up` | Start everything. The first start takes several minutes because it builds MinIO and the app |
| `.\make run` | Run the pipeline once with healthy data. Do this before breaking anything |
| `.\make chaos-rename` | Break the data on purpose. Also: `chaos-type`, `chaos-nulls`, `chaos-duplicates` |
| `.\make reset` | Put clean data and the starting models back |
| `.\make demo` | Break, approve and heal in one go, with timings |
| `.\make status` | Show table sizes and open problems |
| `.\make down` | Stop everything. Your data is kept |

The buttons on the control panel do the same as `run`, `chaos-...` and `reset`, so use whichever you like.

| Page | Address |
|---|---|
| Control panel | http://127.0.0.1:8601 |
| Dagster (the pipeline) | http://127.0.0.1:3300 |
| API documentation | http://127.0.0.1:8100/docs |
| Metrics for Prometheus | http://127.0.0.1:8100/metrics |
| MCP tools | http://127.0.0.1:8100/mcp |
| MinIO (file storage) | http://127.0.0.1:9101 |

## The four problems it can heal

| Problem | Example | Repair |
|---|---|---|
| Renamed column | `amount` is now `order_total` | Connect the new name to the old one |
| Changed type | `2026-01-31` is now the number `20260131` | Turn it back into a date |
| Too many empty values | 30% of payments have no amount | Set those rows aside in quarantine |
| Repeated rows | 5% of orders arrive twice | Keep the newest, set the copies aside |

Anything else is marked **Needs a person**. AegisDQ does not guess.

## How a bad fix is stopped

1. The SQL is read, not run: it must be one `SELECT` that uses only the tables the model already used.
2. It runs on a private copy, without access to files or the internet.
3. All dbt tests around the model must pass.
4. No good rows may be lost, no columns may change, and values that were correct before must stay the same.
5. A person must approve.

## AI model or rules

Without a key, built-in rules write the fixes. This is free and works offline. To let an AI model write them, copy
`.env.example` to `.env`, add a free `GROQ_API_KEY`, and run `.\make up` again. The rules stay as the last try.
The default model is Qwen 3.8 27B, chosen by test: see [MODEL_CHOICE.md](docs/MODEL_CHOICE.md).
With a key, column names, a few sample rows and the model's SQL are sent to Groq. Names and email addresses are hidden first.

## Development

The Python environment is kept outside OneDrive, in your user folder: `.venvs\aegisdq`.

```powershell
py -3.12 -m venv "$env:USERPROFILE\.venvs\aegisdq"
& "$env:USERPROFILE\.venvs\aegisdq\Scripts\python.exe" -m pip install -r requirements.lock.txt
.\make test
```

Tests need the Postgres container (`docker compose up -d postgres`). They use their own databases and delete them afterwards.

| Folder | Contents |
|---|---|
| `aegis/source` | Pretend shop and the chaos injector |
| `aegis/pipeline` | Dagster assets, sensors and backfill |
| `aegis/agent` | Healing agent, SQL safety check, sandbox |
| `aegis/api` | Web service, incident tables, metrics |
| `aegis/ui` | Control panel: the page (`static`) and the story it tells (`story.py`) |
| `dbt_project`, `soda` | Models with tests, and quality checks |

Design decisions are in [docs/DESIGN.md](docs/DESIGN.md).
