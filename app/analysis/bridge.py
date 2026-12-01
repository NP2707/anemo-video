"""Persistent model process; FastAPI never imports GPU dependencies."""

import json
import os
from pathlib import Path
import selectors
import signal
import subprocess
import threading
import time

from app.config import PROJECT_DIR, Settings


class WorkerError(Exception):
    pass


class Sam3Worker:
    worker_script = PROJECT_DIR / "app/analysis/worker.py"
    model_label = "SAM 3"
    log_name = "worker.log"

    @property
    def timeout_seconds(self):
        return self.settings.analysis_timeout_seconds

    def __init__(self, settings: Settings):
        self.settings = settings
        self.process = None
        self.log = None
        self.buffer = b""
        self.process_lock = threading.Lock()

    @property
    def available(self):
        return self.settings.analysis_python.is_file()

    def _start(self):
        with self.process_lock:
            if self.process is not None and self.process.poll() is None:
                return self.process
            self.settings.analysis_log_dir.mkdir(parents=True, exist_ok=True)
            log_path = self.settings.analysis_log_dir / self.log_name
            if log_path.exists() and log_path.stat().st_size > 2 * 1024**2:
                log_path.replace(log_path.with_suffix(".previous.log"))
            if self.log:
                self.log.close()
            self.log = log_path.open("ab")
            log_path.chmod(0o600)
            env = os.environ.copy()
            env["HF_HUB_CACHE"] = str(self.settings.analysis_model_cache)
            env["HF_HUB_OFFLINE"] = "1"
            env["HF_HUB_DISABLE_TELEMETRY"] = "1"
            env["TOKENIZERS_PARALLELISM"] = "false"
            env["OMP_NUM_THREADS"] = "2"
            self.process = subprocess.Popen(
                [str(self.settings.analysis_python), "-u", str(self.worker_script)],
                cwd=PROJECT_DIR, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=self.log, start_new_session=True,
            )
            self.buffer = b""
            return self.process

    def stop(self):
        with self.process_lock:
            process, self.process = self.process, None
            if process is not None:
                if process.poll() is None:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                process.wait(timeout=10)
                process.stdin.close()
                process.stdout.close()
            if self.log:
                self.log.close()
                self.log = None

    def run(self, job: dict, progress, stopped: threading.Event) -> dict:
        if stopped.is_set():
            raise WorkerError("Analysis was interrupted by a server restart. Please retry.")
        process = self._start()
        deadline = time.monotonic() + self.timeout_seconds
        try:
            process.stdin.write((json.dumps(job) + "\n").encode())
            process.stdin.flush()
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    if stopped.is_set():
                        raise WorkerError("Analysis was interrupted by a server restart. Please retry.")
                    if time.monotonic() >= deadline:
                        raise WorkerError(f"{self.model_label} reached the analysis time limit. Please retry.")
                    if b"\n" not in self.buffer:
                        if not selector.select(timeout=0.25):
                            continue
                        chunk = os.read(process.stdout.fileno(), 65536)
                        if not chunk:
                            raise WorkerError(f"{self.model_label} stopped unexpectedly. Please retry.")
                        self.buffer += chunk
                        if len(self.buffer) > 8 * 1024**2:
                            raise WorkerError(f"{self.model_label} returned too much result data.")
                        continue
                    line, self.buffer = self.buffer.split(b"\n", 1)
                    event = json.loads(line)
                    if event.get("type") == "ready":
                        continue
                    if event.get("id") != job["id"]:
                        raise WorkerError(f"{self.model_label} returned an unexpected job response.")
                    kind = event.get("type")
                    if kind == "progress":
                        progress(event)
                    elif kind == "result":
                        return event["result"]
                    elif kind == "error":
                        self.log.write(line + b"\n")
                        self.log.flush()
                        raise WorkerError(f"{self.model_label} could not finish this analysis. Please retry; the server log has details.")
                    else:
                        raise WorkerError(f"{self.model_label} returned an invalid response.")
        except Exception:
            self.stop()
            raise
