# Which AI model to use

Tested on 2026-12-30 through the real healing path: 7 kinds of broken data, 2 rounds each, at most 2 tries per fix.
Three of the seven are hard cases that the built-in rules cannot fix (two renamed columns, `USD 12.50` as text, amounts in cents).

| Groq model | Fixed | Right on the first try | Hard cases fixed | Status at Groq |
|---|---|---|---|---|
| **`qwen/qwen3.8-27b`** (default) | 14 of 14 | 14 | 6 of 6 | Preview: may be removed at short notice |
| `openai/gpt-oss-20b` | 14 of 14 | 12 | 6 of 6 | Production |
| `openai/gpt-oss-120b` | 11 of 14 | 11 | 3 of 6 | Production |

This is a small test. Run it again when models change: `python -m pytest tests/bench_models.py -n 4 -q`.
Set `BENCH_MODELS` to choose other models.

Free plan limits, read from Groq's replies: 100 requests a day and 8,000 tokens a minute, for each model.
One fix uses one request and about 1,600 tokens.

If Groq removes the default model, put `AEGIS_LLM_MODEL=openai/gpt-oss-20b` in `.env` and run `.\make up`.
Until then the built-in rules keep working by themselves.
