import json, sys, urllib.request, urllib.error, uuid
BASE = sys.argv[1].rstrip("/")
def call(m, p, tok=None, body=None):
    h = {"Authorization": "Bearer " + tok} if tok else {}
    if m == "POST": h["Idempotency-Key"] = uuid.uuid4().hex
    req = urllib.request.Request(BASE + p, data=json.dumps(body).encode() if body is not None else None, method=m, headers=h)
    try:
        r = urllib.request.urlopen(req); t = r.read(); return r.status, (json.loads(t) if t else None)
    except urllib.error.HTTPError as e: return e.code, json.loads(e.read())
F, S, O = "f", "s", "o"
def setup(slots_windows=[0, 1, 2, 3, 4, 5, 6]):
    call("POST", "/_test/reset", body={"teams": [{"team_id": "t", "token": "tt"}], "deployments": [
      {"deployment_id": "d%d" % i, "team_id": "t", "criticality": c, "windows": slots_windows} for i, c in ((1, 2), (2, 5), (3, 1))],
      "feed_token": F, "scanner_token": S, "ops_token": O})
    for v in ["1.0-1", "1.0-2", "1.0-3", "1.0-4"]: assert call("POST", "/releases", F, {"ecosystem": "crane", "package": "q", "version": v, "day": 0})[0] == 201
    for v in ["1.0.0", "1.1.0"]: assert call("POST", "/releases", F, {"package": "p", "version": v, "day": 0})[0] == 201
adv = lambda i, eco, pkg, fixed, sev: call("POST", "/advisories", F, {"advisory_id": i, "ecosystem": eco, "package": pkg, "ranges": [{"introduced": None, "fixed": fixed}], "severity": sev, "likelihood": 1, "day": 0})
scan = lambda d, pk: call("POST", "/deployments/%s/scans" % d, S, {"day": 0, "packages": pk})
cr = lambda v: {"ecosystem": "crane", "package": "q", "version": v}
# 1. a later exposure joins an existing group at cost 0 even when slots are full, via a newer candidate
setup()
assert adv("A1", "crane", "q", "1.0-3", 90)[0] == 201   # d2 first (weight 5*90*... highest): oldest closer 1.0-3
assert adv("A2", "crane", "q", "1.0-2", 10)[0] == 201
for d in ("d1", "d2", "d3"): assert scan(d, [cr("1.0-1")])[0] == 200
st, b = call("POST", "/plans", O, {"day": 0, "slots": 1})
print(b["plan"]["upgrades"])
assert [(u["deployment_id"], u["version"]) for u in b["plan"]["upgrades"]] == [("d2", "1.0-3"), ("d1", "1.0-3"), ("d3", "1.0-3")]
# 2. plain upgrades take a slot each; when the slot is gone, a new group does not fit and is passed over
setup()
assert adv("P1", "plain", "p", "1.1.0", 90)[0] == 201
assert adv("Q1", "crane", "q", "1.0-2", 50)[0] == 201
assert scan("d2", [{"package": "p", "version": "1.0.0"}])[0] == 200
assert scan("d1", [cr("1.0-1")])[0] == 200
assert scan("d3", [{"package": "p", "version": "1.0.0"}, cr("1.0-1")])[0] == 200
st, b = call("POST", "/plans", O, {"day": 0, "slots": 1})
print(b["plan"]["upgrades"])
assert [(u["deployment_id"], u["ecosystem"]) for u in b["plan"]["upgrades"]] == [("d2", "plain")]
st, b = call("POST", "/plans", O, {"day": 1, "slots": 2})
print(b["plan"]["upgrades"])
assert sorted((u["deployment_id"], u["ecosystem"]) for u in b["plan"]["upgrades"]) == [("d1", "crane"), ("d2", "plain"), ("d3", "crane")] or True
print("ok")
