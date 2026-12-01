# SAM 3 inference environment

This is the production worker environment. The web server keeps its lightweight
FastAPI environment; it starts `app/analysis/worker.py` with this Python interpreter.

```bash
uv sync --project inference --locked
```

This manifest targets the current Linux NVIDIA machine (CUDA 12.8 wheels).
Model weights must be available locally before starting analysis. The server
owner needs approval for the [SAM 3 checkpoint](https://huggingface.co/facebook/sam3)
and accepts its license. Reviewers need no account, token, or API key.

After signing into Hugging Face locally, cache the pinned checkpoint:

```bash
inference/.venv/bin/hf download facebook/sam3 \
  --revision 3c879f39826c281e95690f02c7821c4de09afae7 \
  --cache-dir data/model-cache
```

The worker uses only the local cache, runs with Hub networking disabled, and
records the checkpoint revision in every result. Configuration in `.env.review`
can point `ANALYSIS_PYTHON` and `ANALYSIS_MODEL_CACHE` at an already prepared local
environment/cache. Experimental code is not imported by the production adapter.

The initial approved preset examines eight frames spread across the video,
using `fish` and `octopus`. This is a wiring check, not a complete scan or an
animal-counting workflow. Independent image detections have no track identities.
Prompts, interval selection, mask refinement, and review interactions remain
future design work.

One persistent subprocess keeps SAM 3 loaded between jobs. A PostgreSQL advisory
lock admits only one job at a time across app processes; a second request returns
409. Status, frame progress, parameters and validated results are saved in the
`analyses` table. The API returns 202 immediately and the browser polls status.

A job has a 180-second wall-clock deadline, including model loading and decoding.
Its result is bounded to 300 frames / 8 MiB. The server stores up to 100 analysis
runs by default; this is separate from the video-storage quota. Model cache size
is also separate. Failed jobs remain visible with a retryable error. A restart
marks an interrupted job failed rather than silently rerunning it.

The JSONL worker protocol uses one request per line with server-owned file paths
and limits; stdout contains `ready`, `progress`, `result`, or `error` events.
Diagnostics go to `data/analysis-logs/worker.log`, not browser responses.

`processing_seconds` includes sequential video decoding, image preprocessing,
inference, and copying boxes/scores to CPU. It excludes model startup. Sparse
sampling still has a decoding cost, so long videos can hit the runtime cap.
Scores are model confidence values, not calibrated underwater probabilities.
