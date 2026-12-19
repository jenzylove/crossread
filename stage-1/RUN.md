# Exposure service — stage 1

Build and start (one command, from this folder):

```sh
docker build -t exposure-stage1 . && docker run --rm -e PORT=8080 -p 8080:8080 -v exposure-stage1-data:/data exposure-stage1
```

- `PORT` selects the listening port (default 8080). `GET /health` answers `200` when ready.
- State is journaled to SQLite (WAL, `synchronous=FULL`) in `/data` before any response is
  sent, so it survives a hard kill; keep `/data` on a volume (declared as `VOLUME`).
- Without Docker: `PORT=8080 DATA_DIR=./data python3 app/main.py` (Python 3.12, stdlib only).
- Export format: `{"format": "exposure-1", ...}` (`GET /_test/export`, `POST /_test/import`).
