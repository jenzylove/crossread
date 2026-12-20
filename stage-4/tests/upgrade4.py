"""Play part of a stage-3 quarter on the stage-3 service, export, import into stage 4, continue."""
import sys, time
sys.path.insert(0, "/Users/mac/Documents/hackathons/starfield-buildathon-2026/challenges/exposure/test")
sys.path.insert(0, "/Users/mac/Documents/hackathons/starfield-buildathon-2026")
import world_3 as w3
s3, s4, stop = sys.argv[1], sys.argv[2], int(sys.argv[3])
profile = sys.argv[4] if len(sys.argv) > 4 else "standard"
q = w3.make_quarter(17, deployments=120, teams=6, packages=40, advisories=200, days=stop * 2, profile=profile)
a, b = w3.Http(s3), w3.Http(s4)
world = w3.World(q, a, 3)
for _ in range(stop):
    world.step()
doc = a.client.get("/_test/export", timeout=10).json()
print("export format", doc["format"], "day", doc["day"])
t = time.time()
r = b.client.post("/_test/import", json=doc, timeout=10); print("import", r.status_code, round(time.time() - t, 2))
assert r.status_code == 204
world.service = b
world.replay_last(); print("replay ok")
day = doc["day"]
H = {"Authorization": "Bearer " + world.ops}
S = {"Authorization": "Bearer " + world.scanner}
get = lambda p, **k: b.client.get(p, headers=H, **k)
assert get("/summary", params={"as_of": day - 1}).status_code == 200      # exposure-3: no as_of floor
assert get("/summary", params={"as_of": day - 1, "known": day - 1}).status_code == 422   # known below imported day
assert get("/summary", params={"as_of": day - 1, "known": day}).status_code == 200
assert get("/summary", params={"as_of": day, "known": day}).status_code == 200
assert get("/exposures", params={"as_of": 0, "known": day}).status_code == 200
dep = world.quarter["reset"]["deployments"][0]["deployment_id"]
cur = get("/deployments/" + dep).json()["deployment"]
def scan(d):
    return b.client.post("/deployments/%s/scans" % dep, headers={**S, "Idempotency-Key": "k-%d-%s" % (d, time.time())},
                         json={"day": d, "packages": cur["packages"]})
r = scan(day - 1); assert r.status_code == 409 and r.json()["error"]["code"] == "stale_time", r.text
print("scan before imported day refused")
ex = get("/exposures", params={"limit": 3}).json()["exposures"]
print("sample exposure", ex[0] if ex else None)
assert all("accepted_until" in e for e in ex)
world.play()
w3.audit(world)
print("continued on stage 4: loss", world.result.loss, "slowest %.3f" % b.slowest)
