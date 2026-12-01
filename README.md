# Anemo Video

A FastAPI app for the Anemo Robotics underwater video analysis challenge.
The current milestone supports video upload, saved metadata, and file retrieval.
The browser upload interface, ML workflow, and public deployment are next.

## Run locally

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and Docker
with Compose, then run from this folder:

```bash
docker compose up -d --wait
uv sync --locked
uv run uvicorn app.main:app --reload
```

This checkout also has a project-local copy of uv: use `.tools/bin/uv` in place
of `uv` if it is not installed globally.

- App: http://127.0.0.1:8000
- Upload/API interface: http://127.0.0.1:8000/docs
- pgAdmin: http://127.0.0.1:5050

Defaults work without an environment file. Copy `.env.example` to `.env` to
override them. FastAPI and Compose read this file. Keep the password and port
in `DATABASE_URL` consistent with the PostgreSQL settings.

## Database and pgAdmin

PostgreSQL stores video IDs, original filenames, file sizes, dimensions,
durations, content types, and upload times. The video bytes live under
`data/uploads/<video-id>`; user filenames are never used as storage paths.
Later analysis results will also belong in PostgreSQL.

Log into pgAdmin with **admin@example.com** / **anemo-local**. Open the
preconfigured **Anemo local** server and enter the database password
**anemo-local**. Its connection uses host `db`, port `5432`, database
`anemo`, and username `anemo`. Find the data under
**Databases > anemo > Schemas > public > Tables > videos** after starting the app.

These credentials are local development defaults. Both services bind to
localhost. PostgreSQL and pgAdmin use named Docker volumes, so
`docker compose down` preserves their data; `docker compose down -v` deletes
those volumes. Uploaded files remain in `data/uploads/`.

## Project layout

```text
app/
  main.py             # App setup and router registration
  config.py           # Environment settings
  database.py         # Database base class and session dependency
  videos/
    __init__.py
    routes.py         # HTTP endpoints and response handling
    schemas.py        # API response schemas
    functions.py      # Validation, storage, and database operations
    models.py         # Video table definition
```

## Upload API

In `/docs`, expand **POST /api/videos**, choose **Try it out**, select a video,
and execute. The response includes its ID, metadata, and relative `file_url`.

```bash
curl -F "file=@/path/to/video.mp4" http://127.0.0.1:8000/api/videos
```

| Endpoint | Purpose |
| --- | --- |
| `POST /api/videos` | Upload one multipart file named `file`; returns 201. |
| `GET /api/videos?limit=50&offset=0` | List saved videos, newest first. |
| `GET /api/videos/{id}` | Retrieve video metadata. |
| `GET /api/videos/{id}/file` | Retrieve video bytes, including HTTP range requests for seeking. |

The default limit is **250 MiB per video**, configurable with `MAX_UPLOAD_MB`.
Request bodies are also bounded, including uploads without a Content-Length
header. PyAV checks for a decodable video frame and reads dimensions/duration.
Common standalone containers are accepted, including MP4, MOV, WebM, MKV and
AVI; filenames and browser-supplied MIME types do not determine acceptance.
Empty files return 400, invalid videos 415, and oversized uploads 413.
Failed uploads clean up partial files.

Validation checks the first frame, so it cannot guarantee the entire file is
uncorrupted. No transcoding happens yet: accepted video codecs may not play in
every browser. Local persistence requires retaining both the database volume
and upload directory. Public hosting will need a persistent disk or object
storage for video files, plus appropriate access control for private footage.
The initial table is created on startup; schema evolution will need migrations.

## Checks and development

```bash
docker compose up -d --wait db
uv run python -m pytest -q
```

Tests generate synthetic clips and exercise PostgreSQL, upload validation, file
retrieval, seeking, duplicate filenames, failure cleanup, and persistence across
new app instances. Most database writes are rolled back; the persistence check
commits and then removes only its own generated record. Video test files use
temporary directories. Run these checks against the local development database.

Commit `pyproject.toml` and `uv.lock`; keep `.venv/`, `.env`, and footage out
of Git. The supplied challenge videos must remain private.

Codex generated the foundation and upload/database implementation and ran the
automated checks. The final submission README still needs the chosen ML workflow,
its limitations, the developer review, and priorities for another week.
