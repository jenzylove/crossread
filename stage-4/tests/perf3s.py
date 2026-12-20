import sys, time
sys.path.insert(0, "/Users/mac/Documents/hackathons/starfield-buildathon-2026/challenges/exposure/test")
sys.path.insert(0, "/Users/mac/Documents/hackathons/starfield-buildathon-2026")
import world_3 as w
base, profile, days, seed = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
allpast = len(sys.argv) > 5 and sys.argv[5] == "all"
big = w.largest(profile)
q = w.make_quarter(seed, **{**big, "days": days}, profile=profile)
import os
if os.environ.get("SLOTS"):
    for ev in q["days"]: ev["slots"] = int(os.environ["SLOTS"])
svc = w.Http(base)
t = time.time()
world = w.World(q, svc, 3)
slow = []
orig = svc._timed
world.play()
print("played in %.1fs; calls %d slowest %.3f" % (time.time() - t, svc.calls, svc.slowest))
t = time.time()
w.audit(world, "all" if allpast else None)
print("audit ok %.1fs; loss %d slowest %.3f" % (time.time() - t, world.result.loss, svc.slowest))
