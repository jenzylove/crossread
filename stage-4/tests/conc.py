import json, sys, threading, urllib.request, urllib.error, uuid, time
B = sys.argv[1]
def post(path, tok, body, key):
    req = urllib.request.Request(B+path, data=json.dumps(body).encode(), method="POST",
        headers={"Authorization": "Bearer "+tok, "Idempotency-Key": key})
    try:
        r = urllib.request.urlopen(req, timeout=5); return r.status, r.read()
    except urllib.error.HTTPError as e: return e.code, e.read()
urllib.request.urlopen(urllib.request.Request(B+"/_test/reset", method="POST", data=json.dumps({"teams":[],"deployments":[],"feed_token":"f","scanner_token":"s","ops_token":"o"}).encode()))
res = []; t0 = time.time()
def go(i, same): res.append(post("/releases","f",{"package":"p","version":"1.0.0","day":0}, "same" if same else uuid.uuid4().hex))
for same in (False, True):
    res.clear(); ts=[threading.Thread(target=go,args=(i,same)) for i in range(50)]
    [t.start() for t in ts]; [t.join() for t in ts]
    from collections import Counter
    print("same key" if same else "diff keys", Counter(r[0] for r in res), len(set(r[1] for r in res)))
    if not same: post("/_test/reset","", {}, "x")
    urllib.request.urlopen(urllib.request.Request(B+"/_test/reset", method="POST", data=json.dumps({"teams":[],"deployments":[],"feed_token":"f","scanner_token":"s","ops_token":"o"}).encode()))
print("elapsed", time.time()-t0)
