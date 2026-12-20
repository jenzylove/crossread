"""Play part of a quarter on the stage-1 service, export, import into stage 2, continue."""
import sys, time, json
sys.path.insert(0, "/Users/mac/Documents/hackathons/starfield-buildathon-2026/challenges/exposure/test")
sys.path.insert(0, "/Users/mac/Documents/hackathons/starfield-buildathon-2026")
import world_1 as w1
s1, s2, stop = sys.argv[1], sys.argv[2], int(sys.argv[3])
q = w1.make_quarter(11, deployments=120, teams=8, packages=40, advisories=200, days=stop * 2)
a, b = w1.Http(s1), w1.Http(s2)
world = w1.World(q, a, 1)
for _ in range(stop):
    world.step()
doc = a.client.get("/_test/export", timeout=10).json()
print("export format", doc["format"])
t = time.time()
r = b.client.post("/_test/import", json=doc, timeout=10); print("import", r.status_code, round(time.time() - t, 2))
assert r.status_code == 204
world.service = b
world.replay_last()                       # a response completed before the export, repeated exactly
print("replay ok")
old_token_status = b.client.get("/summary", headers={"Authorization": "Bearer nope"}).status_code
world.play()
w1.audit(world)
print("continued on stage 2: loss", world.result.loss, "slowest %.3f" % b.slowest)
