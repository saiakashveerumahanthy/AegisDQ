"""Compare language models on real healing work. Not part of the normal tests: it uses your Groq key.

    python -m pytest tests/bench_models.py -n 4 -q
    BENCH_MODELS=model-a,model-b python -m pytest tests/bench_models.py -n 4 -q

Results are added to bench_results.jsonl in the temp folder named by BENCH_OUT.
"""

import json
import os
import time
import uuid
from pathlib import Path

import psycopg
import pytest

from aegis import failures, warehouse
from aegis.agent.drafters import GroqDrafter
from aegis.agent.graph import heal
from aegis.config import Settings
from aegis.dbt_runner import run_build
from aegis.lake import open_lake
from aegis.source.chaos import MODES

MODELS = os.environ.get("BENCH_MODELS", "openai/gpt-oss-120b,openai/gpt-oss-20b,qwen/qwen3.8-27b").split(",")
REPEATS = int(os.environ.get("BENCH_REPEATS", "2"))
OUT = Path(os.environ.get("BENCH_OUT", "."))
CASES = {name: change for name, (_, change, _) in MODES.items()} | {
    # The built-in rules cannot fix these three.
    "hard_two_renames": "alter table orders rename column amount to order_total;"
                        " alter table orders rename column order_ts to placed_at",
    "hard_currency_text": "alter table payments alter column amount type text using 'USD ' || amount::text",
    "hard_cents": "alter table orders alter column amount type integer using (amount * 100)::integer;"
                  " alter table orders rename column amount to amount_cents",
}


@pytest.mark.parametrize("case", CASES)
def test_models(case, healthy, tmp_path):
    key = Settings().groq_api_key
    if not key:
        pytest.skip("GROQ_API_KEY is not set")
    with psycopg.connect(healthy.postgres_url(healthy.source_db)) as conn:
        conn.execute(CASES[case])
    warehouse.load_raw(healthy, open_lake(healthy.lake_url, healthy), "bench")
    event = failures.describe(run_build(healthy.dbt_repo, healthy.warehouse_path, tmp_path / "t"), uuid.uuid4())
    assert event
    for repeat in range(REPEATS):
        for model in MODELS:
            cfg = healthy.model_copy(update={"groq_api_key": key, "llm_model": model})
            drafter = GroqDrafter(cfg)
            drafter.client = drafter.client.with_options(max_retries=10, timeout=120)  # wait out free-plan limits
            started = time.monotonic()
            outcome = heal(cfg, event, [drafter, drafter])
            line = {"case": case, "model": model, "repeat": repeat, "fixed": outcome.fixed, "tries": len(outcome.attempts),
                    "tokens_in": sum(a.tokens_in for a in outcome.attempts), "tokens_out": sum(a.tokens_out for a in outcome.attempts),
                    "seconds": round(time.monotonic() - started, 1), "cause": outcome.root_cause,
                    "problems": [p[:300] for a in outcome.attempts for p in a.problems], "sql": outcome.attempts[-1].sql}
            with (OUT / f"bench_{case}.jsonl").open("a", encoding="utf-8") as file:
                file.write(json.dumps(line) + "\n")
