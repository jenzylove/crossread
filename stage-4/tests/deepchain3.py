"""Own deep-chain fleets. Usage: python deepchain3.py http://127.0.0.1:PORT [maxn]
Chain c00..c(n-1); closing c00 forces every package to move.  Variants of the version sets:
 plain: V compatible 2.j (need next >= 2.0.0), D decoys 1.d (need next < 2.0.0)
 ladder: 2.j needs next >= 2.j;  decoys 1.d need next < 1.d-ish
 mixed: 2.j needs next in [2.0.0, 2.(j+2)) , decoys need next < 2.0.0
 short: slots too small for the whole chain (no set exists)"""
import json, sys, time, urllib.request, urllib.error, uuid
BASE = sys.argv[1].rstrip("/"); MAXN = int(sys.argv[2]) if len(sys.argv) > 2 else 12
F, S, O = "feed-token", "scanner-token", "ops-token"
def call(m, p, tok=None, body=None):
    h = {"Authorization": "Bearer " + tok} if tok else {}
    if m == "POST": h["Idempotency-Key"] = uuid.uuid4().hex
    r = urllib.request.Request(BASE + p, data=json.dumps(body).encode() if body is not None else None, method=m, headers=h)
    try:
        x = urllib.request.urlopen(r); t = x.read(); return x.status, json.loads(t) if t else None
    except urllib.error.HTTPError as e:
        t = e.read(); return e.code, json.loads(t) if t else None
R = lambda q, a, b: {"package": q, "range": {"introduced": a, "fixed": b}}
bad = 0
for variant in ["plain", "ladder", "mixed", "short"]:
    for n in range(3, MAXN + 1):
        for V, D in [(2, 0), (4, 2), (8, 6), (12, 8), (20, 10)]:
            assert call("POST", "/_test/reset", body={"teams": [{"team_id": "t", "token": "tt"}], "deployments": [{"deployment_id": "d1", "team_id": "t", "criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6]}], "feed_token": F, "scanner_token": S, "ops_token": O})[0] == 204
            names = ["c%02d" % i for i in range(n)]
            def rel(p, v, req): assert call("POST", "/releases", F, {"ecosystem": "wren", "package": p, "version": v, "day": 0, "requires": req})[0] == 201, (p, v)
            for i, p in enumerate(names):
                nxt = names[i + 1] if i + 1 < n else None
                rel(p, "1.0.0", [R(nxt, None, "2.0.0")] if nxt else [])
                for d in range(1, D + 1):
                    rel(p, "1.%d.0" % d, [R(nxt, None, "2.0.0") if variant != "ladder" else R(nxt, None, "1.%d.0" % d)] if nxt else [])
                for v in range(V):
                    if variant == "ladder": rq = R(nxt, "2.%d.0" % v, None)
                    elif variant == "mixed": rq = R(nxt, "2.0.0", "2.%d.0" % (v + 2))
                    else: rq = R(nxt, "2.0.0", None)
                    rel(p, "2.%d.0" % v, [rq] if nxt else [])
            assert call("POST", "/advisories", F, {"advisory_id": "A1", "ecosystem": "wren", "package": names[0], "ranges": [{"introduced": None, "fixed": "2.0.0"}], "severity": 99, "likelihood": 1, "day": 0})[0] == 201
            assert call("POST", "/deployments/d1/scans", S, {"day": 0, "packages": [{"ecosystem": "wren", "package": p, "version": "1.0.0"} for p in names]})[0] == 200
            slots = n + 2 if variant != "short" else max(1, n - 2)
            t = time.monotonic(); r = call("POST", "/plans", O, {"day": 1, "slots": slots}); dt = time.monotonic() - t
            got = [(u["package"], u["version"]) for u in r[1]["plan"]["upgrades"]] if r[0] == 201 else r
            want = [(p, "2.0.0") for p in names] if variant != "short" else []
            if variant == "mixed" and want: want = [(p, "2.0.0") for p in names]
            ok = got == want and dt < 1.0
            if not ok: bad += 1; print("BAD", variant, n, V, D, round(dt, 2), str(got)[:150])
        print(variant, "n=%d done" % n, flush=True)
print("bad", bad)
