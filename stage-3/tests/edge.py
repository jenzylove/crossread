"""Own edge-case checks written from the spec. Usage: python edge.py http://127.0.0.1:PORT"""
import json, sys, urllib.request, uuid

BASE = sys.argv[1].rstrip("/")
FEED, SCAN, OPS = "feed-token", "scanner-token", "ops-token"
fails = []


def call(method, path, token=None, body=None, key="auto", raw=None):
    h = {}
    if token is not None:
        h["Authorization"] = "Bearer " + token
    data = None
    if raw is not None:
        data = raw
    elif body is not None:
        data = json.dumps(body).encode()
    if method == "POST" and key:
        h["Idempotency-Key"] = uuid.uuid4().hex if key == "auto" else key
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=h)
    try:
        r = urllib.request.urlopen(req)
        t = r.read()
        return r.status, (json.loads(t) if t else None)
    except urllib.error.HTTPError as e:
        t = e.read()
        return e.code, (json.loads(t) if t else None)


def check(name, got, want_status, want_code=None):
    st, body = got
    ok = st == want_status and (want_code is None or (body and body.get("error", {}).get("code") == want_code))
    if not ok:
        fails.append((name, st, body))
        print("FAIL", name, st, json.dumps(body)[:200])


def reset(**kw):
    body = {"teams": [{"team_id": "t1", "token": "tt1"}, {"team_id": "t2", "token": "tt2"}],
            "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]},
                            {"deployment_id": "d2", "team_id": "t2", "criticality": 5, "windows": [1]},
                            {"deployment_id": "d10", "team_id": "t1", "criticality": 1, "windows": [0, 1, 2, 3, 4, 5, 6]}],
            "feed_token": FEED, "scanner_token": SCAN, "ops_token": OPS}
    body.update(kw)
    return call("POST", "/_test/reset", body=body)


check("reset", reset(), 204)
# validation
for v in ["1.2", "01.2.3", "1.2.3.4", "v1.2.3", "1.2.3 ", "1.2.-3", "1234567890.0.0", "١.٢.٣", 5, None, "1.2.3\n"]:
    check("badver %r" % (v,), call("POST", "/releases", FEED, {"package": "libz", "version": v, "day": 0}), 422, "validation_failed")
for v in ["0.0.0", "999999999.999999999.999999999"]:
    check("okver", call("POST", "/releases", FEED, {"package": "libz" if v[0] == "0" else "libq", "version": v, "day": 0}), 201)
check("name", call("POST", "/releases", FEED, {"package": "Bad", "version": "1.0.0", "day": 0}), 422)
check("name nl", call("POST", "/releases", FEED, {"package": "abc\n", "version": "1.0.0", "day": 0}), 422)
check("extra", call("POST", "/releases", FEED, {"package": "abc", "version": "1.0.0", "day": 0, "x": 1}), 422)
check("day bool", call("POST", "/releases", FEED, {"package": "abc", "version": "1.0.0", "day": True}), 422)
check("day float", call("POST", "/releases", FEED, {"package": "abc", "version": "1.0.0", "day": 1.0}), 422)
check("day neg", call("POST", "/releases", FEED, {"package": "abc", "version": "1.0.0", "day": -1}), 422)
check("no key", call("POST", "/releases", FEED, {"package": "abc", "version": "1.0.0", "day": 0}, key=None), 422)
check("long key", call("POST", "/releases", FEED, {"package": "abc", "version": "1.0.0", "day": 0}, key="k" * 201), 422)
check("malformed", call("POST", "/releases", FEED, raw=b"{nope"), 422)
check("array", call("POST", "/releases", FEED, raw=b"[]"), 422)
check("401", call("POST", "/releases", None, {}), 401, "unauthenticated")
check("401b", call("POST", "/releases", "zzz", {}), 401)
check("403", call("POST", "/releases", OPS, {}), 403, "forbidden")
check("403b", call("GET", "/summary", "tt1"), 403)
check("403c", call("GET", "/exposures", FEED), 403)
check("404 path before body", call("POST", "/deployments/nope/scans", SCAN, raw=b"junk"), 404)
check("403 before 404", call("POST", "/deployments/nope/scans", OPS, {}), 403)
check("team other", call("GET", "/deployments/d2", "tt1"), 404)
check("team own", call("GET", "/deployments/d1", "tt1"), 200)
# ranges
r = lambda ranges, **kw: call("POST", "/advisories", FEED, {"advisory_id": kw.get("id", "A1"), "package": "libz", "ranges": ranges, "severity": kw.get("sev", 75), "likelihood": 10, "day": kw.get("day", 0)})
check("0 ranges", r([]), 422)
check("11 ranges", r([{"introduced": None, "fixed": None}] * 11), 422)
check("range eq", r([{"introduced": "1.0.0", "fixed": "1.0.0"}]), 422)
check("range rev", r([{"introduced": "2.0.0", "fixed": "1.0.0"}]), 422)
check("range missing", r([{"introduced": "1.0.0"}]), 422)
check("range extra", r([{"introduced": "1.0.0", "fixed": None, "x": 1}]), 422)
check("sev", r([{"introduced": None, "fixed": None}], sev=101), 422)
check("A1 ok", r([{"introduced": "0.0.0", "fixed": "0.0.5"}], id="A1"), 201)
check("A1 dup", r([{"introduced": "0.0.0", "fixed": "0.0.5"}], id="A1"), 409, "already_exists")
check("badid", r([{"introduced": None, "fixed": None}], id="a/b"), 422)
# releases
check("rel dup", call("POST", "/releases", FEED, {"package": "libz", "version": "0.0.0", "day": 0}), 409, "already_released")
check("scan unknown release", call("POST", "/deployments/d1/scans", SCAN, {"day": 0, "packages": [{"package": "libz", "version": "9.9.9"}]}), 409, "unknown_release")
check("scan dup pkg", call("POST", "/deployments/d1/scans", SCAN, {"day": 0, "packages": [{"package": "libz", "version": "0.0.0"}, {"package": "libz", "version": "0.0.0"}]}), 422)
st, b = call("POST", "/deployments/d1/scans", SCAN, {"day": 0, "packages": [{"package": "libz", "version": "0.0.0"}]})
assert st == 200 and b["deployment"]["last_scan_day"] == 0, (st, b)
st, b = call("GET", "/exposures", OPS)
assert st == 200 and len(b["exposures"]) == 1 and b["exposures"][0]["fix_by"] == 30, b
# idempotency
body = {"package": "libz", "version": "0.0.1", "day": 1}
a = call("POST", "/releases", FEED, body, key="K1")
assert a[0] == 201
assert call("POST", "/releases", FEED, body, key="K1") == a
check("reuse diff body", call("POST", "/releases", FEED, {**body, "version": "0.0.2"}, key="K1"), 409, "idempotency_key_reuse")
check("reuse diff path", call("POST", "/advisories", FEED, body, key="K1"), 409, "idempotency_key_reuse")
# stale
check("stale", call("POST", "/releases", FEED, {"package": "libz", "version": "0.0.3", "day": 0}), 409, "stale_time")
st1 = call("POST", "/releases", FEED, {"package": "libz", "version": "0.0.3", "day": 0}, key="S1")
assert call("POST", "/releases", FEED, {"package": "libz", "version": "0.0.3", "day": 0}, key="S1") == st1
assert call("POST", "/releases", FEED, body, key="K1") == a  # replay despite stale? day1 == highest, fine
# plans
check("plan", call("POST", "/plans", OPS, {"day": 3, "slots": 5}), 201)
st, p = call("POST", "/plans", OPS, {"day": 3, "slots": 5}, key="P1")
check("plan dup", (st, p), 409, "already_planned")
check("plan slots", call("POST", "/plans", OPS, {"day": 4, "slots": 1001}), 422)
# tokens
check("tok both", call("POST", "/tokens", OPS, {"team_id": "t1", "role": "feed", "token": "x", "day": 5}), 422)
check("tok none", call("POST", "/tokens", OPS, {"token": "x", "day": 5}), 422)
check("tok unk team", call("POST", "/tokens", OPS, {"team_id": "zz", "token": "x", "day": 5}), 404)
check("tok taken", call("POST", "/tokens", OPS, {"role": "feed", "token": "tt1", "day": 5}), 409, "token_taken")
check("tok ok", call("POST", "/tokens", OPS, {"role": "feed", "token": "feed2", "day": 5}), 200)
check("old feed", call("POST", "/releases", FEED, {"package": "libz", "version": "0.0.9", "day": 5}), 401)
check("tok old taken", call("POST", "/tokens", OPS, {"role": "scanner", "token": FEED, "day": 5}), 409, "token_taken")
# exposures paging/validation
for q in ["limit=0", "limit=501", "limit=x", "after=nosep", "after=a/b/c", "foo=1"]:
    check("q " + q, call("GET", "/exposures?" + q, OPS), 422)
check("q dep unknown", call("GET", "/exposures?deployment_id=zz", OPS), 404)
check("q dep other", call("GET", "/exposures?deployment_id=d2", "tt1"), 404)
check("q ok", call("GET", "/exposures?limit=1&after=d0/A0", OPS), 200)
# export/import roundtrip
st, doc = call("GET", "/_test/export")
assert st == 200
check("import", call("POST", "/_test/import", body=doc), 204)
check("import garbage", call("POST", "/_test/import", body={"format": "x"}), 422)
check("import trunc", call("POST", "/_test/import", body={**doc, "journal": doc["journal"][:-1] + [{"x": 1}]}), 422)
assert call("GET", "/_test/export") == (200, doc)
check("replay after import", call("POST", "/releases", FEED, body, key="K1"), 201)
check("reset bad", call("POST", "/_test/reset", body={"teams": []}), 422)
assert call("GET", "/_test/export") == (200, doc), "reset with bad body changed state"
print("FAILS:", len(fails))
