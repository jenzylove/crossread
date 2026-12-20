"""Differential test: the current planner against another build's plan.py (path in OLD_PLAN, default
/tmp/oldplan/plan_old.py) on random, dense fleets.  Usage: python difffuzz.py SEED TRIALS [dense|chain]"""
import importlib.util, os, random, sys, time
sys.path.insert(0, "../app")
import state as S
import plan as new_plan
from validate import order
spec = importlib.util.spec_from_file_location("plan_old", os.environ.get("OLD_PLAN", "/tmp/oldplan/plan_old.py"))
old_plan = importlib.util.module_from_spec(spec); spec.loader.exec_module(old_plan)
new_plan.MERGE_AT = int(os.environ.get("MERGE_AT", new_plan.MERGE_AT))
mode = sys.argv[3] if len(sys.argv) > 3 else "dense"

def build(rng):
    eco = rng.choice(["plain", "wren", "crane"])
    ver = {"plain": lambda i: "1.%d.0" % i, "wren": lambda i: "1.%d.0" % i, "crane": lambda i: "1.%d-1" % i}[eco]
    npk = rng.randint(5, 10) if mode == "dense" else rng.randint(4, 7)
    names = ["p%02d" % i for i in range(npk)]
    nd = rng.randint(2, 6)
    reset = {"teams": [{"team_id": "t", "token": "tt"}],
             "deployments": [{"deployment_id": "d%d" % i, "team_id": "t", "criticality": rng.randint(1, 5), "windows": [0]} for i in range(nd)],
             "feed_token": "f", "scanner_token": "s", "ops_token": "o"}
    st = S.State(S.validate_reset(reset))
    nv = {n: rng.randint(3, 6) for n in names}
    narrow = rng.random() < .4
    def rq(q):
        c = rng.randint(1, nv[q] - 1)
        lo = None if rng.random() < .15 else ver(max(0, c - rng.randint(0, 2 if narrow else 4)))
        hi = None if (not narrow and rng.random() < .5) else ver(min(nv[q], c + rng.randint(1, 2)))
        if lo is not None and hi is not None and order(eco, lo) >= order(eco, hi): lo = None
        return {"package": q, "range": {"introduced": lo, "fixed": hi}}
    for ix, n in enumerate(names):
        for i in range(nv[n]):
            others = [m for m in names if m != n]
            if mode == "dense": cnt = rng.randint(1, min(5, len(others)))
            else: cnt = 1
            qs = rng.sample(others, cnt) if mode == "dense" else [names[(ix + 1) % npk]] + ([names[ix - 1]] if rng.random() < .15 else [])
            qs = [q for q in dict.fromkeys(qs) if q != n]
            st.apply_event("feed", {"type": "release", "ecosystem": eco, "package": n, "version": ver(i), "day": 0, "requires": [rq(q) for q in qs]})
    for n in names:
        if rng.random() < .15 and nv[n] > 2:
            st.apply_event("feed", {"type": "yank", "ecosystem": eco, "package": n, "version": ver(rng.randint(1, nv[n] - 1)), "day": 0})
    for d in reset["deployments"]:
        pk = [{"ecosystem": eco, "package": n, "version": ver(0 if rng.random() < .8 else rng.randint(0, nv[n] - 1))} for n in names if rng.random() < .85]
        st.apply_event("scanner", {"type": "scan", "deployment_id": d["deployment_id"], "day": 0, "packages": pk})
    for i in range(rng.randint(2, 2 * npk)):
        n = rng.choice(names)
        st.apply_event("feed", {"type": "advisory", "advisory_id": "A%d" % i, "ecosystem": eco, "package": n,
                                "ranges": [{"introduced": None, "fixed": ver(rng.randint(1, nv[n] - 1))}], "severity": rng.randint(10, 100), "likelihood": 1, "day": 0})
    return st

rng = random.Random(int(sys.argv[1])); n = int(sys.argv[2]); bad = nonempty = 0; tn = to = 0.0
for i in range(n):
    st = build(rng); slots = rng.choice([2, 3, 5, 8, 12, 20, 40])
    S.Planner = old_plan.Planner; t = time.time(); want = st.make_plan(0, slots); to += time.time() - t
    S.Planner = new_plan.Planner; t = time.time(); got = st.make_plan(0, slots); tn += time.time() - t
    nonempty += bool(want)
    if got != want:
        bad += 1
        if bad < 4: print("MISMATCH", slots, "got", len(got), "want", len(want))
print("trials", n, "nonempty", nonempty, "mismatches", bad, "old %.1fs new %.1fs" % (to, tn))
