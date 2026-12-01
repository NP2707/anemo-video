# Home-PC review deployment

The review server uses the same PostgreSQL records and upload directory as local
development. It binds to `127.0.0.1:8000`; only the app is exposed through HTTPS.
PostgreSQL and pgAdmin stay on localhost.

## Start and stop

On this Linux x86_64 PC, after the normal `uv sync --locked` and database setup:

```bash
uv run python scripts/review.py setup
# Stop the development uvicorn --reload process first (Ctrl+C in its terminal).
uv run python scripts/review.py start
uv run python scripts/review.py status
```

Setup downloads cloudflared 2026.11.2 from its official GitHub release, verifies
its SHA-256 checksum, and creates a random reviewer password in `.env.review`.
That file is created with owner-only permissions and is excluded from Git.
Keep the password out of the README, commits, and URLs. Share the review URL
and credentials privately with reviewers.

The browser asks for username `reviewer` and the password from `.env.review`.
Everyone using that shared login sees the same video library. This is a small
review deployment, not a separate-account system. Closing all browser windows
or using a private window is the simplest way to clear the browser login.

`start` refuses to open a tunnel unless the homepage, API, static files and
documentation reject anonymous requests and authenticated API access works.
The review entry point refuses to start without a password of at least
20 characters. All video routes, including direct original and preview links,
require authentication. Responses use `Cache-Control: private, no-store`;
cross-site browser uploads are rejected.

For a local check without opening a tunnel:

```bash
uv run python scripts/review.py start --app-only
```

The services run under the user systemd instance, survive closing the terminal,
and restart on process failure. The tunnel holds a sleep inhibitor while it is
running. Keep the PC powered on, connected to the Internet, and logged in.
These are transient services: after logout or reboot, run `start` again.
The Docker database must be running first: `docker compose up -d --wait`.

```bash
# Stop the tunnel and app, preserving the database and uploaded files.
uv run python scripts/review.py stop

# App/tunnel diagnostics (never put credentials in these commands).
journalctl --user -u anemo-video-review -u anemo-video-tunnel -n 50
```

To rotate access, stop the services, replace `REVIEWER_PASSWORD` in
`.env.review` with a new strong random password, and start again.

## Tunnel limits

[Cloudflare Quick Tunnels](https://developers.cloudflare.com/tunnel/get-started/quick-tunnels/)
need no account or API keys. The hostname changes whenever the tunnel process
starts again, and the service has no uptime guarantee. Run `status` for the
current URL. A stable submission URL will need a named tunnel and domain.

The review profile sets **90 MiB per video**, leaving headroom below Cloudflare's
[100 MB Free-plan request limit](https://developers.cloudflare.com/support/troubleshooting/http-status-codes/4xx-client-error/error-413/).
The browser reads this limit from the server. Ordinary development retains its
250 MiB default. Existing larger uploads remain saved and downloadable.

Review preview conversion has a 75-second deadline to leave headroom for media
inspection and the proxy's
[response timeout](https://developers.cloudflare.com/fundamentals/reference/connection-limits/).
Slow or difficult clips may need shortening. A background processing queue is a
future improvement if longer videos must be supported reliably.

Run exactly one application worker and use either development or review mode
at a time: admission and rate counters are process-local. Data persists through
app/tunnel restarts because the database volume and upload directory are retained;
it is not a backup against disk failure.
