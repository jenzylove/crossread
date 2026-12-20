# Exposure service — stage 3

Build and start (one command, from this folder):

```sh
docker build -t exposure-stage3 . && docker run --rm -e PORT=8080 -p 8080:8080 -v exposure-stage3-data:/data exposure-stage3
```

- `PORT` selects the listening port (default 8080). `GET /health` answers `200` when ready.
- `GET /dashboard` serves the operations dashboard (no token needed to load the page; the
  ops token is typed into it). The page loads nothing from any other host.
- State (including the full history needed for `as_of` reads) is journaled to SQLite (WAL,
  `synchronous=FULL`) in `/data` before any response is sent, so it survives a hard kill;
  keep `/data` on a volume (declared as `VOLUME`).
- Without Docker: `PORT=8080 DATA_DIR=./data python3 app/main.py` (Python 3.12, stdlib only).
- Export format: `{"format": "exposure-3", ...}` (`GET /_test/export`). `POST /_test/import`
  accepts `exposure-3`, the stage-2 `exposure-2` and the stage-1 `exposure-1` documents.
  After a stage-1/2 import, `as_of` earlier than the document's recorded day is refused (422),
  because those exports carry no earlier history. An `exposure-3` import carries its whole
  history and has no such floor.
