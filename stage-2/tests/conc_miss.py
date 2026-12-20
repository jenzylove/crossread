"""50 readers that always miss the response cache (varying `after`) plus one writer."""
import sys, time, threading, httpx, random, uuid
sys.path.insert(0, "/Users/mac/Documents/hackathons/starfield-buildathon-2026/challenges/exposure/test")
import world_1 as sim
url = sys.argv[1]
q = sim.make_quarter(15, **sim.largest()); svc = sim.Http(url); w = sim.World(q, svc, 1); w.play()
h = {"Authorization": "Bearer " + w.ops}; deps = list(w.deployments)
end = time.monotonic() + 15; slow = []; n = [0]; lock = threading.Lock()
def reader(i):
    c = httpx.Client(base_url=url, timeout=10); j = 0
    while time.monotonic() < end:
        j += 1
        p = "/exposures?limit=500&after=%s/A%d" % (random.choice(deps), j) if j % 2 else "/exposures?after=%s/A" % random.choice(deps)
        t = time.monotonic(); c.get(p, headers=h); dt = time.monotonic() - t
        with lock:
            n[0] += 1; slow.append(dt)
def writer():
    c = httpx.Client(base_url=url, timeout=10); day = w.accepted; k = 0
    while time.monotonic() < end:
        k += 1
        t = time.monotonic()
        r = c.post("/releases", headers={**h, "Authorization": "Bearer " + w.feed, "Idempotency-Key": uuid.uuid4().hex}, json={"package": "zz%d" % k, "version": "1.0.0", "day": day})
        with lock: slow.append(time.monotonic() - t)
        time.sleep(0.01)
ths = [threading.Thread(target=reader, args=(i,)) for i in range(50)] + [threading.Thread(target=writer)]
[x.start() for x in ths]; [x.join() for x in ths]
slow.sort(); print("n", len(slow), "p50 %.3f p99 %.3f max %.3f" % (slow[len(slow)//2], slow[int(len(slow)*.99)], slow[-1]), "over1s", sum(s > 1 for s in slow))
