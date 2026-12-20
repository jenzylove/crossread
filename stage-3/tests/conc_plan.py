"""50 concurrent plan requests (distinct days) plus readers on a fleet built by verify/hunt.py.
Usage: python conc_plan.py URL [slots]   (run hunt.py against URL first; it leaves its fleet and plan for day 1)"""
import sys, threading, time, json, httpx
url = sys.argv[1]; slots = int(sys.argv[2]) if len(sys.argv) > 2 else 100
doc = httpx.get(url + "/_test/export", timeout=300).json(); ops = {"Authorization": "Bearer " + doc["reset"]["ops_token"]}
res = []; lock = threading.Lock()
def plan(i):
    c = httpx.Client(base_url=url, timeout=600); t = time.time()
    r = c.post("/plans", json={"day": 2 + i, "slots": slots}, headers={**ops, "Idempotency-Key": "cp%d" % i}); dt = time.time() - t
    with lock: res.append(("plan", r.status_code, dt))
def read(i):
    c = httpx.Client(base_url=url, timeout=600)
    for j in range(5):
        t = time.time(); r = c.get("/summary", headers=ops); dt = time.time() - t
        with lock: res.append(("read", r.status_code, dt))
ths = [threading.Thread(target=plan, args=(i,)) for i in range(50)] + [threading.Thread(target=read, args=(i,)) for i in range(10)]
t0 = time.time(); [t.start() for t in ths]; [t.join() for t in ths]
for kind in ("plan", "read"):
    xs = [r for r in res if r[0] == kind]; codes = {}
    for _, c, _ in xs: codes[c] = codes.get(c, 0) + 1
    print(kind, "n=%d" % len(xs), codes, "max %.2fs" % max(x[2] for x in xs), "median %.2fs" % sorted(x[2] for x in xs)[len(xs) // 2])
print("wall %.1fs" % (time.time() - t0))
