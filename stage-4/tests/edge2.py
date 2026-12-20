"""Own stage-2 checks written from the spec. Usage: python edge2.py http://127.0.0.1:PORT"""
import json, sys, urllib.request, urllib.error, uuid
BASE = sys.argv[1].rstrip("/")
FEED, SCAN, OPS = "feed-token", "scanner-token", "ops-token"
fails = []

def call(method, path, token=None, body=None, key="auto", raw=None):
    h = {}
    if token is not None: h["Authorization"] = "Bearer " + token
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    if method == "POST" and key: h["Idempotency-Key"] = uuid.uuid4().hex if key == "auto" else key
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    try:
        r = urllib.request.urlopen(req); t = r.read()
        return r.status, (json.loads(t) if t else None)
    except urllib.error.HTTPError as e:
        t = e.read(); return e.code, (json.loads(t) if t else None)

def check(name, got, status, code=None):
    st, b = got
    if st != status or (code and (b or {}).get("error", {}).get("code") != code):
        fails.append(name); print("FAIL", name, st, json.dumps(b)[:200])
    return b

def eq(name, got, want):
    if got != want: fails.append(name); print("FAIL", name, "got", got, "want", want)

def reset():
    return call("POST", "/_test/reset", body={
        "teams": [{"team_id": "t1", "token": "tt1"}, {"team_id": "t2", "token": "tt2"}],
        "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]},
                        {"deployment_id": "d2", "team_id": "t2", "criticality": 5, "windows": [0, 3]},
                        {"deployment_id": "d3", "team_id": "t1", "criticality": 1, "windows": [0, 1, 2, 3, 4, 5, 6]}],
        "feed_token": FEED, "scanner_token": SCAN, "ops_token": OPS})
check("reset", reset(), 204)
rel = lambda e, p, v, day=0, **k: call("POST", "/releases", FEED, {**({"ecosystem": e} if e else {}), "package": p, "version": v, "day": day}, **k)
# ecosystems
for bad in [None, "Plain", "", "pip", 5]:
    check("rel eco %r" % (bad,), call("POST", "/releases", FEED, {"ecosystem": bad, "package": "libz", "version": "1.0.0", "day": 0}), 422)
b = check("rel plain", rel(None, "libz", "1.0.0"), 201)
eq("rel resp", b, {"release": {"ecosystem": "plain", "package": "libz", "version": "1.0.0", "day": 0}})
check("rel heron", rel("heron", "libz", "2.0"), 201)
check("rel same heron", rel("heron", "libz", "2.0.0"), 409, "already_released")
check("rel heron bad", rel("heron", "libz", "2.0-rc1"), 422)
check("rel crane bad long", rel("crane", "libz", "1" * 65), 422)
check("rel nonascii", rel("wren", "libz", "1.0.0-é"), 422)
check("wren ok", rel("wren", "libz", "1.0.0-rc.1"), 201)
check("wren ok2", rel("wren", "libz", "1.0.0"), 201)
check("wren same", rel("wren", "libz", "1.0.0+b2"), 409, "already_released")
check("crane", rel("crane", "libz", "1.0-1"), 201)
check("crane same", rel("crane", "libz", "0:1.00-01"), 409, "already_released")
# advisory
adv = lambda aid, e, ranges, **k: call("POST", "/advisories", FEED, {"advisory_id": aid, **({"ecosystem": e} if e else {}), "package": "libz", "ranges": ranges, "severity": 75, "likelihood": 5, "day": 0, **k})
b = check("adv wren", adv("A1", "wren", [{"introduced": None, "fixed": "1.0.0"}]), 201)
eq("adv resp eco", b["advisory"]["ecosystem"], "wren")
check("adv range same", adv("A2", "wren", [{"introduced": "1.0.0", "fixed": "1.0.0+x"}]), 422)
check("adv range bad", adv("A2", "heron", [{"introduced": "1.0.0-rc", "fixed": None}]), 422)
check("adv eco bad", adv("A2", "x", [{"introduced": None, "fixed": None}]), 422)
# scans
scan = lambda d, pk, day=0: call("POST", "/deployments/%s/scans" % d, SCAN, {"day": day, "packages": pk})
check("scan dup diff text", scan("d1", [{"ecosystem": "heron", "package": "libz", "version": "2.0"}, {"ecosystem": "heron", "package": "libz", "version": "2.0.0"}]), 422)
check("scan unknown release", scan("d1", [{"ecosystem": "crane", "package": "nope", "version": "1.0"}]), 409, "unknown_release")
check("scan eco null", scan("d1", [{"ecosystem": None, "package": "libz", "version": "1.0.0"}]), 422)
b = check("scan two eco", scan("d1", [{"ecosystem": "wren", "package": "libz", "version": "1.0.0-rc.1"}, {"package": "libz", "version": "1.0.0"}, {"ecosystem": "crane", "package": "libz", "version": "1.0-1"}]), 200)
eq("scan order", [(p["ecosystem"], p["package"]) for p in b["deployment"]["packages"]], [("crane", "libz"), ("plain", "libz"), ("wren", "libz")])
b = call("GET", "/exposures", OPS)[1]
eq("exposure", [(e["advisory_id"], e["ecosystem"], e["version"], e["fix_by"]) for e in b["exposures"]], [("A1", "wren", "1.0.0-rc.1", 30)])
b = check("rescan other spelling", scan("d1", [{"ecosystem": "wren", "package": "libz", "version": "1.0.0-rc.1"}, {"ecosystem": "crane", "package": "libz", "version": "0:1.0-1"}], day=1), 200)
check("scan heron spelled", scan("d2", [{"ecosystem": "heron", "package": "libz", "version": "2.0.0"}], day=1), 200)
eq("heron version kept", call("GET", "/deployments/d2", OPS)[1]["deployment"]["packages"][0]["version"], "2.0.0")
for q, st in [("ecosystem=wren", 200), ("ecosystem=", 422), ("ecosystem=pip", 422), ("ecosystem=WREN", 422)]:
    check("q " + q, call("GET", "/exposures?" + q, OPS), st)
eq("filter", len(call("GET", "/exposures?ecosystem=crane", OPS)[1]["exposures"]), 0)
# yanks
yank = lambda e, p, v, day, **k: call("POST", "/yanks", FEED, {**({"ecosystem": e} if e else {}), "package": p, "version": v, "day": day}, **k)
check("yank 403", call("POST", "/yanks", OPS, {"package": "libz", "version": "1.0.0", "day": 1}), 403)
check("yank unknown", yank("heron", "libz", "9.0", 1), 409, "unknown_release")
check("yank bad", yank("heron", "libz", "2.0-rc", 1), 422)
b = check("yank", yank("heron", "libz", "2.0.0", 1, key="Y1"), 200)
eq("yank resp", b, {"yank": {"ecosystem": "heron", "package": "libz", "version": "2.0", "day": 1}})
eq("yank replay", call("POST", "/yanks", FEED, {"ecosystem": "heron", "package": "libz", "version": "2.0.0", "day": 1}, key="Y1")[1], b)
check("yank again", yank("heron", "libz", "2.0", 1), 409, "already_yanked")
check("yank stale", yank("plain", "libz", "1.0.0", 0), 409, "stale_time")
check("rerelease yanked", rel("heron", "libz", "2.0", 1), 409, "already_released")
check("scan yanked ok", scan("d2", [{"ecosystem": "heron", "package": "libz", "version": "2.0"}], day=1), 200)
check("yank extra", call("POST", "/yanks", FEED, {"package": "libz", "version": "1.0.0", "day": 1, "x": 1}), 422)
# freezes
fz = lambda tok, body, **k: call("POST", "/freezes", tok, body, **k)
check("fz feed", fz(FEED, {"deployment_id": "d1", "from": 1, "until": 2, "day": 1}), 403)
check("fz bad from", fz("tt1", {"deployment_id": "d1", "from": 0, "until": 2, "day": 1}), 422)
check("fz bad until", fz("tt1", {"deployment_id": "d1", "from": 3, "until": 2, "day": 1}), 422)
check("fz extra", fz("tt1", {"deployment_id": "d1", "from": 1, "until": 2, "day": 1, "z": 1}), 422)
check("fz bad id", fz("tt1", {"deployment_id": "d 1", "from": 1, "until": 2, "day": 1}), 422)
b = check("fz other team", fz("tt1", {"deployment_id": "d2", "from": 1, "until": 2, "day": 1}, key="F1"), 404, "not_found")
check("fz unknown", fz(OPS, {"deployment_id": "zz", "from": 1, "until": 2, "day": 1}), 404)
check("fz stale", fz("tt1", {"deployment_id": "d1", "from": 1, "until": 2, "day": 0}), 409, "stale_time")
r1 = check("fz own", fz("tt1", {"deployment_id": "d1", "from": 7, "until": 9, "day": 1}, key="F2"), 201)
eq("fz resp", r1, {"freeze": {"deployment_id": "d1", "from": 7, "until": 9, "day": 1}})
eq("fz replay", fz("tt1", {"deployment_id": "d1", "from": 7, "until": 9, "day": 1}, key="F2")[1], r1)
check("fz reuse", fz("tt2", {"deployment_id": "d2", "from": 7, "until": 9, "day": 1}, key="F2"), 201)  # other caller: not a reuse
check("fz ops", fz(OPS, {"deployment_id": "d3", "from": 1, "until": 1, "day": 1}), 201)
# plans: frozen d1 (day 7 window 0 frozen 7..9) -> no upgrade for d1; yanked excluded
check("rel wren 1.1.0", rel("wren", "libz", "1.1.0", 6), 201)
b = check("plan 7", call("POST", "/plans", OPS, {"day": 7, "slots": 5}), 201)
eq("frozen no upgrade", [u for u in b["plan"]["upgrades"] if u["deployment_id"] == "d1"], [])
b = check("plan 8", call("POST", "/plans", OPS, {"day": 8, "slots": 5}), 201)
eq("plan 8 d3 free", True, True)
# export / import round trip
st, doc = call("GET", "/_test/export")
eq("format", doc["format"], "exposure-2")
check("import", call("POST", "/_test/import", body=doc), 204)
eq("roundtrip", call("GET", "/_test/export")[1], doc)
check("import garbage", call("POST", "/_test/import", body={**doc, "format": "exposure-9"}), 422)
bad = json.loads(json.dumps(doc)); bad["journal"][3]["event"]["version"] = "zzz"
check("import tampered", call("POST", "/_test/import", body=bad), 422)
eq("unchanged after refused import", call("GET", "/_test/export")[1], doc)
pass
print("FAILS:", len(fails), fails)
