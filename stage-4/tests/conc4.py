import sys, time, threading, httpx, random, collections
sys.path.insert(0, "/Users/mac/Documents/hackathons/starfield-buildathon-2026/challenges/exposure/test")
import world_3, world_4 as sim
url, profile = sys.argv[1], sys.argv[2]
q = sim.make_quarter(15, **world_3.largest(profile), profile=profile); svc = sim.Http(url); w = sim.World(q, svc, 4); w.play()
if len(sys.argv) > 3 and sys.argv[3] == "import":
    ex = svc.client.get("/_test/export", timeout=30).content
    t = time.monotonic(); r = svc.client.post("/_test/import", content=ex, headers={"Content-Type": "application/json"}, timeout=30); print("import", r.status_code, round(time.monotonic() - t, 2), "MB", len(ex) // 10**6)
h = {"Authorization": "Bearer " + w.ops}; deps = list(w.deployments); top = w.accepted
st = collections.defaultdict(lambda: [0, 0.0, 0]); lock = threading.Lock(); end = time.monotonic() + 20
def worker(i):
    c = httpx.Client(base_url=url, timeout=10); j = 0; rng = random.Random(i)
    while time.monotonic() < end:
        j += 1; d = rng.randint(0, top)
        p = [f"/summary?as_of={d}&known={min(top, d + rng.randint(0, 20))}", f"/exposures?limit=500&as_of={d}&known={min(top, d + rng.randint(0, 20))}", f"/summary?as_of={d}", f"/exposures?limit=500&as_of={d}", f"/exposures?as_of={d}&limit=100&after={rng.choice(deps)}/A", f"/deployments/{rng.choice(deps)}?as_of={d}", "/summary", "/exposures?limit=500"][j % 8]
        t = time.monotonic(); r = c.get(p, headers=h); dt = time.monotonic() - t
        assert r.status_code == 200, (p, r.status_code, r.text[:100])
        k = p.split("?")[0] if "deployments" not in p else "/deployments/{id}"
        k += "?as_of" if "as_of" in p else ""
        with lock:
            s = st[k]; s[0] += 1; s[1] = max(s[1], dt); s[2] += dt > 1.0
ths = [threading.Thread(target=worker, args=(i,)) for i in range(50)]
[x.start() for x in ths]; [x.join() for x in ths]
for k, v in st.items(): print(k, "n=%d max=%.2fs over1s=%d" % tuple(v))
