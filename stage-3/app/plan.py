"""Plan construction (stage 3 starting policy).

WALK adds single upgrades in the ranked order of open exposures, restarting from the top after
every addition; when a whole pass adds nothing, SET looks for the smallest set of upgrades of one
deployment that closes the first closable exposure while rule 3 (requirements keep holding) and
the slot limit hold, and adds it.  Searches are exact (breadth-first by set size, every way of
mending a broken requirement).  Results of failed attempts are kept until something they depend
on changes: the plan's upgrades of the same requirement-connected part of the deployment, or a
new shared-slot group.
"""
import bisect
import heapq
import time

from validate import order

NODE_BUDGET = 60000          # states expanded by one set search before it gives up
TIME_BUDGET = 0.5            # seconds for the whole plan: past it, stop searching (never invalid)


def in_range(vk, a, b):
    return (a is None or vk >= a) and (b is None or vk < b)


def broken_in(st, base, assign):
    """Rule 3 for one deployment: with `assign` ({package: version key}) applied to what it runs
    (`base`), the first requirement on or of a moved package that does not hold, else None."""
    rels = st.releases
    for k, vk in assign.items():
        rec = rels[k]["by_key"].get(vk)
        if rec is not None:
            for q, (a, b) in rec["req_t"]:
                vq = assign[q] if q in assign else base.get(q)
                if vq is None or not in_range(vq, a, b):
                    return k, q, a, b
    for q, vq in assign.items():
        for k in st.req_by.get(q, ()):
            if k in assign:
                continue
            vk = base.get(k)
            if vk is None:
                continue
            rec = rels[k]["by_key"].get(vk)
            if rec is not None:
                r = rec["req_map"].get(q)
                if r is not None and not in_range(vq, r[0], r[1]):
                    return k, q, r[0], r[1]
    return None


class Ent:
    __slots__ = ("i", "did", "aid", "pk", "closers", "ckeys", "status", "dead", "deadkind")

    def __init__(self, i, did, aid, pk):
        self.i, self.did, self.aid, self.pk = i, did, aid, pk
        self.closers = None      # [(vkey, text)] oldest first, computed when first needed
        self.ckeys = None
        self.status = 0          # 0 ready, 1 passed over, 2 done (or nothing can close it)
        self.dead = False        # SET found no set
        self.deadkind = 0        # 1 structural, 2 depends on slot costs


class Planner:
    def __init__(self, st, day, slots, cands, started):
        """cands: [(did, aid, pk, running text)] in ranked order."""
        self.st, self.day, self.slots = st, day, slots
        self.ents = [Ent(i, did, aid, pk) for i, (did, aid, pk, _) in enumerate(cands)]
        self.running = [c[3] for c in cands]
        self.by_dep, self.by_pk, self.by_pair = {}, {}, {}
        for e in self.ents:
            self.by_dep.setdefault(e.did, []).append(e)
            self.by_pk.setdefault(e.pk, []).append(e)
            self.by_pair.setdefault((e.did, e.pk), []).append(e)
        self.pairs = set()       # (did, pk) already upgraded in the plan
        self.assign = {}         # did -> {pk: vkey}
        self.texts = {}          # did -> {pk: text}
        self.ups = []            # [(did, pk, vkey, text)] in the order added
        self.plain = 0
        self.groups = {}         # (pk, vkey) -> count, non-plain only
        self.group_pk = {}       # pk -> number of groups of pk
        self.base = {}           # did -> {pk: vkey} what it runs
        self.comps = {}          # did -> {pk: component}
        self.newer_memo = {}
        self.closer_memo = {}
        self.dead_cost = set()
        self.heap = list(range(len(self.ents)))
        self.inheap = [True] * len(self.ents)
        self.deadline = started + TIME_BUDGET
        self.inexact = False

    # ---- helpers ----------------------------------------------------------------------

    def used(self):
        return self.plain + len(self.groups)

    def base_of(self, did):
        b = self.base.get(did)
        if b is None:
            dep = self.st.deployments[did]
            b = self.base[did] = {pk: order(pk[0], text) for pk, text in dep["packages"].items()}
        return b

    def comp_of(self, did):
        c = self.comps.get(did)
        if c is None:
            run, st = self.base_of(did), self.st
            c, n = {}, 0
            for pk in run:
                if pk in c:
                    continue
                n += 1
                c[pk] = n
                stack = [pk]
                while stack:
                    x = stack.pop()
                    for nb in (st.req_by.get(x, ()), st.req_of.get(x, ())):
                        for y in nb:
                            if y in run and y not in c:
                                c[y] = n
                                stack.append(y)
            self.comps[did] = c
        return c

    def closers_of(self, e):
        if e.closers is None:
            e.closers = self.st.closers(e.aid, e.pk, self.running[e.i], self.closer_memo)
            e.ckeys = [k for k, _ in e.closers]
            if not e.closers:
                e.status = 2
        return e.closers

    def broken(self, did, assign):
        return broken_in(self.st, self.base_of(did), assign)

    def newer(self, did, pk):
        """Released, non-yanked versions of `pk` newer than what `did` runs: [(vkey, text)]."""
        base = self.base_of(did).get(pk)
        if base is None:
            return []
        k = (pk, base)
        got = self.newer_memo.get(k)
        if got is None:
            rel = self.st.releases[pk]
            vs = rel["sorted"]
            got = []
            for i in range(bisect.bisect_right(vs, base), len(vs)):
                r = rel["by_key"][vs[i]]
                if r["yanked"] is None:
                    got.append((vs[i], r["version"]))
            self.newer_memo[k] = got
        return got

    def cost_of(self, items):
        """Slots the (pk, vkey) items add to the plan."""
        c = 0
        for pk, vk in items:
            if pk[0] == "plain" or (pk, vk) not in self.groups:
                c += 1
        return c

    # ---- adding ------------------------------------------------------------------------

    def add(self, did, items):
        """items: [(pk, vkey, text)] in listing order."""
        st = self.st
        newgroups = []
        asg = self.assign.setdefault(did, {})
        txt = self.texts.setdefault(did, {})
        for pk, vk, text in items:
            asg[pk] = vk
            txt[pk] = text
            self.ups.append((did, pk, vk, text))
            self.pairs.add((did, pk))
            if pk[0] == "plain":
                self.plain += 1
            else:
                g = (pk, vk)
                if g in self.groups:
                    self.groups[g] += 1
                else:
                    self.groups[g] = 1
                    self.group_pk[pk] = self.group_pk.get(pk, 0) + 1
                    newgroups.append(pk)
            for e in self.by_pair.get((did, pk), ()):
                e.status = 2
        for pk in newgroups:
            for e in self.by_pk.get(pk, ()):               # a join became cheaper
                if e.status == 1:
                    self.ready(e)
            for e in list(self.dead_cost):                 # cost-bound set failures may flip
                if pk in self.base_of(e.did):
                    e.dead = False
                    self.dead_cost.discard(e)
        comp = self.comp_of(did)
        touched = {comp[pk] for pk, _, _ in items if pk in comp}
        for e in self.by_dep.get(did, ()):
            if e.status != 2 and comp.get(e.pk) in touched:
                if e.status == 1:
                    self.ready(e)
                if e.dead:
                    e.dead = False
                    self.dead_cost.discard(e)

    def ready(self, e):
        e.status = 0
        if not self.inheap[e.i]:
            self.inheap[e.i] = True
            heapq.heappush(self.heap, e.i)

    # ---- the policy ---------------------------------------------------------------------

    def run(self):
        while True:
            self.walk()
            if time.monotonic() > self.deadline:
                self.inexact = True
                break
            if not self.set_step():
                break
        return [{"deployment_id": did, "ecosystem": pk[0], "package": pk[1], "version": text}
                for did, pk, vk, text in self.ups]

    def walk(self):
        heap, slots, st = self.heap, self.slots, self.st
        rels, groups = st.releases, self.groups
        tick = 0
        while heap:
            tick += 1
            if tick & 1023 == 0 and time.monotonic() > self.deadline:
                self.inexact = True
                return
            i = heapq.heappop(heap)
            self.inheap[i] = False
            e = self.ents[i]
            if e.status != 0:
                continue
            did, pk = e.did, e.pk
            if (did, pk) in self.pairs:
                e.status = 2
                continue
            used = self.plain + len(groups)
            if used >= slots and (pk[0] == "plain" or not self.group_pk.get(pk)):
                e.status = 1          # no slot is left and nothing of this package to join
                continue
            closers = self.closers_of(e)
            if not closers:
                continue
            base = self.base_of(did)
            plan = self.assign.get(did) or {}
            # requirements of other running packages on `pk` bound the versions it may move to
            lo = hi = None
            for k in st.req_by.get(pk, ()):
                if k == pk:
                    continue
                vk = plan[k] if k in plan else base.get(k)
                if vk is None:
                    continue
                rec = rels[k]["by_key"].get(vk)
                r = rec["req_map"].get(pk) if rec is not None else None
                if r is not None:
                    if r[0] is not None and (lo is None or r[0] > lo):
                        lo = r[0]
                    if r[1] is not None and (hi is None or r[1] < hi):
                        hi = r[1]
            ck = e.ckeys
            i0 = bisect.bisect_left(ck, lo) if lo is not None else 0
            i1 = bisect.bisect_left(ck, hi) if hi is not None else len(ck)
            placed = False
            plain = pk[0] == "plain"
            for j in range(i0, i1):
                vk, text = closers[j]
                if used + (0 if (not plain and (pk, vk) in groups) else 1) > slots:
                    continue
                ok = True
                for q, (a, b) in rels[pk]["by_key"][vk]["req_t"]:
                    vq = plan[q] if q in plan else base.get(q)
                    if vq is None or not in_range(vq, a, b):
                        ok = False
                        break
                if ok:
                    self.add(did, [(pk, vk, text)])
                    placed = True
                    break
            if not placed:
                e.status = 1

    def set_step(self):
        for e in self.ents:
            if e.status == 2 or (e.did, e.pk) in self.pairs or e.dead:
                continue
            if self.closers_of(e) is not None and e.status == 2:
                continue
            if time.monotonic() > self.deadline:
                self.inexact = True
                return False
            found, kind = self.find_set(e)
            if found is None:
                e.dead, e.deadkind = True, kind
                if kind == 2:
                    self.dead_cost.add(e)
                continue
            self.add(e.did, list(found))
            return True
        return False

    def find_set(self, e):
        """Smallest set of upgrades of e's deployment that includes e's package at one of its
        closing versions, keeps rule 3 and the slot limit; ties: smallest in canonical order.
        -> (set or None, kind of failure)"""
        did = e.did
        remaining = self.slots - self.used()
        if remaining <= 0 and (e.pk[0] == "plain" or not self.group_pk.get(e.pk)):
            return None, 2
        plan = self.assign.get(did) or {}
        pruned = False
        level, seen = [], set()
        for vk, text in e.closers:
            state = ((e.pk, vk, text),)
            if self.cost_of([(pk, v) for pk, v, _ in state]) > remaining:
                pruned = True
                continue
            seen.add(state)
            level.append(state)
        nodes = 0
        base = self.base_of(did)
        while level:
            valid, nxt = [], []
            for state in level:
                nodes += 1
                if nodes > NODE_BUDGET or (nodes & 255 == 0 and time.monotonic() > self.deadline):
                    self.inexact = True
                    return None, 1
                assign = dict(plan)
                for pk, vk, _ in state:
                    assign[pk] = vk
                brk = broken_in(self.st, base, assign)
                if brk is None:
                    valid.append(state)
                    continue
                if valid:
                    continue
                k, q, a, b = brk
                opts = []
                if q in base and q not in assign:
                    for vk, text in self.newer(did, q):
                        if in_range(vk, a, b):
                            opts.append((q, vk, text))
                if k in base and k not in assign:
                    for vk, text in self.newer(did, k):
                        opts.append((k, vk, text))
                for o in opts:
                    ns = tuple(sorted(state + (o,)))
                    if ns in seen:
                        continue
                    seen.add(ns)
                    if self.cost_of([(pk, v) for pk, v, _ in ns]) > remaining:
                        pruned = True
                        continue
                    nxt.append(ns)
            if valid:
                return min(valid), 0
            level = nxt
        return None, 2 if pruned else 1
