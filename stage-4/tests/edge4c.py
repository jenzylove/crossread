"""GET cache correctness across late scans and late flags."""
import json, sys, urllib.request, urllib.error, uuid
BASE = sys.argv[1].rstrip("/")
exec(open("edge4.py").read().split("check(\"reset\"")[0].split("BASE = sys.argv[1].rstrip(\"/\")")[1])
check("reset", call("POST", "/_test/reset", body={
    "teams": [{"team_id": "t1", "token": T1}],
    "deployments": [{"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0]},
                    {"deployment_id": "d3", "team_id": "t1", "criticality": 1, "windows": [0]}],
    "feed_token": FEED, "scanner_token": SCAN, "ops_token": OPS}), 204)
for v in ("1.0.0", "1.1.0"):
    check("rel", call("POST", "/releases", FEED, {"package": "libz", "version": v, "day": 0}), 201)
check("adv", call("POST", "/advisories", FEED, {"advisory_id": "A1", "package": "libz", "ranges": [{"introduced": None, "fixed": "1.1.0"}], "severity": 75, "likelihood": 1, "day": 3}), 201)
check("scan d1", call("POST", "/deployments/d1/scans", SCAN, {"day": 4, "packages": [{"package": "libz", "version": "1.0.0"}]}), 200)
check("raise", call("POST", "/releases", FEED, {"package": "libq", "version": "1.0.0", "day": 30}), 201)
g = lambda p, tok=OPS: call("GET", p, tok)
before = [g("/exposures?as_of=20"), g("/summary?as_of=20"), g("/exposures?as_of=20&known=29"), g("/deployments/d3?as_of=20"), g("/exposures?as_of=20", T1)]
eq("d1 only", [e["deployment_id"] for e in before[0][1]["exposures"]], ["d1"])
check("late scan", call("POST", "/deployments/d3/scans", SCAN, {"day": 18, "packages": [{"package": "libz", "version": "1.0.0"}]}), 200)
after = [g("/exposures?as_of=20"), g("/summary?as_of=20"), g("/exposures?as_of=20&known=29"), g("/deployments/d3?as_of=20"), g("/exposures?as_of=20", T1)]
eq("past exposures changed", [e["deployment_id"] for e in after[0][1]["exposures"]], ["d1", "d3"])
eq("past summary changed", after[1][1]["open_exposures"], 2)
eq("known read unchanged", after[2], before[2])
eq("deployment past changed", after[3][1]["deployment"]["last_scan_day"], 18)
eq("team past changed", [e["deployment_id"] for e in after[4][1]["exposures"]], ["d1", "d3"])
eq("exploited false", [e["exploited"] for e in after[0][1]["exposures"]], [False, False])
check("flag since 10", call("POST", "/advisories/A1/exploited", FEED, {"day": 30, "since": 10}), 200)
eq("exploited true in the past", [e["exploited"] for e in g("/exposures?as_of=20")[1]["exposures"]], [True, True])
eq("summary risk past", g("/summary?as_of=20")[1]["risk"], (3 * 75 + 1 * 75) * 10)
eq("known read still unflagged", [e["exploited"] for e in g("/exposures?as_of=20&known=29")[1]["exposures"]], [False])
print("FAILED:" if fails else "ALL OK", fails)
