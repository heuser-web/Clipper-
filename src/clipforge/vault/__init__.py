"""The shared vault: one library of finished clips for a small team.

- `server` + `store`: the vault itself, a small web app that runs on its own (Render, or any
  computer with Python). Only FastAPI and the standard library, so it deploys in seconds.
- `client` + `sync`: the ClipForge side. Each person's ClipForge uploads their finished clips
  with their own vault key and keeps status, post text and posts in step.

Each person keeps their own AI key on their own computer; the vault never sees it.
"""
