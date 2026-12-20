"""Own stage-3 checks written from the spec. Usage: python edge3.py http://127.0.0.1:PORT"""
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

check("reset", call("POST", "/_test/reset", body={
    "teams": [{"team_id": "t1", "token": "tt1"}, {"team_id": "t2", "token": "tt2"}],
    "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]},
                    {"deployment_id": "d2", "team_id": "t2", "criticality": 5, "windows": [1]}],
    "feed_token": FEED, "scanner_token": SCAN, "ops_token": OPS}), 204)
rel = lambda p, v, day=0, eco="wren", **k: call("POST", "/releases", FEED, {"ecosystem": eco, "package": p, "version": v, "day": day, **k})
R = lambda p, a=None, f=None: {"package": p, "range": {"introduced": a, "fixed": f}}
# requires validation
check("req not list", rel("api", "1.0.0", requires=None), 422)
check("req 11", rel("api", "1.0.0", requires=[R("p%d" % i) for i in range(11)]), 422)
check("req self", rel("api", "1.0.0", requires=[R("api")]), 422)
check("req dup", rel("api", "1.0.0", requires=[R("libz"), R("libz", "1.0.0")]), 422)
check("req extra key", rel("api", "1.0.0", requires=[{**R("libz"), "x": 1}]), 422)
check("req eco field", rel("api", "1.0.0", requires=[{**R("libz"), "ecosystem": "wren"}]), 422)
check("req missing range key", rel("api", "1.0.0", requires=[{"package": "libz", "range": {"introduced": None}}]), 422)
check("req range eq", rel("api", "1.0.0", requires=[R("libz", "1.0.0", "1.0.0")]), 422)
check("req bad version", rel("api", "1.0.0", requires=[R("libz", "1.0", None)]), 422)
check("req bad name", rel("api", "1.0.0", requires=[R("Libz")]), 422)
b = check("rel none", rel("libz", "1.0.0"), 201); eq("requires []", b["release"]["requires"], [])
check("rel libz2", rel("libz", "1.1.0"), 201)
check("rel libz3", rel("libz", "2.0.0"), 201)
reqs = [R("libz", "1.0.0", "2.0.0"), R("base")]
b = check("rel api", rel("api", "1.0.0", requires=reqs), 201); eq("requires echoed", b["release"]["requires"], reqs)
check("rel api again", rel("api", "1.0.0", requires=[]), 409, "already_released")
check("rel worker", rel("worker", "1.0.0", requires=[R("libz")]), 201)
check("rel base", rel("base", "1.0.0"), 201)
# idempotency literal body
k = uuid.uuid4().hex
check("idem a", call("POST", "/releases", FEED, {"package": "zz", "version": "1.0.0", "day": 0}, key=k), 201)
check("idem b", call("POST", "/releases", FEED, {"package": "zz", "version": "1.0.0", "day": 0, "requires": []}, key=k), 409, "idempotency_key_reuse")
# via
adv = call("POST", "/advisories", FEED, {"advisory_id": "A1", "ecosystem": "wren", "package": "libz", "ranges": [{"introduced": None, "fixed": "1.1.0"}], "severity": 75, "likelihood": 5, "day": 0})
check("adv", adv, 201)
scan = lambda d, pk, day: call("POST", "/deployments/%s/scans" % d, SCAN, {"day": day, "packages": [{"ecosystem": "wren", "package": p, "version": v} for p, v in pk]})
check("scan1", scan("d1", [("libz", "1.0.0"), ("api", "1.0.0"), ("worker", "1.0.0"), ("base", "1.0.0")], 0), 200)
ex = call("GET", "/exposures", OPS)[1]["exposures"]
eq("via", [(e["package"], e["via"]) for e in ex], [("libz", ["api", "worker"])])
# as_of
for v in ["-1", "1.5", "", "abc", "1e2", " 1", "01", "99999999999999999999", "+1", "٣"]:
    check("as_of bad %r" % v, call("GET", "/summary?as_of=" + urllib.request.quote(v), OPS), 422)
check("as_of repeated", call("GET", "/summary?as_of=0&as_of=0", OPS), 422)
check("as_of beyond", call("GET", "/summary?as_of=1", OPS), 422)
check("summary extra", call("GET", "/summary?foo=1", OPS), 422)
check("summary 403", call("GET", "/summary?as_of=zz", "tt1"), 403)
check("summary 401", call("GET", "/summary?as_of=zz", "nope"), 401)
check("dep unknown before as_of", call("GET", "/deployments/zz?as_of=zz", OPS), 404)
check("dep other team before as_of", call("GET", "/deployments/d2?as_of=zz", "tt1"), 404)
check("dep bad as_of", call("GET", "/deployments/d1?as_of=zz", OPS), 422)
check("dep extra", call("GET", "/deployments/d1?x=1", OPS), 422)
check("exp 404 before as_of", call("GET", "/exposures?deployment_id=zz&as_of=zz", OPS), 404)
check("exp 422 limit", call("GET", "/exposures?limit=0&as_of=0", OPS), 422)
# ruling D3 / R3.17, R3.23: repeated as_of is an as_of problem, checked after the 404
check("D3 exp repeated as_of after 404", call("GET", "/exposures?deployment_id=d3&as_of=1&as_of=2", OPS), 404)
check("D3 exp repeated as_of other team", call("GET", "/exposures?deployment_id=d2&as_of=0&as_of=0", "tt1"), 404)
check("D3 exp repeated as_of own", call("GET", "/exposures?deployment_id=d1&as_of=0&as_of=0", OPS), 422)
check("D3 exp repeated as_of plain", call("GET", "/exposures?as_of=0&as_of=0", OPS), 422)
check("R1.73 exp 404 before limit", call("GET", "/exposures?deployment_id=zz&limit=0&as_of=x", OPS), 404)
check("exp limit before as_of", call("GET", "/exposures?deployment_id=d1&limit=0&as_of=x", OPS), 422)
check("D3 exp after before as_of", call("GET", "/exposures?after=bad&as_of=x&as_of=y", OPS), 422)
check("D3 exp unknown param before 404", call("GET", "/exposures?deployment_id=zz&bogus=1", OPS), 422)
check("D3 exp repeated limit before 404", call("GET", "/exposures?deployment_id=zz&limit=1&limit=2", OPS), 422)
check("D3 dep repeated as_of after 404", call("GET", "/deployments/zz?as_of=0&as_of=0", OPS), 404)
check("D3 dep repeated as_of", call("GET", "/deployments/d1?as_of=0&as_of=0", OPS), 422)
eq("as_of=0 equals now", call("GET", "/exposures?as_of=0", OPS)[1], call("GET", "/exposures", OPS)[1])
eq("summary as_of=0 equals now", call("GET", "/summary?as_of=0", OPS)[1], call("GET", "/summary", OPS)[1])
# history: day 2 change criticality, day 3 rescan upgrading libz, exploit day 4
check("change d2", call("POST", "/deployments/d1/changes", OPS, {"day": 2, "criticality": 5}), 200)
check("scan2", scan("d1", [("libz", "1.1.0"), ("api", "1.0.0"), ("worker", "1.0.0")], 3), 200)
check("exploited", call("POST", "/advisories/A1/exploited", FEED, {"day": 4}), 200)
eq("as_of 1 deployment", call("GET", "/deployments/d1?as_of=1", OPS)[1]["deployment"]["criticality"], 3)
eq("as_of 1 pkgs", len(call("GET", "/deployments/d1?as_of=1", OPS)[1]["deployment"]["packages"]), 4)
eq("as_of 2 crit", call("GET", "/deployments/d1?as_of=2", OPS)[1]["deployment"]["criticality"], 5)
d3 = call("GET", "/deployments/d1?as_of=3", OPS)[1]["deployment"]
eq("as_of 3", (d3["last_scan_day"], [p["package"] for p in d3["packages"]]), (3, ["api", "libz", "worker"]))
d_ = call("GET", "/deployments/d1?as_of=3", "tt1"); eq("team own as_of", d_[0], 200)
eq("exposure as_of 2", [(e["version"], e["exploited"], e["overdue"]) for e in call("GET", "/exposures?as_of=2", OPS)[1]["exposures"]], [("1.0.0", False, False)])
eq("exposure as_of 3", call("GET", "/exposures?as_of=3", OPS)[1]["exposures"], [])
s = call("GET", "/summary?as_of=2", OPS)[1]; eq("summary as_of 2", s, {"day": 2, "open_exposures": 1, "overdue": 0, "exploited_open": 0, "risk": 5 * 75})
s = call("GET", "/summary?as_of=4", OPS)[1]; eq("summary as_of 4", s["open_exposures"], 0)
check("as_of exploit day", call("GET", "/summary?as_of=4", OPS), 200)
# export/import roundtrip + floor
st, doc = call("GET", "/_test/export"); eq("format", doc["format"], "exposure-3")
check("import", call("POST", "/_test/import", body=doc), 204)
eq("roundtrip", call("GET", "/_test/export")[1], doc)
eq("history after import", call("GET", "/deployments/d1?as_of=2", OPS)[1]["deployment"]["criticality"], 5)
bad = json.loads(json.dumps(doc)); bad["journal"][2]["event"]["package"] = "Z"
check("import tampered", call("POST", "/_test/import", body=bad), 422)
eq("unchanged after refused import", call("GET", "/_test/export")[1], doc)
# a stage-2 style document: floor
doc2 = json.loads(json.dumps(doc)); doc2["format"] = "exposure-2"
for e in doc2["journal"]:
    ev = e["event"]
    if ev and ev["type"] == "release": ev.pop("requires", None)
doc2["journal"] = [e for e in doc2["journal"] if not (e["event"] and e["event"]["type"] == "release" and e["event"]["package"] in ("api", "worker"))]
print("FAILS:", len(fails), fails)
