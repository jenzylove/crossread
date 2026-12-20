# Exposure service — stage 2

Build and start (one command, from this folder):

```sh
docker build -t exposure-stage2 . && docker run --rm -e PORT=8080 -p 8080:8080 -v exposure-stage2-data:/data exposure-stage2
```

- `PORT` selects the listening port (default 8080). `GET /health` answers `200` when ready.
- `GET /dashboard` serves the operations dashboard (no token needed to load the page; the
  ops token is typed into it). The page loads nothing from any other host.
- State is journaled to SQLite (WAL, `synchronous=FULL`) in `/data` before any response is
  sent, so it survives a hard kill; keep `/data` on a volume (declared as `VOLUME`).
- Without Docker: `PORT=8080 DATA_DIR=./data python3 app/main.py` (Python 3.12, stdlib only).
- Export format: `{"format": "exposure-2", ...}` (`GET /_test/export`). `POST /_test/import`
  accepts `exposure-2` and the stage-1 `exposure-1` documents.
