import sys, time, random, httpx, concurrent.futures as cf
base = sys.argv[1]
doc = httpx.get(base + "/_test/export", timeout=60).json()
H = {"Authorization": "Bearer " + doc["reset"]["ops_token"]}
hi = doc["day"]
c = httpx.Client(base_url=base, headers=H, timeout=30)
worst = {}
def t(name, path, q):
    s = time.time(); r = c.get(path, params=q); e = time.time() - s
    assert r.status_code == 200, (path, q, r.text[:100])
    worst[name] = max(worst.get(name, 0), e)
rng = random.Random(1)
for k in range(3, hi + 1, 7):
    for back in (0, 4, 9):
        if k >= back:
            d = k - back
            t("summary known", "/summary", {"as_of": d, "known": k})
            t("exposures known p1", "/exposures", {"as_of": d, "known": k, "limit": 500})
for d in range(0, hi + 1, 5):
    t("summary as_of", "/summary", {"as_of": d})
    t("exposures as_of", "/exposures", {"as_of": d, "limit": 500})
t("summary now", "/summary", {})
print({k: round(v, 3) for k, v in worst.items()})
# 50 concurrent known reads, uncached
def one(i):
    k = 3 + 7 * (i % (hi // 7)); d = max(0, k - 9 + (i % 3) * 4)
    s = time.time(); r = httpx.get(base + "/summary", params={"as_of": min(d, k), "known": k, "x": ""} if False else {"as_of": min(d, k), "known": k}, headers=H, timeout=30)
    return time.time() - s
with cf.ThreadPoolExecutor(50) as ex:
    r = list(ex.map(one, range(200)))
print("50 concurrent known summaries: max %.3f" % max(r))
