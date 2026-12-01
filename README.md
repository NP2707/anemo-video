# Anemo Video

An underwater video analysis app for the Anemo Robotics take-home task.
The current milestone is a minimal local FastAPI server and browser page.
Video upload, saved work, ML interactions, and online hosting are still to be built.

## Local setup

Install [uv](https://docs.astral.sh/uv/getting-started/installation/), then run
these commands from this folder:

```bash
uv sync --locked
uv run uvicorn app.main:app --reload
```

This checkout also has a project-local copy of uv, so you can use
`.tools/bin/uv` in place of `uv` without installing it globally.

Open http://127.0.0.1:8000 for the page, http://127.0.0.1:8000/health for
the health check, or http://127.0.0.1:8000/docs for the interactive API documentation.
Stop the server with Ctrl+C.

`pyproject.toml` declares dependencies; `uv.lock` records their exact resolved
versions. Commit both to Git. The generated `.venv/` directory stays untracked.
Use `uv add <package>` when adding a dependency.

## Development milestones

1. Reproducible Python setup and a local page.
2. Deploy the application to a public HTTPS URL.
3. Video upload, playback, and durable storage.
4. One interactive ML workflow.
5. Check the full workflow and complete the submission README.

Keep sample footage and uploaded videos out of Git; the supplied challenge
clips must remain private.

## AI assistance

Codex generated the initial app and setup files. Later development should record
the chosen analysis workflow, its limitations, what was checked or changed by
the developer, and what another week of work would add.
