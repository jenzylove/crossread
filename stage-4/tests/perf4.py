import sys, time
sys.path.insert(0, "/Users/mac/Documents/hackathons/starfield-buildathon-2026/challenges/exposure/test")
sys.path.insert(0, "/Users/mac/Documents/hackathons/starfield-buildathon-2026")
import world_3
import world_4 as w
base, profile, days, seed = sys.argv[1], sys.argv[2], int(sys.argv[3]), int(sys.argv[4])
allpast = len(sys.argv) > 5 and sys.argv[5] == "all"
scale = sys.argv[6] if len(sys.argv) > 6 else "big"
if scale == "big":
    size = world_3.largest(profile)
else:
    size = dict(deployments=40, teams=4, packages=30, advisories=60)
q = w.make_quarter(seed, **{**size, "days": days}, profile=profile)
svc = w.Http(base)
t = time.time()
world = w.World(q, svc, 4)
world.play()
print("played in %.1fs; calls %d slowest %.3f" % (time.time() - t, svc.calls, svc.slowest), flush=True)
t = time.time()
w.audit(world, "all" if allpast else None)
print("audit ok %.1fs; loss %d slowest %.3f" % (time.time() - t, world.result.loss, svc.slowest))
