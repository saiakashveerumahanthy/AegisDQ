# What I need from you

Nothing right now. The Groq and Langfuse keys are in `.env` and both work.

## Good to know

- The control panel has no login. It opens only on this computer (127.0.0.1). Add a login before sharing it on a network.
- MinIO no longer publishes ready-made images, so AegisDQ builds it from the last official source code. That project is
  archived and gets no more security fixes, which is fine for a local demo but not for a public server.
- Copied files in MinIO are never deleted. Each run adds a few hundred kilobytes.
- How the AI model was chosen: [MODEL_CHOICE.md](MODEL_CHOICE.md).
