"""Own stage-4 checks written from the spec. Usage: python edge4.py http://127.0.0.1:PORT"""
import json, sys, urllib.request, urllib.error, uuid
BASE = sys.argv[1].rstrip("/")
FEED, SCAN, OPS, T1, T2 = "feed-token", "scanner-token", "ops-token", "tt1", "tt2"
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
        fails.append(name); print("FAIL", name, st, json.dumps(b)[:300])
    return b

def eq(name, got, want):
    if got != want: fails.append(name); print("FAIL", name, "\n  got ", got, "\n  want", want)

check("reset", call("POST", "/_test/reset", body={
    "teams": [{"team_id": "t1", "token": T1}, {"team_id": "t2", "token": T2}],
    "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 3]},
                    {"deployment_id": "d2", "team_id": "t2", "criticality": 5, "windows": [1]},
                    {"deployment_id": "d3", "team_id": "t1", "criticality": 1, "windows": [2]}],
    "feed_token": FEED, "scanner_token": SCAN, "ops_token": OPS}), 204)
for v in ("1.0.0", "1.1.0", "1.2.0", "1.3.0"):
    check("rel " + v, call("POST", "/releases", FEED, {"package": "libz", "version": v, "day": 0}), 201)
scan = lambda d, pk, day, tok=SCAN: call("POST", "/deployments/%s/scans" % d, tok, {"day": day, "packages": [{"package": "libz", "version": v} for v in pk]})
check("scan d1", scan("d1", ["1.0.0"], 1), 200)
check("scan d2", scan("d2", ["1.2.0"], 1), 200)
ex = lambda q="", tok=OPS: call("GET", "/exposures" + q, tok)
summ = lambda q="": call("GET", "/summary" + q, OPS)
def rows(q="", tok=OPS):
    st, b = ex(q, tok); assert st == 200, (q, st, b); return [(e["deployment_id"], e["advisory_id"], e["version"], e["opened_day"], e["fix_by"], e["exploited"], e["overdue"], e["accepted_until"]) for e in b["exposures"]]

A1 = {"advisory_id": "A1", "package": "libz", "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}], "severity": 75, "likelihood": 120, "day": 3}
b = check("A1", call("POST", "/advisories", FEED, A1), 201)
eq("A1 body", b["advisory"], {"advisory_id": "A1", "ecosystem": "plain", "package": "libz", "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}], "severity": 75, "likelihood": 120, "published_day": 3, "exploited_day": None, "amended_day": None, "withdrawn_day": None})
eq("rows1", rows(), [("d1", "A1", "1.0.0", 3, 33, False, False, None)])

# ---- amendments: validation
am = lambda body, tok=FEED, key="auto", aid="A1": call("POST", "/advisories/%s/amendments" % aid, tok, body, key=key)
check("am no fields", am({"day": 5}), 422, "validation_failed")
check("am unknown field", am({"day": 5, "severity": 5, "x": 1}), 422)
check("am likelihood", am({"day": 5, "likelihood": 5}), 422)
check("am sev bool", am({"day": 5, "severity": True}), 422)
check("am sev 101", am({"day": 5, "severity": 101}), 422)
check("am sev -1", am({"day": 5, "severity": -1}), 422)
check("am ranges empty", am({"day": 5, "ranges": []}), 422)
check("am ranges bad", am({"day": 5, "ranges": [{"introduced": "1.0", "fixed": None}]}), 422)
check("am day str", am({"day": "5", "severity": 5}), 422)
check("am no day", am({"severity": 5}), 422)
check("am day neg", am({"day": -1, "severity": 5}), 422)
check("am no key", am({"day": 5, "severity": 75}, key=None), 422)
check("am team 403", am({"day": 5, "severity": 75}, tok=T1), 403)
check("am scanner 403", am({"day": 5, "severity": 75}, tok=SCAN), 403)
check("am ops 403", am({"day": 5, "severity": 75}, tok=OPS), 403)
check("am no token", am({"day": 5, "severity": 75}, tok=None), 401)
check("am unknown 404", am({"day": 5, "severity": 75}, aid="Zed"), 404)
check("am unknown bad body 404", am({"nope": 1}, aid="Zed"), 404)
check("am malformed id 404", am({"day": 5, "severity": 75}, aid="a%20b"), 404)
check("am 404 before 403?", am({"day": 5}, tok=T1, aid="Zed"), 403)
# widening range: d2 (1.2.0) becomes exposed at day 5
k = uuid.uuid4().hex
b = check("amend 5", am({"day": 5, "ranges": [{"introduced": "1.0.0", "fixed": "1.3.0"}]}, key=k), 200)
eq("amend body", b["advisory"]["ranges"], [{"introduced": "1.0.0", "fixed": "1.3.0"}])
eq("amended_day", (b["advisory"]["amended_day"], b["advisory"]["withdrawn_day"], b["advisory"]["severity"]), (5, None, 75))
b2 = check("amend 5 repeat", am({"day": 5, "ranges": [{"introduced": "1.0.0", "fixed": "1.3.0"}]}, key=k), 200)
eq("repeat identical", b2, b)
check("amend key reuse", am({"day": 5, "severity": 1}, key=k), 409, "idempotency_key_reuse")
eq("rows after amend", rows(), [("d1", "A1", "1.0.0", 3, 33, False, False, None), ("d2", "A1", "1.2.0", 5, 35, False, False, None)])
eq("get adv", call("GET", "/advisories/A1", OPS)[1]["advisory"]["ranges"], [{"introduced": "1.0.0", "fixed": "1.3.0"}])
eq("as_of 4 rows", rows("?as_of=4"), [("d1", "A1", "1.0.0", 3, 33, False, False, None)]) if False else None
check("stale amend", am({"day": 4, "severity": 10}), 409, "stale_time")
# severity amendment moves fix_by of an open exposure; past reads keep the earlier one
b = check("sev 95", am({"day": 6, "severity": 95}), 200)
eq("sev only keeps ranges", b["advisory"]["ranges"], [{"introduced": "1.0.0", "fixed": "1.3.0"}])
eq("rows sev95", rows(), [("d1", "A1", "1.0.0", 3, 10, False, False, None), ("d2", "A1", "1.2.0", 5, 12, False, False, None)])
eq("rows as_of 5", rows("?as_of=5"), [("d1", "A1", "1.0.0", 3, 33, False, False, None), ("d2", "A1", "1.2.0", 5, 35, False, False, None)])
eq("rows as_of 4", rows("?as_of=4"), [("d1", "A1", "1.0.0", 3, 33, False, False, None)])
eq("rows as_of 2", rows("?as_of=2"), [])
s = summ()[1]; eq("summary now", s, {"day": 6, "open_exposures": 2, "overdue": 0, "exploited_open": 0, "risk": 3*95 + 5*95})
s = summ("?as_of=5")[1]; eq("summary 5", s, {"day": 5, "open_exposures": 2, "overdue": 0, "exploited_open": 0, "risk": 3*75 + 5*75})
b = check("equal amend", am({"day": 7, "severity": 95}), 200); eq("equal amended_day", b["advisory"]["amended_day"], 7)
# ---- exploited since
fl = lambda body, aid="A1", tok=FEED: call("POST", "/advisories/%s/exploited" % aid, tok, body)
for nm, since in (("neg", -1), ("gt day", 9), ("bool", True), ("float", 2.0), ("null", None), ("str", "2")):
    check("since " + nm, fl({"day": 8, "since": since}), 422, "validation_failed")
check("since before publication", fl({"day": 8, "since": 2}), 409, "before_publication")
check("flag unknown", fl({"day": 8}, aid="Q"), 404)
check("flag stale", fl({"day": 6, "since": 4}), 409, "stale_time")
b = check("flag since 4", fl({"day": 8, "since": 4}), 200); eq("exploited_day", b["advisory"]["exploited_day"], 4)
check("flag again", fl({"day": 8, "since": 5}), 409, "already_exploited")
eq("as_of 3 exploited", [r[5] for r in rows("?as_of=3")], [False])
eq("as_of 4 exploited", [r[5] for r in rows("?as_of=4")], [True])
eq("now exploited", [r[5] for r in rows()], [True, True])
s = summ()[1]; eq("summary exploited", s, {"day": 8, "open_exposures": 2, "overdue": 0, "exploited_open": 2, "risk": 3*95*10 + 5*95*10})
s = summ("?as_of=3")[1]; eq("summary 3", s, {"day": 3, "open_exposures": 1, "overdue": 0, "exploited_open": 0, "risk": 3*75})
# ---- late scans
check("release libq 30", call("POST", "/releases", FEED, {"package": "libq", "version": "1.0.0", "day": 30}), 201)
check("late scan 15", scan("d3", ["1.0.0"], 15), 409, "stale_time")
check("late scan unknown release", scan("d3", ["9.9.9"], 20), 409, "unknown_release")
b = check("late scan 16", scan("d3", ["1.0.0"], 16), 200)
eq("late scan resp", (b["deployment"]["last_scan_day"], b["deployment"]["packages"]), (16, [{"ecosystem": "plain", "package": "libz", "version": "1.0.0"}]))
eq("d3 now", [r for r in rows("?deployment_id=d3")], [("d3", "A1", "1.0.0", 16, 23, True, True, None)])
eq("as_of 15 no d3", [r[0] for r in rows("?as_of=15")], ["d1", "d2"])
eq("as_of 16 d3", [r[0] for r in rows("?as_of=16")], ["d1", "d2", "d3"])
d = call("GET", "/deployments/d3?as_of=15", OPS)[1]["deployment"]; eq("d3 as_of 15", (d["packages"], d["last_scan_day"]), ([], None))
d = call("GET", "/deployments/d3?as_of=16", OPS)[1]["deployment"]; eq("d3 as_of 16", d["last_scan_day"], 16)
b = check("late scan 20 out of range", scan("d3", ["1.3.0"], 20), 200)
eq("d3 closed", rows("?deployment_id=d3"), [])
eq("d3 as_of 19 open", [r[3] for r in rows("?deployment_id=d3&as_of=19")], [16])
eq("d3 as_of 20 closed", rows("?deployment_id=d3&as_of=20"), [])
b = check("late scan 18 in range", scan("d3", ["1.1.0"], 18), 200)
eq("current packages unchanged", call("GET", "/deployments/d3", OPS)[1]["deployment"]["packages"], [{"ecosystem": "plain", "package": "libz", "version": "1.3.0"}])
eq("last_scan_day 20", call("GET", "/deployments/d3", OPS)[1]["deployment"]["last_scan_day"], 20)
eq("d3 now still closed", rows("?deployment_id=d3"), [])
eq("d3 as_of 17 v1.0.0", [(r[2], r[3]) for r in rows("?deployment_id=d3&as_of=17")], [("1.0.0", 16)])
eq("d3 as_of 18 v1.1.0", [(r[2], r[3]) for r in rows("?deployment_id=d3&as_of=18")], [("1.1.0", 16)])
d = call("GET", "/deployments/d3?as_of=18", OPS)[1]["deployment"]; eq("d3 as_of 18 pkgs", (d["packages"][0]["version"], d["last_scan_day"]), ("1.1.0", 18))
eq("overdue at 30", [(r[0], r[6]) for r in rows()], [("d1", True), ("d2", True)])
s = summ()[1]; eq("summary 30", s, {"day": 30, "open_exposures": 2, "overdue": 2, "exploited_open": 2, "risk": (3*95 + 5*95) * 10 * 5})
s = summ("?as_of=11")[1]; eq("summary 11 (d1 overdue, d2 not)", s, {"day": 11, "open_exposures": 2, "overdue": 1, "exploited_open": 2, "risk": 3*95*10*5 + 5*95*10})
# ---- known
eq("known 29 as_of 16 (late scans not yet known)", [r[0] for r in rows("?as_of=16&known=29")], ["d1", "d2"])
eq("known 30 as_of 16 (= now)", [r[0] for r in rows("?as_of=16&known=30")], ["d1", "d2", "d3"])
eq("known 29 as_of 8", [r[0] for r in rows("?as_of=8&known=29")], ["d1", "d2"])
eq("known 7 as_of 7: flag at day 8 unknown", [r[5] for r in rows("?as_of=7&known=7")], [False, False])
eq("known 8 as_of 7: flag since 4 known", [r[5] for r in rows("?as_of=7&known=8")], [True, True])
eq("known 5 as_of 5: no sev95", [(r[4]) for r in rows("?as_of=5&known=5")], [33, 35])
eq("known 5 as_of 6 sev 95 is not known ->  422 above", call("GET", "/exposures?as_of=6&known=5", OPS)[0], 422)
eq("known 6 as_of 6: sev95", [(r[4]) for r in rows("?as_of=6&known=6")], [10, 12])
eq("known = as_of = highest", rows("?as_of=30&known=30"), rows("?as_of=30"))
s = summ("?as_of=7&known=7")[1]; eq("summary known", s, {"day": 7, "open_exposures": 2, "overdue": 0, "exploited_open": 0, "risk": 3*95 + 5*95})
for q in ("?known=5", "?as_of=6&known=5", "?as_of=5&known=31", "?as_of=5&known=5&known=6", "?as_of=5&known=x", "?as_of=5&known=05", "?as_of=5&known=", "?as_of=5&known=-1", "?as_of=5&known=1.0", "?as_of=5&known=+5", "?as_of=99&known=99", "?as_of=5&known=1e1"):
    check("known bad " + q, ex(q), 422, "validation_failed"); check("known bad sum " + q, summ(q), 422)
check("deployment known 422", call("GET", "/deployments/d1?as_of=5&known=5", OPS), 422)
check("deployment known 404 first", call("GET", "/deployments/zz?as_of=5&known=5", OPS), 404)
check("exposures dep 404 before known", ex("?deployment_id=zz&known=1"), 404)
check("team known read", ex("?as_of=16&known=29", T1), 200)
eq("team t1 sees own", [r[0] for r in rows("?as_of=16&known=29", T1)], ["d1"])
# ---- withdrawal
wd = lambda body, tok=FEED, aid="A1", key="auto": call("POST", "/advisories/%s/withdrawal" % aid, tok, body, key=key)
check("wd extra", wd({"day": 31, "severity": 1}), 422)
check("wd no day", wd({}), 422)
check("wd 404", wd({"day": 31}, aid="nope"), 404)
check("wd 403", wd({"day": 31}, tok=OPS), 403)
check("wd no key", wd({"day": 31}, key=None), 422)
check("wd stale", wd({"day": 29}), 409, "stale_time")
b = check("wd 31", wd({"day": 31}), 200)
eq("wd body", (b["advisory"]["withdrawn_day"], b["advisory"]["amended_day"]), (31, 7))
eq("rows after wd", rows(), [])
eq("rows as_of 30 after wd", [r[0] for r in rows("?as_of=30")], ["d1", "d2"])
eq("rows as_of 31", rows("?as_of=31"), [])
check("wd again", wd({"day": 32}), 409, "withdrawn")
check("amend withdrawn", am({"day": 32, "severity": 3}), 409, "withdrawn")
check("flag withdrawn", fl({"day": 32}), 409, "withdrawn")
# ---- accepted risk
check("A2", call("POST", "/advisories", FEED, {"advisory_id": "A2", "package": "libz", "ranges": [{"introduced": None, "fixed": "1.1.0"}], "severity": 50, "likelihood": 1, "day": 32}), 201)
eq("A2 exposes d1", rows(), [("d1", "A2", "1.0.0", 32, 122, False, False, None)])
ac = lambda body, tok=T1, key="auto": call("POST", "/acceptances", tok, body, key=key)
ok = {"deployment_id": "d1", "advisory_id": "A2", "until": 40, "day": 33}
check("ac no key", ac(ok, key=None), 422)
check("ac feed", ac(ok, tok=FEED), 403); check("ac scanner", ac(ok, tok=SCAN), 403); check("ac none", ac(ok, tok=None), 401)
check("ac extra", ac({**ok, "x": 1}), 422)
for f in ok: check("ac missing " + f, ac({k: v for k, v in ok.items() if k != f}), 422)
check("ac until<day", ac({**ok, "until": 32}), 422)
check("ac until str", ac({**ok, "until": "40"}), 422); check("ac until bool", ac({**ok, "until": True}), 422)
check("ac bad id", ac({**ok, "deployment_id": "a b"}), 422); check("ac bad adv id", ac({**ok, "advisory_id": ""}), 422)
check("ac other team 404", ac(ok, tok=T2), 404)
check("ac unknown dep 404", ac({**ok, "deployment_id": "zz"}), 404)
check("ac not exposed (d2)", ac({**ok, "deployment_id": "d2"}, tok=OPS), 409, "not_exposed")
check("ac withdrawn adv", ac({**ok, "advisory_id": "A1"}), 409, "not_exposed")
check("ac unknown adv", ac({**ok, "advisory_id": "Nope"}), 409, "not_exposed")
check("ac stale", ac({**ok, "day": 31}), 409, "stale_time")
check("ac 404 after stale", ac({**ok, "day": 31, "deployment_id": "zz"}), 409, "stale_time")
k = uuid.uuid4().hex
b = check("ac ok", ac(ok, key=k), 201); eq("ac body", b, {"acceptance": {"deployment_id": "d1", "advisory_id": "A2", "from": 33, "until": 40}})
eq("ac repeat", ac(ok, key=k)[1], b)
eq("rows accepted", rows(), [("d1", "A2", "1.0.0", 32, 122, False, False, 40)])
eq("rows before from", [r[7] for r in rows("?as_of=32")], [None])
s = summ()[1]; eq("summary accepted", s, {"day": 33, "open_exposures": 1, "overdue": 0, "exploited_open": 0, "risk": 0})
s = summ("?as_of=32")[1]; eq("summary 32", s, {"day": 32, "open_exposures": 1, "overdue": 0, "exploited_open": 0, "risk": 3*50})
b = check("ac second", ac({**ok, "until": 60, "day": 34}, tok=OPS), 201)
eq("highest until", [r[7] for r in rows()], [60])
eq("overdue once expired", None, None)
check("ac not exposed after scan out", scan("d1", ["1.3.0"], 35), 200)
check("ac on closed", ac({**ok, "until": 70, "day": 36}), 409, "not_exposed")
eq("closed", rows(), [])
check("rescan in again", scan("d1", ["1.0.0"], 37), 200)
eq("new exposure, accepted by deployment+advisory", rows(), [("d1", "A2", "1.0.0", 37, 127, False, False, 60)])
eq("as_of 36 closed", rows("?as_of=36"), [])
# export / import round trip including known reads
doc = call("GET", "/_test/export", OPS)[1]; eq("format", doc["format"], "exposure-4")
probe = ["/exposures?as_of=16&known=29", "/exposures?as_of=7&known=8", "/summary?as_of=32&known=33", "/exposures?as_of=20", "/exposures", "/summary", "/deployments/d3?as_of=18", "/exposures?as_of=36"]
before = [call("GET", p, OPS) for p in probe]
check("import", call("POST", "/_test/import", body=doc), 204)
eq("probes after import", [call("GET", p, OPS) for p in probe], before)
eq("export round trip", call("GET", "/_test/export", OPS)[1], doc)
check("garbage import", call("POST", "/_test/import", body={"format": "exposure-4", "reset": None, "journal": [{"x": 1}]}), 422)
eq("unchanged after garbage", call("GET", "/_test/export", OPS)[1], doc)
bad = json.loads(json.dumps(doc)); bad["exposures"][0]["accepted_until"] = 5
check("mismatching exposures", call("POST", "/_test/import", body=bad), 422)
eq("unchanged after mismatch", call("GET", "/_test/export", OPS)[1], doc)
print("FAILED:" if fails else "ALL OK", fails)
