"""Plans leave accepted exposures off the list."""
import json, sys, urllib.request, urllib.error, uuid
BASE = sys.argv[1].rstrip("/")
exec(open("edge4.py").read().split("check(\"reset\"")[0].split("BASE = sys.argv[1].rstrip(\"/\")")[1])
check("reset", call("POST", "/_test/reset", body={
    "teams": [{"team_id": "t1", "token": T1}],
    "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0, 1, 2, 3, 4, 5, 6]}],
    "feed_token": FEED, "scanner_token": SCAN, "ops_token": OPS}), 204)
for p in ("libz", "libw"):
    for v in ("1.0.0", "1.1.0"):
        check("rel", call("POST", "/releases", FEED, {"package": p, "version": v, "day": 0}), 201)
for p in ("libz", "libw"):
    check("adv " + p, call("POST", "/advisories", FEED, {"advisory_id": "A-" + p, "package": p, "ranges": [{"introduced": None, "fixed": "1.1.0"}], "severity": 90 if p == "libz" else 50, "likelihood": 1, "day": 1}), 201)
check("scan", call("POST", "/deployments/d1/scans", SCAN, {"day": 1, "packages": [{"package": "libz", "version": "1.0.0"}, {"package": "libw", "version": "1.0.0"}]}), 200)
plan = lambda day, slots: call("POST", "/plans", OPS, {"day": day, "slots": slots})
b = check("plan 2 slots=1", plan(2, 1), 201); eq("highest weight first", [u["package"] for u in b["plan"]["upgrades"]], ["libz"])
check("accept libz", call("POST", "/acceptances", T1, {"deployment_id": "d1", "advisory_id": "A-libz", "until": 4, "day": 3}), 201)
b = check("plan 3 slots=1", plan(3, 1), 201); eq("accepted left off", [u["package"] for u in b["plan"]["upgrades"]], ["libw"])
b = check("plan 3 slots=2 again 409", plan(3, 2), 409)
b = check("plan 4 slots=1 (until 4 still accepted)", plan(4, 1), 201); eq("accepted on 4", [u["package"] for u in b["plan"]["upgrades"]], ["libz"] if False else ["libw"])
b = check("plan 5 slots=1 (acceptance over)", plan(5, 1), 201); eq("libz again", [u["package"] for u in b["plan"]["upgrades"]], ["libz"])
# severity amendment changes rank: libw to 99 on day 6
check("amend libw", call("POST", "/advisories/A-libw/amendments", FEED, {"day": 6, "severity": 99}), 200)
b = check("plan 6", plan(6, 1), 201); eq("amended severity ranks first", [u["package"] for u in b["plan"]["upgrades"]], ["libw"])
print("FAILED:" if fails else "ALL OK", fails)
