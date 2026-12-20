"""Play part of a stage-2 quarter on the stage-2 service, export, import into stage 3, continue."""
import sys, time
sys.path.insert(0, "/Users/mac/Documents/hackathons/starfield-buildathon-2026/challenges/exposure/test")
sys.path.insert(0, "/Users/mac/Documents/hackathons/starfield-buildathon-2026")
import world_2 as w2
s2, s3, stop = sys.argv[1], sys.argv[2], int(sys.argv[3])
q = w2.make_quarter(13, deployments=150, teams=8, packages=50, advisories=250, days=stop * 2)
a, b = w2.Http(s2), w2.Http(s3)
world = w2.World(q, a, 2)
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
assert b.client.get("/summary", params={"as_of": day - 1}, headers=H).status_code == 422
assert b.client.get("/summary", params={"as_of": day}, headers=H).status_code == 200
assert b.client.get("/deployments/d001", params={"as_of": day - 1}, headers=H).status_code == 422
assert b.client.get("/exposures", params={"as_of": day - 1}, headers=H).status_code == 422
ex = b.client.get("/exposures", params={"limit": 3}, headers=H).json()["exposures"]
print("sample exposure", ex[0])
assert all("via" in e for e in ex)
world.play()
w2.audit(world)
print("continued on stage 3: loss", world.result.loss, "slowest %.3f" % b.slowest)
