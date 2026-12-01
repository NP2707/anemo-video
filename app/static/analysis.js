"use strict";

const analysisPanel = document.getElementById("analysis-panel");
const runAnalysis = document.getElementById("run-analysis");
const analysisStatus = document.getElementById("analysis-status");
const analysisProgress = document.getElementById("analysis-progress");
const analysisHistory = document.getElementById("analysis-history");
const analysisResult = document.getElementById("analysis-result");
let analysisVideo = null;
let analysisBusy = false;
let analysisSubmitting = false;
let analysisLoading = false;
let analysisRefreshPending = false;
let displayedResultId = null;
let chosenResultId = null;
let resultRequest = 0;
let submissionError = null;
let analysisConfig = null;
const samplingMode = document.getElementById("analysis-sampling-mode");
const samplingFps = document.getElementById("analysis-fps");
const estimate = document.getElementById("analysis-estimate");

function updateAnalysisEstimate() {
  const custom = samplingMode.value === "fps";
  samplingFps.disabled = !custom || analysisSubmitting;
  let valid = Boolean(analysisVideo && analysisConfig?.available);
  let fps = Number(samplingFps.value);
  const duration = analysisVideo?.duration_seconds;
  const maxFrames = analysisConfig?.max_frames || 250;
  const maxFps = Number.isFinite(duration) && duration > 0
    ? Math.min(10, Math.floor(maxFrames / duration * 10 + 1e-8) / 10) : 10;
  samplingFps.max = maxFps;
  document.getElementById("analysis-fps-limit").textContent = maxFps.toFixed(1);
  if (Number.isFinite(fps) && fps > maxFps) {
    fps = maxFps;
    samplingFps.value = maxFps;
  }
  if (custom && (!Number.isFinite(fps) || fps < 0.1 || fps > maxFps || !Number.isFinite(duration))) valid = false;
  const count = custom ? Math.ceil(duration * fps - 1e-9) : (analysisConfig?.sample_frames || 8);
  if (valid && count > maxFrames) {
    valid = false;
    estimate.textContent = count + " samples exceeds the " + maxFrames + "-frame work limit. Lower the sampling rate.";
  } else if (custom && !valid && analysisConfig?.available) {
    estimate.textContent = "Enter a sampling rate between 0.1 and " + maxFps.toFixed(1) + " frames per second.";
  } else if (analysisVideo && analysisConfig) {
    const rate = analysisConfig.measured_inference_fps || 5.56;
    const seconds = count / rate;
    estimate.textContent = "Up to " + count + " sampled frames · approximately " + Math.ceil(seconds) +
      " s of model inference at the measured " + rate.toFixed(1) + " frames/s. Loading, decoding and saving masks add time. Maximum " + maxFrames + " frames per run.";
  }
  estimate.classList.toggle("error", Boolean(analysisVideo && analysisConfig?.available && !valid));
  runAnalysis.disabled = !valid || analysisBusy || analysisSubmitting;
  return valid;
}
samplingMode.addEventListener("change", updateAnalysisEstimate);
samplingFps.addEventListener("input", updateAnalysisEstimate);

async function analysisRequest(url, options = {}) {
  const response = await fetch(url, { cache: "no-store", ...options });
  if (!response.ok) {
    let detail = "Could not contact the analysis service.";
    try { detail = (await response.json()).detail || detail; } catch {}
    throw new Error(typeof detail === "string" ? detail : "The analysis request failed.");
  }
  return response.json();
}

function analysisNode(tag, text, className = "") {
  const element = document.createElement(tag);
  element.textContent = text;
  if (className) element.className = className;
  return element;
}

function analysisTime(seconds) {
  const tenths = Math.round(seconds * 10);
  return Math.floor(tenths / 600) + ":" + ((tenths % 600) / 10).toFixed(1).padStart(4, "0");
}

async function showAnalysisResult(run, videoId) {
  const requestId = ++resultRequest;
  const result = await analysisRequest(run.result_url);
  if (!analysisVideo || analysisVideo.id !== videoId || requestId !== resultRequest) return;
  displayedResultId = run.id;
  analysisResult.replaceChildren();
  const heading = analysisNode("p",
    result.samples.length + " sampled frames · " +
    result.processing_seconds.toFixed(1) + " s processing, including mask images (model loading excluded).");
  const note = analysisNode("p",
    "Unreviewed model predictions. Samples can miss animals; detections are not counts of distinct animals.", "muted");
  const link = analysisNode("a", "Download result JSON", "text-link");
  link.href = run.result_url;
  link.download = "sam3-" + run.id + ".json";
  const table = document.createElement("table");
  const head = document.createElement("thead");
  const header = document.createElement("tr");
  for (const text of ["Video time", "Model proposals"]) header.append(analysisNode("th", text));
  head.append(header);
  table.append(head);
  const body = document.createElement("tbody");
  for (const sample of result.samples) {
    const row = document.createElement("tr");
    row.append(analysisNode("td", analysisTime(sample.timestamp_s)));
    const counts = {};
    for (const object of sample.objects) counts[object.prompt] = (counts[object.prompt] || 0) + 1;
    row.append(analysisNode("td", Object.entries(counts).map(([prompt, count]) => prompt + ": " + count).join(" · ") || "No proposals"));
    body.append(row);
  }
  table.append(body);
  const review = window.createSegmentationReview(run, result);
  if (result.artifacts_version === 1) {
    const counts = document.createElement("details");
    counts.append(analysisNode("summary", "All sampled-frame proposal counts"), table);
    analysisResult.append(heading, note, link, review, counts);
  } else {
    analysisResult.append(heading, note, link, review, table);
  }
}

function renderAnalysisHistory(runs, videoId) {
  analysisHistory.replaceChildren();
  for (const run of runs) {
    const row = document.createElement("li");
    const label = new Date(run.created_at).toLocaleString() + " · " + run.status;
    if (run.status === "completed") {
      const button = analysisNode("button", label, "quiet");
      button.type = "button";
      button.addEventListener("click", async () => {
        chosenResultId = run.id;
        try { await showAnalysisResult(run, videoId); }
        catch (error) { analysisStatus.textContent = error.message; }
      });
      row.append(button);
    } else {
      row.append(analysisNode("span", label));
      if (run.error) row.append(analysisNode("p", run.error, "status error"));
    }
    analysisHistory.append(row);
  }
}

async function refreshAnalysis() {
  if (!analysisVideo) return;
  if (analysisLoading) { analysisRefreshPending = true; return; }
  analysisLoading = true;
  const videoId = analysisVideo.id;
  try {
    const [state, runs] = await Promise.all([
      analysisRequest("/api/analyses/status"),
      analysisRequest("/api/videos/" + videoId + "/analyses"),
    ]);
    if (!analysisVideo || analysisVideo.id !== videoId) return;
    analysisBusy = Boolean(state.active || state.active_species);
    analysisConfig = state;
    samplingMode.querySelector("option[value=fps]").disabled = !state.max_sampling_fps;
    if (!state.max_sampling_fps) samplingMode.value = "check";
    updateAnalysisEstimate();
    analysisStatus.classList.remove("error");
    if (!state.available) {
      analysisStatus.textContent = "SAM 3 is not configured on this server yet.";
    } else if (state.active_species) {
      analysisStatus.textContent = "Estimating a fish species. One model job can run at a time.";
    } else if (state.active) {
      const own = state.active.video_id === videoId;
      analysisStatus.textContent = (own ? "" : "Another video is being analysed. ") +
        state.active.phase + " · " + state.active.completed_frames + " / " + state.active.total_frames + " frames";
    } else {
      analysisStatus.textContent = submissionError || (runs[0]?.status === "failed" ? runs[0].error :
        runs[0]?.status === "completed" ? "Analysis completed. Results are saved." : "Ready. One analysis can run at a time.");
    }
    analysisProgress.hidden = !state.active;
    if (state.active) {
      analysisProgress.max = state.active.total_frames || 1;
      if (!state.active.completed_frames) analysisProgress.removeAttribute("value");
      else analysisProgress.value = state.active.completed_frames;
    }
    renderAnalysisHistory(runs, videoId);
    const latestCompleted = runs.find(run => run.status === "completed");
    if (latestCompleted && !chosenResultId && latestCompleted.id !== displayedResultId) await showAnalysisResult(latestCompleted, videoId);
  } catch (error) {
    if (analysisVideo?.id === videoId) {
      analysisStatus.textContent = error.message;
      analysisStatus.classList.add("error");
      runAnalysis.disabled = true;
    }
  } finally {
    analysisLoading = false;
    if (analysisRefreshPending) { analysisRefreshPending = false; refreshAnalysis(); }
  }
}

window.addEventListener("anemo:video-selected", event => {
  analysisVideo = event.detail;
  displayedResultId = null;
  chosenResultId = null;
  submissionError = null;
  resultRequest++;
  analysisPanel.hidden = false;
  analysisResult.replaceChildren();
  analysisHistory.replaceChildren();
  runAnalysis.disabled = true;
  refreshAnalysis();
});

runAnalysis.addEventListener("click", async () => {
  if (!analysisVideo || analysisBusy || analysisSubmitting || !updateAnalysisEstimate()) return;
  const videoId = analysisVideo.id;
  analysisSubmitting = true;
  submissionError = null;
  chosenResultId = null;
  runAnalysis.disabled = true;
  analysisStatus.textContent = "Starting SAM 3…";
  try {
    const sampling = samplingMode.value === "fps" ? { sampling_fps: Number(samplingFps.value) } : {};
    await analysisRequest("/api/videos/" + videoId + "/analyses", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(sampling),
    });
    if (analysisVideo?.id === videoId) {
      displayedResultId = null;
      analysisResult.replaceChildren();
    }
  } catch (error) {
    submissionError = error.message;
    analysisStatus.textContent = error.message;
    analysisStatus.classList.add("error");
  } finally {
    analysisSubmitting = false;
    await refreshAnalysis();
  }
});

document.getElementById("refresh-analysis").addEventListener("click", () => {
  refreshAnalysis();
  analysisResult.querySelector(".segmentation-review")?.refreshDecisions?.();
});
setInterval(() => { if (!document.hidden) refreshAnalysis(); }, 1500);
