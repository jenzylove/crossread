import sys, random
sys.argv = [sys.argv[0], "7", "0"]
exec(open("fuzz_plan.py").read().split("rng = random.Random(int")[0])
import plan
rng = random.Random(99)
diff = multi = 0
for i in range(1500):
    st, eco = build(rng)
    slots = rng.randint(1, 8)
    full = st.make_plan(0, slots)
    orig = plan.Planner.set_step
    plan.Planner.set_step = lambda self: False
    walk_only = st.make_plan(0, slots)
    plan.Planner.set_step = orig
    if full != walk_only: diff += 1
print("plans where SET mattered:", diff, "of 1500")
