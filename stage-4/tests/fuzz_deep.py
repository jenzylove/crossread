"""Compare the service's planner with a literal, brute-force reading of the stage-3 policy."""
import itertools, random, sys
sys.path.insert(0, "../app")
import state as S
import os, plan as _plan
_plan.MERGE_AT = int(os.environ.get('MERGE_AT', _plan.MERGE_AT))
from validate import order

def build(rng):
    eco = rng.choice(["plain", "wren", "crane"])
    ver = {"plain": lambda i: "1.%d.0" % i, "wren": lambda i: "1.%d.0" % i, "crane": lambda i: "1.%d-1" % i}[eco]
    npk = rng.randint(4, 5)
    names = ["p%d" % i for i in range(npk)]
    reset = {"teams": [{"team_id": "t", "token": "tt"}],
             "deployments": [{"deployment_id": "d%d" % i, "team_id": "t", "criticality": rng.randint(1, 5), "windows": [0]} for i in range(rng.randint(1, 3))],
             "feed_token": "f", "scanner_token": "s", "ops_token": "o"}
    st = S.State(S.validate_reset(reset))
    nv = {n: rng.randint(3, 5) for n in names}
    def rng_req(q):
        lo = None if rng.random() < .1 else ver(rng.randint(1, nv[q] - 1))
        hi = None if rng.random() < .4 else ver(rng.randint(2, nv[q]))
        if lo is not None and hi is not None and order(eco, lo) >= order(eco, hi): lo = None
        return {"package": q, "range": {"introduced": lo, "fixed": hi}}
    for n in names:
        for i in range(nv[n]):
            ix = names.index(n)
            reqs = []
            if ix + 1 < len(names) and rng.random() < .85: reqs.append(rng_req(names[ix + 1]))
            if ix > 0 and rng.random() < .12: reqs.append(rng_req(names[ix - 1]))
            st.apply_event("feed", {"type": "release", "ecosystem": eco, "package": n, "version": ver(i), "day": 0, "requires": reqs})
    for i, n in enumerate(names):
        if rng.random() < .1:
            st.apply_event("feed", {"type": "yank", "ecosystem": eco, "package": n, "version": ver(rng.randint(1, nv[n] - 1)), "day": 0}) if nv[n] > 1 else None
    for d in reset["deployments"]:
        pk = [{"ecosystem": eco, "package": n, "version": ver(0 if rng.random() < .85 else rng.randint(0, nv[n] - 1))} for n in names if rng.random() < .97]
        st.apply_event("scanner", {"type": "scan", "deployment_id": d["deployment_id"], "day": 0, "packages": pk})
    for i in range(rng.randint(1, 3)):
        n = names[0] if rng.random() < .7 else rng.choice(names)
        fixed = ver(rng.randint(1, nv[n] - 1))
        st.apply_event("feed", {"type": "advisory", "advisory_id": "A%d" % i, "ecosystem": eco, "package": n,
                                "ranges": [{"introduced": None, "fixed": fixed}], "severity": rng.randint(10, 100), "likelihood": 1, "day": 0})
    return st, eco

def naive(st, day, slots):
    L = []
    for did in st.dep_ids:
        dep = st.deployments[did]
        if day % 7 not in dep["windows"] or st.frozen(dep, day): continue
        for aid, ex in st.open[did].items():
            pk = (ex["ecosystem"], ex["package"])
            memo = {}
            cl = st.closers(aid, pk, ex["version"], memo)
            if cl: L.append((-st.weight(did, aid, ex, day), did, aid, pk, cl))
    L.sort(key=lambda x: (x[0], x[1], x[2]))
    ups = []
    def cost(u):
        plain = sum(1 for _, pk, _, _ in u if pk[0] == "plain")
        return plain + len({(pk, vk) for _, pk, vk, _ in u if pk[0] != "plain"})
    def base(did): return {pk: order(pk[0], t) for pk, t in st.deployments[did]["packages"].items()}
    def broken(did, u):
        b = base(did); assign = {pk: vk for d, pk, vk, _ in u if d == did}
        run = dict(b); run.update(assign)
        for k, vk in run.items():
            rec = st.releases[k]["by_key"].get(vk)
            if not rec: continue
            for q, (a, bb) in rec["req_t"]:
                if k in assign or q in assign:
                    vq = run.get(q)
                    if vq is None or not ((a is None or vq >= a) and (bb is None or vq < bb)): return True
        return False
    def newer(did, pk):
        b = base(did).get(pk)
        if b is None: return []
        rel = st.releases[pk]
        return [(k, rel["by_key"][k]["version"]) for k in rel["sorted"] if k > b and rel["by_key"][k]["yanked"] is None]
    while True:
        added = False
        for _, did, aid, pk, cl in L:
            if any(d == did and p == pk for d, p, _, _ in ups): continue
            for vk, t in cl:
                trial = ups + [(did, pk, vk, t)]
                if cost(trial) <= slots and not broken(did, trial):
                    ups = trial; added = True; break
            if added: break
        if added: continue
        for _, did, aid, pk, cl in L:
            if any(d == did and p == pk for d, p, _, _ in ups): continue
            pks = [p for p in base(did) if not any(d == did and p == q for d, q, _, _ in ups)]
            opts = [[None] + newer(did, p) for p in pks]
            best = None
            for combo in itertools.product(*opts):
                chosen = [(p, c[0], c[1]) for p, c in zip(pks, combo) if c is not None]
                if not any(p == pk and any(vk == cv for cv, _ in cl) for p, vk, _ in chosen): continue
                trial = ups + [(did, p, vk, t) for p, vk, t in chosen]
                if cost(trial) > slots or broken(did, trial): continue
                key = (len(chosen), sorted(chosen))
                if best is None or key < best: best = key
            if best is not None:
                ups = ups + [(did, p, vk, t) for p, vk, t in best[1]]
                added = True; break
        if not added: break
    return [{"deployment_id": d, "ecosystem": p[0], "package": p[1], "version": t} for d, p, _, t in ups]

rng = random.Random(int(sys.argv[1]) if len(sys.argv) > 1 else 1)
n = int(sys.argv[2]) if len(sys.argv) > 2 else 2000
bad = nonempty = sets = 0
for i in range(n):
    st, eco = build(rng)
    slots = rng.randint(3, 8)
    want = naive(st, 0, slots)
    got = st.make_plan(0, slots)
    nonempty += bool(want)
    if got != want:
        bad += 1
        if bad < 4: print("MISMATCH", slots, "got", got, "want", want)
print("trials", n, "nonempty", nonempty, "mismatches", bad)
