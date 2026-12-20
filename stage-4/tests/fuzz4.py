"""Random requests against a brute-force oracle written from the spec's definitions
(moments ordered by (day, accepted order); prefixes for `known`). Usage: fuzz4.py URL seed [steps]"""
import json, random, sys, urllib.request, urllib.error, uuid
BASE = sys.argv[1].rstrip("/"); SEED = int(sys.argv[2]); STEPS = int(sys.argv[3]) if len(sys.argv) > 3 else 300
FEED, SCAN, OPS, T1 = "feed-t", "scan-t", "ops-t", "t1-t"
INF = 1 << 60
rng = random.Random(SEED)
import os
STEPD = [0, 0, 0, 1, 2, 5] if os.environ.get("DENSE") is None else [0, 0, 0, 0, 0, 0, 1]

def call(method, path, token=None, body=None):
    h = {"Authorization": "Bearer " + token} if token else {}
    if method == "POST": h["Idempotency-Key"] = uuid.uuid4().hex
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode() if body is not None else None, method=method, headers=h)
    try:
        r = urllib.request.urlopen(req); t = r.read(); return r.status, (json.loads(t) if t else None)
    except urllib.error.HTTPError as e:
        t = e.read(); return e.code, (json.loads(t) if t else None)

DEPS = ["d1", "d2", "d3"]
V = {"libz": ["1.0.0", "1.1.0", "1.2.0", "1.3.0", "1.4.0"], "libw": ["1.0.0", "1.1.0", "1.2.0"]}
def vk(v): return tuple(int(x) for x in v.split("."))
def fixdays(s): return 7 if s >= 90 else 30 if s >= 70 else 90 if s >= 40 else 180
assert call("POST", "/_test/reset", body={"teams": [{"team_id": "t1", "token": T1}],
    "deployments": [{"deployment_id": d, "team_id": "t1", "criticality": 1 + i, "windows": [0, 1, 2, 3, 4, 5, 6]} for i, d in enumerate(DEPS)],
    "feed_token": FEED, "scanner_token": SCAN, "ops_token": OPS})[0] == 204
for p, vs in V.items():
    for v in vs: assert call("POST", "/releases", FEED, {"package": p, "version": v, "day": 0})[0] == 201

log = []          # accepted events in order: dict(seq, day, kind, ...)
highest = 0
def inside(v, ranges):
    return any((a is None or vk(v) >= vk(a)) and (b is None or vk(v) < vk(b)) for a, b in ranges)
def rng_json(rs): return [{"introduced": a, "fixed": b} for a, b in rs]

def prefix_of(k):
    if k is None: return INF
    for e in log:
        if e["day"] > k: return e["seq"] - 1
    return INF

def world(P, d):
    """-> (rows, crits) at the end of day d as known at prefix P"""
    evs = sorted([e for e in log if e["seq"] <= P and e["day"] <= d], key=lambda e: (e["day"], e["seq"]))
    adv = {}                       # aid -> dict(pkg, ranges, sev, live)
    run = {dd: {} for dd in DEPS}  # did -> pkg -> version
    open_ = {}                     # (did, aid) -> [start_day]
    crit = {dd: 1 + i for i, dd in enumerate(DEPS)}
    sev_at = {}
    def refresh(did, aid):
        a = adv.get(aid)
        if a is None: return
        v = run[did].get(a["pkg"])
        hold = v is not None and a["live"] and inside(v, a["ranges"])
        k = (did, aid)
        if hold and k not in open_: open_[k] = e["day"]
        if not hold and k in open_: del open_[k]
    for e in evs:
        t = e["kind"]
        if t == "publish":
            adv[e["aid"]] = {"pkg": e["pkg"], "ranges": e["ranges"], "sev": e["sev"], "live": True, "pub": e["day"]}
            for dd in DEPS: refresh(dd, e["aid"])
        elif t == "amend":
            a = adv[e["aid"]]
            if e.get("ranges") is not None: a["ranges"] = e["ranges"]
            if e.get("sev") is not None: a["sev"] = e["sev"]
            for dd in DEPS: refresh(dd, e["aid"])
        elif t == "withdraw":
            adv[e["aid"]]["live"] = False
            for dd in DEPS: refresh(dd, e["aid"])
        elif t == "scan":
            run[e["did"]] = dict(e["pk"])
            for aid in adv: refresh(e["did"], aid)
        elif t == "change":
            crit[e["did"]] = e["crit"]
    # flags / acceptances known at P
    expl = {}
    for e in log:
        if e["seq"] <= P and e["kind"] == "flag": expl[e["aid"]] = e["since"]
    rows = []
    for (did, aid), start in sorted(open_.items()):
        a = adv[aid]
        until = None
        for e in log:
            if e["seq"] <= P and e["kind"] == "accept" and e["did"] == did and e["aid"] == aid and e["day"] <= d <= e["until"]:
                until = e["until"] if until is None else max(until, e["until"])
        fix = start + fixdays(a["sev"])
        rows.append({"deployment_id": did, "advisory_id": aid, "ecosystem": "plain", "package": a["pkg"], "version": run[did][a["pkg"]],
                     "via": [a["pkg"]], "opened_day": start, "fix_by": fix, "exploited": aid in expl and expl[aid] <= d,
                     "overdue": d > fix and until is None, "accepted_until": until})
    n = len(rows); od = sum(r["overdue"] for r in rows); ex = sum(r["exploited"] for r in rows); risk = 0
    for r in rows:
        if r["accepted_until"] is not None: continue
        w = crit[r["deployment_id"]] * adv[r["advisory_id"]]["sev"]
        if r["exploited"]: w *= 10
        if r["overdue"]: w *= 5
        risk += w
    return rows, {"day": d, "open_exposures": n, "overdue": od, "exploited_open": ex, "risk": risk}, run, crit

def check_reads():
    for _ in range(6):
        d = rng.randint(0, highest); k = rng.choice([None, None, rng.randint(d, highest)])
        P = prefix_of(k) if k is not None else INF
        rows, summ, _, _ = world(P, d)
        q = "?as_of=%d" % d + ("&known=%d" % k if k is not None else "")
        st, b = call("GET", "/exposures" + q + "&limit=500", OPS)
        assert st == 200, (q, st, b)
        if b["exposures"] != rows: raise SystemExit("EXPOSURES DIFFER %s\n got %s\n want %s" % (q, json.dumps(b["exposures"]), json.dumps(rows)))
        st, b = call("GET", "/summary" + q, OPS)
        if b != summ: raise SystemExit("SUMMARY DIFFERS %s\n got %s\n want %s" % (q, b, summ))
    rows, summ, run, _ = world(INF, highest)
    st, b = call("GET", "/exposures?limit=500", OPS)
    if b["exposures"] != rows: raise SystemExit("CURRENT EXPOSURES DIFFER\n got %s\n want %s" % (json.dumps(b["exposures"]), json.dumps(rows)))
    if call("GET", "/summary", OPS)[1] != summ: raise SystemExit("CURRENT SUMMARY DIFFERS")
    for did in DEPS:
        d = rng.randint(0, highest)
        st, b = call("GET", "/deployments/%s?as_of=%d" % (did, d), OPS)
        sc = sorted([e for e in log if e["kind"] == "scan" and e["did"] == did and e["day"] <= d], key=lambda e: (e["day"], e["seq"]))
        want = ([{"ecosystem": "plain", "package": p, "version": v} for p, v in sorted(sc[-1]["pk"].items())], sc[-1]["day"]) if sc else ([], None)
        got = (b["deployment"]["packages"], b["deployment"]["last_scan_day"])
        if got != want: raise SystemExit("DEPLOYMENT DIFFERS %s %s: %s vs %s" % (did, d, got, want))
    return rows

def accepted(kind, **kw):
    global highest
    log.append({"seq": len(log) + 1, "kind": kind, **kw}); highest = max(highest, kw["day"])

pub = 0; advs = {}
def rand_ranges(pkg):
    vs = V[pkg]; out = []
    for _ in range(rng.randint(1, 2)):
        i = rng.randrange(len(vs) + 1); j = rng.randrange(i, len(vs) + 1)
        a = vs[i] if i < len(vs) and rng.random() < 0.8 else None
        b = vs[j] if j < len(vs) and j > i and rng.random() < 0.9 else None
        if a is not None and b is not None and vk(a) >= vk(b): b = None
        if (a, b) not in out: out.append((a, b))
    return out

for step in range(STEPS):
    r = rng.random()
    # day: mostly >= highest
    day = highest + (rng.choice(STEPD) if rng.random() < 0.9 else 0)
    if r < 0.30:                                    # scan, sometimes late
        did = rng.choice(DEPS)
        late = rng.random() < 0.4
        d = day if not late else rng.randint(max(0, highest - 16), highest)
        pk = {p: rng.choice(V[p]) for p in V if rng.random() < 0.8}
        st, b = call("POST", "/deployments/%s/scans" % did, SCAN, {"day": d, "packages": [{"package": p, "version": v} for p, v in sorted(pk.items())]})
        want = 409 if d < highest - 14 else 200
        assert st == want, ("scan", d, highest, st, b)
        if st == 200: accepted("scan", day=d, did=did, pk=pk)
    elif r < 0.45:                                  # publish
        pkg = rng.choice(list(V)); pub += 1; aid = "A%d" % pub
        rs = rand_ranges(pkg); sev = rng.choice([10, 45, 72, 95, 100, 0])
        st, b = call("POST", "/advisories", FEED, {"advisory_id": aid, "package": pkg, "ranges": rng_json(rs), "severity": sev, "likelihood": 1, "day": day})
        assert st == 201, (st, b); accepted("publish", day=day, aid=aid, pkg=pkg, ranges=rs, sev=sev); advs[aid] = {"pkg": pkg, "pub": day, "live": True, "flag": False}
    elif r < 0.60 and advs:                         # amend
        aid = rng.choice(list(advs)); pkg = advs[aid]["pkg"]
        body = {"day": day}; ranges = sev = None
        if rng.random() < 0.6: ranges = rand_ranges(pkg); body["ranges"] = rng_json(ranges)
        if rng.random() < 0.6 or ranges is None: sev = rng.choice([5, 40, 70, 90, 100]); body["severity"] = sev
        st, b = call("POST", "/advisories/%s/amendments" % aid, FEED, body)
        assert st == (200 if advs[aid]["live"] else 409), (st, b)
        if st == 200: accepted("amend", day=day, aid=aid, ranges=ranges, sev=sev)
    elif r < 0.65 and advs:                         # withdraw
        aid = rng.choice(list(advs))
        st, b = call("POST", "/advisories/%s/withdrawal" % aid, FEED, {"day": day})
        assert st == (200 if advs[aid]["live"] else 409), (st, b)
        if st == 200: accepted("withdraw", day=day, aid=aid); advs[aid]["live"] = False
    elif r < 0.75 and advs:                         # flag
        aid = rng.choice(list(advs)); since = rng.randint(0, day) if rng.random() < 0.6 else None
        body = {"day": day}
        if since is not None: body["since"] = since
        st, b = call("POST", "/advisories/%s/exploited" % aid, FEED, body)
        s = day if since is None else since
        want = 409 if (not advs[aid]["live"] or advs[aid]["flag"] or s < advs[aid]["pub"]) else 200
        assert st == want, ("flag", st, b, body, advs[aid])
        if st == 200: accepted("flag", day=day, aid=aid, since=s); advs[aid]["flag"] = True
    elif r < 0.85 and advs:                         # accept
        did, aid = rng.choice(DEPS), rng.choice(list(advs)); until = day + rng.randint(0, 20)
        rows, _, _, _ = world(INF, highest)
        exposed = any(x["deployment_id"] == did and x["advisory_id"] == aid for x in rows)
        st, b = call("POST", "/acceptances", T1, {"deployment_id": did, "advisory_id": aid, "until": until, "day": day})
        assert st == (201 if exposed else 409), ("accept", st, b, exposed)
        if st == 201: accepted("accept", day=day, did=did, aid=aid, until=until)
    elif r < 0.92:                                  # criticality change
        did = rng.choice(DEPS); c = rng.randint(1, 5)
        st, b = call("POST", "/deployments/%s/changes" % did, OPS, {"day": day, "criticality": c}); assert st == 200
        accepted("change", day=day, did=did, crit=c)
    else:                                           # a release raising the highest day
        st, b = call("POST", "/releases", FEED, {"package": "extra", "version": "%d.0.0" % (step + 1), "day": day}); assert st == 201
        accepted("release", day=day)
    if step % 7 == 0: check_reads()
check_reads()
print("ok seed", SEED, "events", len(log), "highest", highest)
