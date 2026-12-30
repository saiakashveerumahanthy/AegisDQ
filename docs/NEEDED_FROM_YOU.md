# What I need from you

Nothing here blocks the project. It already works without any of it.

| # | What | Why | How |
|---|---|---|---|
| 1 | `GROQ_API_KEY` (free) | Lets an AI model write fixes. Until then the built-in rules do it | Create it at https://console.groq.com, copy `.env.example` to `.env`, paste it there, run `.\make up`. Do not paste it in chat |
| 2 | Langfuse keys (optional, free plan) | Shows AI token use on a web page | Same `.env` file |

## Not tested yet, because the keys are missing

- A real Groq answer. The code was tested against a pretend Groq server only. The model name `openai/gpt-oss-120b`
  may need a change if Groq has replaced it; set `AEGIS_LLM_MODEL` in `.env`.
- Sending data to Langfuse.

## Good to know

- The control panel has no login. It opens only on this computer (127.0.0.1). Add a login before sharing it on a network.
- MinIO no longer publishes ready-made images, so AegisDQ builds it from the last official source code. That project is
  archived and gets no more security fixes, which is fine for a local demo but not for a public server.
- Copied files in MinIO are never deleted. Each run adds a few hundred kilobytes.
