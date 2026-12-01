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
  return Math.floor(seconds / 60) + ":" + (seconds % 60).toFixed(1).padStart(4, "0");
}

async function showAnalysisResult(run, videoId) {
  const requestId = ++resultRequest;
  const result = await analysisRequest(run.result_url);
  if (!analysisVideo || analysisVideo.id !== videoId || requestId !== resultRequest) return;
  displayedResultId = run.id;
  analysisResult.replaceChildren();
  const heading = analysisNode("p",
    result.samples.length + " sampled frames · " +
    result.processing_seconds.toFixed(1) + " s decoding and inference (model loading excluded).");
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
  analysisResult.append(heading, note, link, table);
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
    analysisBusy = Boolean(state.active);
    runAnalysis.disabled = analysisBusy || analysisSubmitting || !state.available;
    analysisStatus.classList.remove("error");
    if (!state.available) {
      analysisStatus.textContent = "SAM 3 is not configured on this server yet.";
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
  if (!analysisVideo || analysisBusy || analysisSubmitting) return;
  const videoId = analysisVideo.id;
  analysisSubmitting = true;
  submissionError = null;
  chosenResultId = null;
  runAnalysis.disabled = true;
  analysisStatus.textContent = "Starting SAM 3…";
  try {
    await analysisRequest("/api/videos/" + videoId + "/analyses", { method: "POST" });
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

document.getElementById("refresh-analysis").addEventListener("click", refreshAnalysis);
setInterval(() => { if (!document.hidden) refreshAnalysis(); }, 1500);
