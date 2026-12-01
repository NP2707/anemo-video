# Development and deployment

A FastAPI app for the Anemo Robotics underwater video analysis challenge.
It supports multi-video browser uploads, saved metadata, compatible video playback,
and a password-protected home review server. SAM 3 runs from the browser, one
analysis at a time, with saved masks, results and proposal-review decisions.
See the [project overview](../README.md) for the chosen approach and limitations.

## Run locally

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and Docker
with Compose, then run from the repository root:

```bash
docker compose up -d --wait
uv sync --locked
uv run uvicorn app.main:app --reload
```

This checkout also has a project-local copy of uv: use `.tools/bin/uv` in place
of `uv` if it is not installed globally.

- App: http://127.0.0.1:8000
- API documentation: http://127.0.0.1:8000/docs
- pgAdmin: http://127.0.0.1:5050

Defaults work without an environment file. Copy `.env.example` to `.env` to
override them. FastAPI and Compose read this file. Keep the password and port
in `DATABASE_URL` consistent with the PostgreSQL settings.

## Database and pgAdmin

PostgreSQL stores video metadata, analysis status/results and proposal-review
decisions. Video bytes live under `data/uploads/<video-id>`; user filenames are
never used as storage paths. Sampled frames and masks are stored under
`data/analysis-artifacts/`.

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
  analysis/
    routes.py         # Analysis, saved mask and review endpoints
    functions.py      # Job admission, progress and result persistence
    worker.py         # Local model inference subprocess
  videos/
    __init__.py
    routes.py         # HTTP endpoints and response handling
    schemas.py        # API response schemas
    functions.py      # Validation, storage, and database operations
    models.py         # Video table definition
    media.py          # Bounded video inspection and preview conversion
    limits.py         # Upload admission, disk quota, and rate limits
```

## Browser workflow and limits

The homepage accepts a multi-file selection or drag and drop. It queues up to
20 videos / 1 GiB per selection, uploads two at a time, shows individual progress
and failures, and allows retries for temporary errors. Saved videos and the
selected preview are restored after a page reload.

Every upload keeps the original and produces an MP4 browser preview (H.264,
up to 720p / 30 fps, with AAC audio when present). Older uploads receive a cached
preview the first time they are played. The original remains downloadable.

Server-side safeguards are independent of the browser selection limits:

- 250 MiB maximum per original, including a bounded multipart request body.
- Actual container and frame validation; MIME headers and extensions are not trusted.
- Up to 30 minutes, 16,777,216 pixels per frame, and 120 input frames per second.
- Two concurrent uploads/conversions and 20 admitted uploads/conversions per minute.
- 10 GiB of stored originals/previews, with reservations for concurrent writes
  and parser temporary files, plus a 512 MiB free-space buffer.
- Media inspection has a 15-second deadline. Preview conversion has a 180-second
  deadline, a 500 MiB output cap, and limited memory/CPU in a child process.
- Filename-safe storage keys, escaped filenames in the page, and downloaded
  originals served as attachments. Playlists and external media URLs are rejected.

The Linux media workers are resource limited, not a full security sandbox.
The admission counters belong to one application process: run one Uvicorn worker
for this home deployment. Use the protected review entry point for public
sharing; the ordinary development server has no authentication by default.

Settings are listed in `.env.example`. The selection limits are browser
conveniences; requests sent outside the UI still face the server limits above.
Uploads are saved after validation and preview creation finish. A disconnected
client can miss a successful response, so check the saved list before retrying.

## Home review server

See [home-server setup](home-server.md) for reviewer passwords, HTTPS tunnel
commands, service lifecycle, and deployment limits. The review profile uses a
90 MiB upload cap; it retains the existing database and videos. Code changes
should be tested, committed, and pushed before restarting the review service.

## SAM 3 analysis and review

Select a saved video and click **Run SAM 3**. Use eight frames spread across the
video, or choose a sampling rate up to 10 frames per video second. Scans are
limited to 250 frames, with a duration-dependent FPS input ceiling, and subject
to time and artifact-storage limits. The time estimate
uses measured inference throughput; loading, decoding and saving masks add time.

The worker supplies the text prompts `fish` and `octopus`, retains proposals
whose model score exceeds 0.5, and saves each mask with its exact sampled frame.
Select a proposal to inspect its overlay and mark it accepted, rejected or
unreviewed. Review decisions remain separate from model predictions and can be
revised. Older runs without saved masks must be rerun to use mask review.

Progress, results and decisions survive page reloads, and completed results
survive server restarts. A second analysis is rejected while one is running;
uploads and playback remain responsive. These are independent frame detections,
not persistent animal identities or unique-fish counts. See
[inference setup](../inference/README.md).

| Endpoint | Purpose |
| --- | --- |
| `POST /api/videos/{id}/analyses` | Start the preset or requested `sampling_fps`; return 202 immediately. |
| `GET /api/analyses/status` | Runtime availability and the active job. |
| `GET /api/videos/{id}/analyses` | Saved run history (latest 20 by default). |
| `GET /api/analyses/{id}` | Saved status and progress. |
| `GET /api/analyses/{id}/result` | Timestamped detections and model provenance. |
| `GET /api/analyses/{id}/samples/{index}/frame` | Exact saved sample image. |
| `GET /api/analyses/{id}/proposals/{proposal_id}/mask` | Saved segmentation overlay. |
| `GET /api/analyses/{id}/reviews` | Saved review decisions. |
| `PUT /api/analyses/{id}/reviews/{proposal_id}` | Set `accepted`, `rejected` or `unreviewed`. |

## Experimental species estimates

Select a fish proposal, expand **Experimental species estimate**, and click
**Estimate species**. Qwen uses the saved frame crop; FishBase verifies suggested
names. Suggestions and visual features remain tentative. Results are saved per
proposal, independently of mask acceptance. SAM and species jobs share one GPU
admission lock. See the [runtime and corpus setup](../inference/README.md).

| Endpoint | Purpose |
| --- | --- |
| `GET /api/analyses/{id}/proposals/{proposal_id}/species` | Saved estimate or null. |
| `POST /api/analyses/{id}/proposals/{proposal_id}/species` | Start on click, retry a failed estimate, or reuse its saved result. |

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
| `GET /api/videos/{id}/file` | Download the unchanged original video. |
| `GET /api/videos/{id}/playback` | Stream the compatible MP4 preview, with HTTP range support. |
| `GET /api/videos/limits` | Retrieve limits used by the browser upload form. |

Local persistence requires retaining both the database volume and upload
directory. The initial table is created on startup; schema evolution will need
migrations. Preview generation re-encodes the video but does not modify the
original. Corrupt or unsupported videos may be rejected during conversion.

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

Automated PostgreSQL checks and Chromium checks cover batch uploads, mixed
success/failure, playback, seeking, reload, retries, filename escaping, mask
alignment and persisted review decisions. The [project overview](../README.md)
describes AI assistance, model experiments and future work.
