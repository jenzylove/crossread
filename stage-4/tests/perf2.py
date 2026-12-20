import sys, time
sys.path.insert(0, "/Users/mac/Documents/hackathons/starfield-buildathon-2026/challenges/exposure/test")
sys.path.insert(0, "/Users/mac/Documents/hackathons/starfield-buildathon-2026")
import world_2 as w
base, days = sys.argv[1], int(sys.argv[2])
seed = int(sys.argv[3]) if len(sys.argv) > 3 else 7
big = w.largest()
q = w.make_quarter(seed, **{**big, "days": days})
svc = w.Http(base)
t = time.time()
world = w.World(q, svc, 2)
world.play()
w.audit(world)
print("loss", world.result.loss, "calls", svc.calls, "slowest %.3f" % svc.slowest, "elapsed %.1f" % (time.time() - t))
