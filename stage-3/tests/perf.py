import sys, time
sys.path.insert(0, "/Users/mac/Documents/hackathons/starfield-buildathon-2026/challenges/exposure/test")
sys.path.insert(0, "/Users/mac/Documents/hackathons/starfield-buildathon-2026")
import world_1 as w
base = sys.argv[1]
days = int(sys.argv[2]) if len(sys.argv) > 2 else 180
q = w.make_quarter(7, **{k: v for k, v in w.largest().items()}) if days == 180 else w.make_quarter(7, deployments=300, teams=20, packages=100, advisories=600, days=days)
svc = w.Http(base)
t = time.time()
world = w.World(q, svc)
world.play()
w.audit(world)
print("loss", world.result.loss, "calls", svc.calls, "slowest %.3f" % svc.slowest, "elapsed %.1f" % (time.time() - t))
