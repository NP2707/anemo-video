"use strict";

const byId = (id) => document.getElementById(id);
const input = byId("video-files");
const uploadButton = byId("upload-button");
const summary = byId("upload-summary");
const queueElement = byId("upload-queue");
const player = byId("video-player");
const list = byId("video-list");
let limits = null;
let queue = [];
let busy = false;
let videos = [];
let selected = null;
let pageOffset = 0;
let loadingLibrary = false;
let refreshPending = false;

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function size(bytes) {
  if (bytes < 1024) return bytes + " B";
  if (bytes < 1024 ** 2) return (bytes / 1024).toFixed(1) + " KiB";
  if (bytes < 1024 ** 3) return (bytes / 1024 ** 2).toFixed(1) + " MiB";
  return (bytes / 1024 ** 3).toFixed(1) + " GiB";
}

function duration(seconds) {
  if (seconds === null || !Number.isFinite(seconds)) return "Duration unavailable";
  const whole = Math.floor(seconds);
  return Math.floor(whole / 60) + ":" + String(whole % 60).padStart(2, "0");
}

function say(message, error = false) {
  summary.textContent = message;
  summary.classList.toggle("error", error);
}

async function requestJSON(url) {
  const response = await fetch(url, { cache: "no-store" });
  if (!response.ok) throw new Error("Request failed");
  return response.json();
}

function controls() {
  const pending = queue.filter((item) => item.state === "queued").length;
  uploadButton.disabled = busy || !limits || !pending;
  uploadButton.textContent = busy ? "Uploading…" : pending ? "Upload " + pending + (pending === 1 ? " video" : " videos") : "Upload videos";
  input.disabled = busy || !limits;
  byId("clear-queue").disabled = busy;
}

function renderQueue() {
  queueElement.replaceChildren();
  byId("queue-header").hidden = !queue.length;
  for (const item of queue) {
    const row = node("li", "queue-item");
    const line = node("div", "queue-line");
    const description = node("div");
    description.append(node("p", "file-name", item.file.name));
    const message = node("p", "queue-message");
    description.append(message);
    line.append(description);
    const retry = node("button", "quiet", "Retry");
    retry.type = "button";
    retry.hidden = true;
    retry.addEventListener("click", () => {
      if (busy) return;
      item.state = "queued";
      item.message = "Waiting · " + size(item.file.size);
      item.progress = 0;
      paint(item);
      controls();
      startUploads();
    });
    line.append(retry);
    const progress = document.createElement("progress");
    progress.max = 100;
    progress.value = 0;
    progress.setAttribute("aria-label", "Upload progress for " + item.file.name);
    row.append(line, progress);
    queueElement.append(row);
    item.elements = { row, message, progress, retry };
    paint(item);
  }
  controls();
}

function paint(item) {
  if (!item.elements) return;
  const { row, message, progress, retry } = item.elements;
  row.className = "queue-item " + item.state;
  message.textContent = item.message;
  progress.hidden = item.state === "error" || item.state === "done";
  if (item.state === "processing") progress.removeAttribute("value");
  else progress.value = item.progress;
  retry.hidden = !(item.state === "error" && item.retryable);
  retry.disabled = busy;
}

function chooseFiles(fileList) {
  if (!limits || busy) return;
  const files = Array.from(fileList);
  if (!files.length) return;
  if (files.length > limits.max_batch_files) {
    say("Choose up to " + limits.max_batch_files + " videos at a time.", true);
    input.value = "";
    return;
  }
  const eligible = files.filter((file) => file.size <= limits.max_file_bytes);
  if (eligible.reduce((total, file) => total + file.size, 0) > limits.max_batch_bytes) {
    say("Choose no more than " + size(limits.max_batch_bytes) + " in one batch.", true);
    input.value = "";
    return;
  }
  queue = files.map((file) => {
    const error = file.size === 0 ? "This file is empty." : file.size > limits.max_file_bytes ? "Too large. Maximum " + size(limits.max_file_bytes) + " per video." : null;
    return {
      file, state: error ? "error" : "queued", progress: 0,
      message: error || "Waiting · " + size(file.size), retryable: false, video: null,
    };
  });
  input.value = "";
  say("Ready when you are. Each video is saved separately.");
  renderQueue();
}

function uploadOne(item) {
  return new Promise((resolve) => {
    const xhr = new XMLHttpRequest();
    item.state = "uploading";
    item.message = "Uploading…";
    paint(item);
    const fail = (message, retryable) => {
      item.state = "error";
      item.message = message;
      item.retryable = retryable;
      paint(item);
      resolve();
    };
    xhr.open("POST", "/api/videos");
    xhr.responseType = "json";
    xhr.timeout = 600000;
    xhr.upload.addEventListener("progress", (event) => {
      if (!event.lengthComputable) return;
      item.progress = Math.round(event.loaded / event.total * 100);
      item.state = item.progress >= 100 ? "processing" : "uploading";
      item.message = item.progress >= 100 ? "Preparing playback…" : "Uploading · " + item.progress + "%";
      paint(item);
    });
    xhr.addEventListener("load", () => {
      if (xhr.status === 201 && xhr.response && xhr.response.id) {
        item.state = "done";
        item.message = "Saved · ready to play";
        item.progress = 100;
        item.video = xhr.response;
        paint(item);
        resolve();
      } else {
        const detail = xhr.response && xhr.response.detail;
        fail(typeof detail === "string" ? detail : "The server could not accept this video.", xhr.status === 429 || xhr.status >= 500);
      }
    });
    xhr.addEventListener("error", () => fail("Connection lost. Refresh the saved list before retrying.", true));
    xhr.addEventListener("timeout", () => fail("The upload timed out. Refresh the saved list before retrying.", true));
    xhr.addEventListener("abort", () => fail("Upload cancelled.", true));
    const form = new FormData();
    form.append("file", item.file);
    xhr.send(form);
  });
}

async function startUploads() {
  if (busy) return;
  const pending = queue.filter((item) => item.state === "queued");
  if (!pending.length) return;
  busy = true;
  controls();
  queue.forEach(paint);
  say("Keep this page open while your videos upload.");
  let index = 0;
  async function worker() {
    while (index < pending.length) {
      const item = pending[index++];
      await uploadOne(item);
    }
  }
  try {
    await Promise.all(Array.from({ length: Math.min(limits.parallel_uploads, pending.length) }, worker));
  } finally {
    busy = false;
    queue.forEach(paint);
    controls();
  }
  const saved = queue.filter((item) => item.state === "done").length;
  const failed = queue.filter((item) => item.state === "error").length;
  say(saved + (saved === 1 ? " video saved." : " videos saved.") + (failed ? " " + failed + (failed === 1 ? " file failed." : " files failed.") : ""), failed > 0);
  await loadLibrary(true);
  if (!selected) {
    const first = pending.find((item) => item.video);
    if (first) selectVideo(first.video);
  }
}

function renderLibrary() {
  list.replaceChildren();
  for (const video of videos) {
    const button = node("button", "video-select");
    button.type = "button";
    button.setAttribute("aria-pressed", String(selected && selected.id === video.id || false));
    button.append(
      node("span", "file-name", video.filename),
      node("span", "muted", duration(video.duration_seconds) + " · " + size(video.size_bytes)),
    );
    button.addEventListener("click", () => selectVideo(video));
    const item = document.createElement("li");
    item.append(button);
    list.append(item);
  }
}

async function loadLibrary(reset = false) {
  if (loadingLibrary) {
    if (reset) refreshPending = true;
    return;
  }
  loadingLibrary = true;
  byId("refresh-library").disabled = true;
  byId("load-more").disabled = true;
  const status = byId("library-status");
  status.classList.remove("error");
  try {
    const offset = reset ? 0 : pageOffset;
    const batch = await requestJSON("/api/videos?limit=50&offset=" + offset);
    videos = reset ? batch : [...videos, ...batch.filter((video) => !videos.some((old) => old.id === video.id))];
    pageOffset = offset + batch.length;
    renderLibrary();
    status.textContent = videos.length ? "Your uploads are saved here." : "Your uploaded videos will appear here.";
    byId("load-more").hidden = batch.length < 50;
  } catch {
    status.textContent = "Could not load saved videos. Use Refresh to try again.";
    status.classList.add("error");
  } finally {
    loadingLibrary = false;
    byId("refresh-library").disabled = false;
    byId("load-more").disabled = false;
    if (refreshPending) { refreshPending = false; await loadLibrary(true); }
  }
}

function selectVideo(video) {
  if (selected && selected.id === video.id && player.getAttribute("src")) return;
  selected = video;
  window.dispatchEvent(new CustomEvent("anemo:video-selected", { detail: video }));
  try { localStorage.setItem("anemo.selected-video", video.id); } catch {}
  byId("player-empty").hidden = true;
  byId("video-details").hidden = false;
  player.hidden = false;
  byId("video-name").textContent = video.filename;
  byId("video-metadata").textContent = duration(video.duration_seconds) + " · " + video.width + " × " + video.height + " · " + size(video.size_bytes);
  byId("download-original").href = video.file_url;
  byId("download-original").download = video.filename;
  byId("retry-playback").hidden = true;
  byId("playback-status").textContent = "Loading preview…";
  byId("playback-status").classList.remove("error");
  player.src = video.playback_url;
  player.load();
  renderLibrary();
}

async function initialise() {
  input.disabled = true;
  try {
    limits = await requestJSON("/api/videos/limits");
    byId("upload-limits").textContent = "Up to " + limits.max_batch_files + " videos · " + size(limits.max_file_bytes) + " each · " + size(limits.max_batch_bytes) + " per batch · " + Math.floor(limits.max_duration_seconds / 60) + " minutes per video";
    controls();
  } catch {
    byId("upload-limits").textContent = "Could not connect to the server. Refresh the page to try again.";
  }
  await loadLibrary(true);
  let remembered = null;
  try { remembered = localStorage.getItem("anemo.selected-video"); } catch {}
  if (remembered) {
    const video = videos.find((item) => item.id === remembered);
    if (video) selectVideo(video);
    else {
      try { selectVideo(await requestJSON("/api/videos/" + encodeURIComponent(remembered))); } catch {}
    }
  }
}

input.addEventListener("change", () => chooseFiles(input.files));
uploadButton.addEventListener("click", startUploads);
byId("clear-queue").addEventListener("click", () => {
  if (busy) return;
  queue = [];
  renderQueue();
  say("");
});
byId("refresh-library").addEventListener("click", () => loadLibrary(true));
byId("load-more").addEventListener("click", () => loadLibrary());
byId("retry-playback").addEventListener("click", () => {
  byId("playback-status").textContent = "Loading preview…";
  byId("playback-status").classList.remove("error");
  byId("retry-playback").hidden = true;
  player.load();
});
player.addEventListener("loadedmetadata", () => {
  byId("playback-status").textContent = "";
  byId("retry-playback").hidden = true;
});
player.addEventListener("error", () => {
  byId("playback-status").textContent = "Playback is unavailable. Retry, or download the original video.";
  byId("playback-status").classList.add("error");
  byId("retry-playback").hidden = false;
});
const dropArea = byId("drop-area");
for (const eventName of ["dragenter", "dragover"]) {
  dropArea.addEventListener(eventName, (event) => {
    event.preventDefault();
    if (!busy) dropArea.classList.add("drag-over");
  });
}
dropArea.addEventListener("dragleave", () => dropArea.classList.remove("drag-over"));
dropArea.addEventListener("drop", (event) => {
  event.preventDefault();
  dropArea.classList.remove("drag-over");
  chooseFiles(event.dataTransfer.files);
});
window.addEventListener("beforeunload", (event) => {
  if (busy) { event.preventDefault(); event.returnValue = ""; }
});
initialise();
