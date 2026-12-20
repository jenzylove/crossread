import random, sys, time
sys.path.insert(0, "../app")
import state as S
rng = random.Random(int(sys.argv[1]) if len(sys.argv) > 1 else 1)
NP, NV, ND, NA = 30, 25, 300, 600
slots = int(sys.argv[2]) if len(sys.argv) > 2 else 36
narrow = int(sys.argv[3]) if len(sys.argv) > 3 else 2
eco = "wren"
ver = lambda i: "1.%d.0" % i
reset = {"teams": [{"team_id": "t", "token": "tt"}], "deployments": [{"deployment_id": "d%03d" % i, "team_id": "t", "criticality": rng.randint(1, 5), "windows": [0, 1, 2, 3, 4, 5, 6]} for i in range(ND)], "feed_token": "f", "scanner_token": "s", "ops_token": "o"}
st = S.State(S.validate_reset(reset))
names = ["p%02d" % i for i in range(NP)]
for i, n in enumerate(names):
    for v in range(NV):
        reqs = []
        for q in rng.sample(names[:i] + names[i+1:], rng.randint(1, 3)):
            qi = names.index(q); c = rng.randint(0, NV - 1)
            reqs.append({"package": q, "range": {"introduced": ver(max(0, c - narrow)), "fixed": ver(c + narrow)}})
        st.apply_event("feed", {"type": "release", "ecosystem": eco, "package": n, "version": ver(v), "day": 0, "requires": reqs})
for d in reset["deployments"]:
    pk = [{"ecosystem": eco, "package": n, "version": ver(rng.randint(0, NV - 4))} for n in names]
    st.apply_event("scanner", {"type": "scan", "deployment_id": d["deployment_id"], "day": 0, "packages": pk})
for i in range(NA):
    n = rng.choice(names)
    st.apply_event("feed", {"type": "advisory", "advisory_id": "A%03d" % i, "ecosystem": eco, "package": n, "ranges": [{"introduced": None, "fixed": ver(rng.randint(3, NV - 1))}], "severity": rng.randint(10, 100), "likelihood": 1, "day": 0})
print("open exposures", sum(len(o) for o in st.open.values()))
t = time.time(); up = st.make_plan(0, slots); print("plan", len(up), "upgrades in %.3fs" % (time.time() - t))
