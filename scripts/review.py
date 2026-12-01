"""Operate the local reviewer server and a free HTTPS tunnel (Linux/systemd)."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import Settings

STATE = ROOT / ".tools" / "review"
CLOUDFLARED = ROOT / ".tools" / "bin" / "cloudflared"
ENV_FILE = ROOT / ".env.review"
APP_UNIT = "anemo-video-review"
TUNNEL_UNIT = "anemo-video-tunnel"
BASE_URL = "http://127.0.0.1:8000"
CLOUDFLARED_VERSION = "2026.11.2"
CLOUDFLARED_SHA256 = "56f13335143ec0e22772963290683a84a04114a35ec64cbc794a4d39ff9bb8cf"


def settings():
    return Settings(_env_file=(ROOT / ".env", ENV_FILE))


def authorization():
    config = settings()
    password = config.reviewer_password
    if not password or len(password.get_secret_value()) < 20:
        raise RuntimeError("Run setup first. A strong reviewer password is required.")
    value = f"{config.reviewer_username}:{password.get_secret_value()}".encode()
    return "Basic " + base64.b64encode(value).decode()


def run(*args, check=True):
    return subprocess.run(args, cwd=ROOT, check=check)


def active(unit):
    return subprocess.run(
        ["systemctl", "--user", "is-active", "--quiet", unit],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode == 0


def setup():
    import platform

    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise RuntimeError("This setup targets the current Linux x86_64 home PC.")
    STATE.mkdir(parents=True, exist_ok=True)
    if not ENV_FILE.exists():
        # Exclusive creation and restrictive permissions; never print credentials.
        with open(ENV_FILE, "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as file:
            file.write(
                "# Local review credentials; never commit this file.\n"
                "REVIEWER_USERNAME=reviewer\n"
                f"REVIEWER_PASSWORD={secrets.token_urlsafe(24)}\n"
                "# Leave room for multipart framing under the tunnel request limit.\n"
                "MAX_UPLOAD_MB=90\n"
                "PREVIEW_TIMEOUT_SECONDS=75\n"
            )
    authorization()
    if not CLOUDFLARED.exists():
        url = f"https://github.com/cloudflare/cloudflared/releases/download/{CLOUDFLARED_VERSION}/cloudflared-linux-amd64"
        print(f"Downloading cloudflared {CLOUDFLARED_VERSION}...", flush=True)
        with urlopen(Request(url, headers={"User-Agent": "anemo-video-setup"}), timeout=60) as response:
            payload = response.read()
        if hashlib.sha256(payload).hexdigest() != CLOUDFLARED_SHA256:
            raise RuntimeError("cloudflared checksum did not match; binary was not installed.")
        CLOUDFLARED.parent.mkdir(parents=True, exist_ok=True)
        CLOUDFLARED.write_bytes(payload)
        CLOUDFLARED.chmod(0o755)
    elif hashlib.file_digest(CLOUDFLARED.open("rb"), "sha256").hexdigest() != CLOUDFLARED_SHA256:
        raise RuntimeError("Existing cloudflared does not match the pinned release.")
    print(f"Ready. Reviewer credentials are in {ENV_FILE}")


def start_unit(unit, command):
    run(
        "systemd-run", "--user", "--collect", "--service-type=exec",
        "--unit", unit, "--property=Restart=on-failure", "--property=RestartSec=3",
        "--property=TimeoutStopSec=45", "--property=UMask=0077",
        "--working-directory", str(ROOT), "--", *command,
    )


def protected_server_ready():
    for path in ["/", "/api/videos", "/static/app.js", "/docs"]:
        try:
            with urlopen(BASE_URL + path, timeout=5):
                raise RuntimeError(f"Refusing a tunnel: {path} is accessible without sign-in.")
        except HTTPError as exc:
            if exc.code != 401:
                raise RuntimeError(f"Expected authentication on {path}, got {exc.code}.") from exc
    with urlopen(
        Request(BASE_URL + "/api/videos/limits", headers={"Authorization": authorization()}), timeout=5
    ) as response:
        limits = json.load(response)
    if limits["max_file_bytes"] > 90 * 1024**2:
        raise RuntimeError("Set MAX_UPLOAD_MB to 90 or less in .env.review for this tunnel.")


def start(app_only=False):
    authorization()
    STATE.mkdir(parents=True, exist_ok=True)
    if not active(APP_UNIT):
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", 8000)) == 0:
                raise RuntimeError("Port 8000 is occupied. Stop the development server before starting review mode.")
        start_unit(APP_UNIT, [
            str(ROOT / ".venv" / "bin" / "python"), "-m", "uvicorn",
            "app.review:app", "--host", "127.0.0.1", "--port", "8000",
            "--workers", "1", "--limit-concurrency", "32",
            "--timeout-graceful-shutdown", "30",
            "--forwarded-allow-ips", "127.0.0.1",
        ])
    deadline = time.monotonic() + 20
    while True:
        try:
            protected_server_ready()
            break
        except URLError:
            if time.monotonic() >= deadline:
                raise RuntimeError("Review server did not start. Check its journal.")
            time.sleep(0.5)
    if app_only:
        print("Password-protected review server is ready at " + BASE_URL)
        return
    if not CLOUDFLARED.is_file():
        raise RuntimeError("Run setup to install cloudflared.")
    if not active(TUNNEL_UNIT):
        (STATE / "tunnel.log").unlink(missing_ok=True)
        start_unit(TUNNEL_UNIT, [
            "systemd-inhibit", "--what=sleep", "--mode=block",
            "--why=Anemo video review server",
            str(CLOUDFLARED), "tunnel", "--no-autoupdate",
            "--url", BASE_URL, "--protocol", "http2",
            "--logfile", str(STATE / "tunnel.log"),
        ])
    print("Tunnel started. Run status to see its HTTPS URL.")


def status():
    print("App:", "running" if active(APP_UNIT) else "stopped")
    tunnel_running = active(TUNNEL_UNIT)
    print("Tunnel:", "running" if tunnel_running else "stopped")
    log = STATE / "tunnel.log"
    if tunnel_running and log.exists():
        urls = re.findall(r"https://[a-z0-9-]+\.trycloudflare\.com", log.read_text())
        if urls:
            print("Review URL:", urls[-1])
    print("Username:", settings().reviewer_username)
    print("Password file:", ENV_FILE)
    print("These services survive terminal closure, but must be started again after logout/reboot.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["setup", "start", "stop", "status"])
    parser.add_argument("--app-only", action="store_true", help="Start locally without opening a tunnel.")
    args = parser.parse_args()
    if args.action == "setup":
        setup()
    elif args.action == "start":
        start(args.app_only)
    elif args.action == "stop":
        run("systemctl", "--user", "stop", TUNNEL_UNIT, APP_UNIT, check=False)
    else:
        status()


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(str(exc))
