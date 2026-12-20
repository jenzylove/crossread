import sys, random, json, httpx
a, b = sys.argv[1], sys.argv[2]
doc = httpx.get(a + "/_test/export", timeout=60).json()
ops = doc["reset"]["ops_token"]; H = {"Authorization": "Bearer " + ops}
hi = doc["day"]
rng = random.Random(5)
n = bad = 0
for _ in range(120):
    k = rng.randint(0, hi); d = rng.randint(0, k)
    for path, q in (("/summary", {"as_of": d, "known": k}), ("/exposures", {"as_of": d, "known": k, "limit": 500}),
                    ("/summary", {"as_of": d}), ("/exposures", {"as_of": d, "limit": 500}), ("/deployments/d1", {"as_of": d})):
        ra = httpx.get(a + path, params=q, headers=H, timeout=30); rb = httpx.get(b + path, params=q, headers=H, timeout=30)
        n += 1
        if (ra.status_code, ra.content) != (rb.status_code, rb.content):
            bad += 1; print("DIFF", path, q, ra.status_code, rb.status_code)
print("compared", n, "different", bad)
