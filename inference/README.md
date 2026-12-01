# Local inference environment

The web server keeps its lightweight FastAPI environment. It launches separate
SAM 3 and Qwen workers with this production interpreter:

```bash
uv sync --project inference --locked
```

This manifest targets the current Linux NVIDIA machine (CUDA 12.8 wheels).
Model weights must be available locally. The owner needs approval for the
[SAM 3 checkpoint](https://huggingface.co/facebook/sam3) and accepts its license.
Reviewers need no account, token or API key.

After signing into Hugging Face locally, cache the pinned checkpoints:

```bash
inference/.venv/bin/hf download facebook/sam3 \
  --revision 3c879f39826c281e95690f02c7821c4de09afae7 \
  --cache-dir data/model-cache
inference/.venv/bin/hf download Qwen/Qwen3-VL-4B-Instruct \
  --revision ebb281ec70b05090aa6165b016eac8ec08e71b17 \
  --cache-dir data/model-cache
```

Both workers use only local files, with Hub networking disabled. Set
`ANALYSIS_PYTHON` and `ANALYSIS_MODEL_CACHE` in the local environment when needed.
The deployed runtime and cache are independent of experimental directories.

## SAM 3

Use the eight-frame check or select 0.1–10 frames per video second. A scan is
limited to **250 frames**; the browser reduces the FPS maximum for longer videos
and the API rejects requests exceeding the limit. The `fish` and `octopus`
prompts produce independent detections, without track identities.

Each run saves exact sampled frame images and original-resolution segmentation
overlays. Accept/reject/unreviewed decisions are stored separately from model
predictions. Older results without masks require a rerun.

The runtime deadline is 300 seconds, including loading and decoding. Results
have an 8 MiB JSON limit. Saved images have a 256 MiB per-run limit and a separate
2 GiB total budget. There are at most 100 saved SAM runs by default. These limits
are separate from original-video storage and model-cache size.

The time estimate uses measured fish-plus-octopus inference throughput of
5.56 sampled frames/s. Loading, decoding and saving masks add time.
`processing_seconds` includes decoding, preprocessing, inference and image
export, but excludes model loading. Model scores are not calibrated underwater
probabilities.

## Experimental species estimates

For a selected fish proposal, open the collapsed section and click **Estimate
species**. A fixed Qwen3-VL-4B image-to-JSON call uses the saved frame cropped to
the proposal box with 8% padding. It has a 448×448 pixel budget, greedy generation
and a 384-token output cap. There is no agent or tool loop.

The local corpus directory (`SPECIES_CORPUS_DIR`, default `data/species`) needs
`species_name_index.json` (canonical scientific/common names and FishBase IDs)
and `denmark_candidates.json` (metadata and Denmark presence records). The
review installation uses the FishBase 26.06 snapshot prepared during the
feasibility work. These data files stay outside Git; a fresh checkout requires
separate corpus provisioning. The app marks this optional feature unavailable
when its corpus or model directory is missing.

The API validates bounded output, resolves scientific names exactly against the
corpus, and uses canonical common names and source links. Unresolved names have
no fabricated record link. Denmark is an assumption and depth is unknown.
Outside-shortlist suggestions are retained with a notice. A name match does not
validate the identification. The model can abstain, misdescribe traits, or
suggest incorrect species; no probabilities or species confirmations are saved.

Results are cached per proposal and survive reload/restart independently of
mask decisions. Failed or malformed estimates can be retried. The default
deadline is 90 seconds; up to 1,000 estimates are retained.

## Job lifecycle

SAM and species estimates share one PostgreSQL advisory lock. A competing job
returns 409. Switching models stops the idle worker before loading the next
model; the active model can stay warm between jobs. A restart marks interrupted
jobs failed rather than silently rerunning them.

The JSONL protocol uses server-owned paths and bounded requests. Stdout carries
`ready`, `progress`, `result`, or `error` events. Diagnostics stay in
`data/analysis-logs`, with separate bounded log files for each worker.
