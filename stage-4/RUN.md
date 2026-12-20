# Exposure service — stage 4

Build and start (one command, from this folder):

```sh
docker build -t exposure-stage4 . && docker run --rm -e PORT=8080 -p 8080:8080 -v exposure-stage4-data:/data exposure-stage4
```

- `PORT` selects the listening port (default 8080). `GET /health` answers `200` when ready.
- `GET /dashboard` serves the operations dashboard (no token needed to load the page; the
  ops token is typed into it). The page loads nothing from any other host.
- State (including the full history needed for `as_of` and `known` reads) is journaled to SQLite
  (WAL, `synchronous=FULL`) in `/data` before any response is sent, so it survives a hard kill;
  keep `/data` on a volume (declared as `VOLUME`).
- Without Docker: `PORT=8080 DATA_DIR=./data python3 app/main.py` (Python 3.12, stdlib only).
- Stage 4 adds amendments and withdrawals of advisories, `since` on exploited flags, scans dated
  up to 14 days before the highest accepted day (late scans), `known` on `GET /exposures` and
  `GET /summary` (with `as_of`), and accepted risk (`POST /acceptances`, `accepted_until` on
  every exposure record).
- Export format: `{"format": "exposure-4", ...}` (`GET /_test/export`). `POST /_test/import`
  accepts `exposure-4`, the stage-3 `exposure-3`, the stage-2 `exposure-2` and the stage-1
  `exposure-1` documents. After any import of an earlier stage's document, a scan dated before
  the highest day the document records is `409 stale_time` and `known` must be at least that
  day; after a stage-1/2 import, `as_of` earlier than that day is also refused (422), because
  those exports carry no earlier history. An `exposure-3` or `exposure-4` import carries its
  whole history and has no `as_of` floor.
