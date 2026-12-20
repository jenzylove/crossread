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

from validate import order

# A plan never depends on the clock or the load.  The only limit left is a deterministic count of
# states one set search may expand; version classes (below) keep real fleets far under it.
NODE_BUDGET = 1000000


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


def stuck(st, base, assign):
    """True when a requirement of a moved package can no longer be mended: the package it needs
    has moved to a version outside the range, or is not running at all.  No further upgrade
    changes that."""
    rels = st.releases
    for k, vk in assign.items():
        rec = rels[k]["by_key"].get(vk)
        if rec is not None:
            for q, (a, b) in rec["req_t"]:
                if q in assign:
                    if not in_range(assign[q], a, b):
                        return True
                elif q not in base:
                    return True
    return False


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
        self.inexact = False
        self.bounds_memo = {}
        self.pair_memo = {}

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

    def bounds_of(self, pk):
        """Every version boundary that a requirement of some release puts on `pk`."""
        b = self.bounds_memo.get(pk)
        if b is None:
            rels, got = self.st.releases, set()
            for k in self.st.req_by.get(pk, ()):
                for rec in rels[k]["by_key"].values():
                    r = rec["req_map"].get(pk)
                    if r is not None:
                        if r[0] is not None:
                            got.add(r[0])
                        if r[1] is not None:
                            got.add(r[1])
            b = self.bounds_memo[pk] = sorted(got)
        return b

    def classes(self, pk, items):
        """The versions of `pk` worth trying in a set.  A version is dropped when a smaller one
        stands at the same place among the boundaries that others' requirements draw, costs no
        more slots, and asks for nothing the dropped one does not already ask for: swapping the
        smaller one into any valid set keeps it valid and the same size, and the canonical order
        prefers it.  items: [(vkey, text)] ascending -> the versions kept (ascending)."""
        bounds = self.bounds_of(pk)
        by_key = self.st.releases[pk]["by_key"]
        groups = self.groups
        plain = pk[0] == "plain"
        kept = []                  # (place, cost, {q: (a, b)}, vk, text)
        for vk, text in items:
            place = bisect.bisect_right(bounds, vk)
            cost = 1 if plain or (pk, vk) not in groups else 0
            need = by_key[vk]["req_map"]
            for p2, c2, n2, _, _ in kept:
                if p2 != place or c2 > cost:
                    continue
                for q, (a, b) in n2.items():
                    r = need.get(q)
                    if r is None or (a is not None and (r[0] is None or r[0] < a)) \
                            or (b is not None and (r[1] is None or r[1] > b)):
                        break
                else:
                    break
            else:
                kept.append((place, cost, need, vk, text))
        return [(vk, text) for _, _, _, vk, text in kept]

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
            if not self.set_step():
                break
        return [{"deployment_id": did, "ecosystem": pk[0], "package": pk[1], "version": text}
                for did, pk, vk, text in self.ups]

    def walk(self):
        heap, slots, st = self.heap, self.slots, self.st
        rels, groups = st.releases, self.groups
        while heap:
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
            found, kind = self.find_set(e)
            if found is None:
                e.dead, e.deadkind = True, kind
                if kind == 2:
                    self.dead_cost.add(e)
                continue
            self.add(e.did, list(found))
            return True
        return False

    def pair_bounds(self, q, k):
        """Boundaries that the releases of `k` draw on `q`."""
        key = (q, k)
        b = self.pair_memo.get(key)
        if b is None:
            got = set()
            for rec in self.st.releases[k]["by_key"].values():
                r = rec["req_map"].get(q)
                if r is not None:
                    if r[0] is not None:
                        got.add(r[0])
                    if r[1] is not None:
                        got.add(r[1])
            b = self.pair_memo[key] = sorted(got)
        return b

    def future_key(self, state, assign, cost):
        """What the rest of a search can still notice about a partial set: two partial sets that
        move the same packages, cost the same, and agree on this are completed by exactly the same
        additions, so only the canonically smaller of them needs to be kept.
        - for each moved package, where its version stands among the boundaries drawn by the
          requirements of packages that have not moved (the ones that can still be changed);
        - for each package that has not moved, the range its moved requirers ask of it."""
        st = self.st
        rels = st.releases
        places = []
        pend = {}
        for pk, vk, _ in state:
            for k in st.req_by.get(pk, ()):
                if k not in assign:
                    places.append((pk, k, bisect.bisect_right(self.pair_bounds(pk, k), vk)))
            for q, (a, b) in rels[pk]["by_key"][vk]["req_t"]:
                if q in assign:
                    continue
                lo, hi = pend.get(q, (None, None))
                if a is not None and (lo is None or a > lo):
                    lo = a
                if b is not None and (hi is None or b < hi):
                    hi = b
                pend[q] = (lo, hi)
        places.sort()
        return (cost, tuple(pk for pk, _, _ in state), tuple(places), tuple(sorted(pend.items())))

    def mend_options(self, did, base, assign, brk, memo):
        """Ways to mend the broken requirement `brk` = (k, q, a, b): move q into the range, or
        move k itself.  Only versions no constraint distinguishes from a smaller one are tried."""
        k, q, a, b = brk
        opts = []
        if q in base and q not in assign:
            mk = (0, q, a, b)
            got = memo.get(mk)
            if got is None:
                fit = [(vk, text) for vk, text in self.newer(did, q) if in_range(vk, a, b)]
                got = memo[mk] = self.classes(q, fit)
            for vk, text in got:
                opts.append((q, vk, text))
        if k in base and k not in assign:
            mk = (1, k)
            got = memo.get(mk)
            if got is None:
                got = memo[mk] = self.classes(k, self.newer(did, k))
            for vk, text in got:
                opts.append((k, vk, text))
        return opts

    def find_set(self, e):
        """Smallest set of upgrades of e's deployment that includes e's package at one of its
        closing versions, keeps rule 3 and the slot limit; ties: smallest in canonical order.
        -> (set or None, kind of failure)

        Breadth first by set size.  A set that breaks a requirement is extended by every way of
        mending the first broken one, so every smallest valid set is reached.  The number of
        states is kept down by (1) trying only versions that no constraint can tell apart from a
        smaller one (`classes`), and (2) merging partial sets that the rest of the search cannot
        tell apart (`future_key`), keeping the canonically smaller one."""
        did = e.did
        remaining = self.slots - self.used()
        if remaining <= 0 and (e.pk[0] == "plain" or not self.group_pk.get(e.pk)):
            return None, 2
        plan = self.assign.get(did) or {}
        base = self.base_of(did)
        pruned = False
        memo = {}
        nodes = 0
        level = {}                 # future key -> (state, assign, broken requirement)
        valid = []
        for vk, text in self.classes(e.pk, e.closers):
            state = ((e.pk, vk, text),)
            cost = self.cost_of([(pk, v) for pk, v, _ in state])
            if cost > remaining:
                pruned = True
                continue
            assign = dict(plan)
            assign[e.pk] = vk
            brk = broken_in(self.st, base, assign)
            if brk is None:
                valid.append(state)
            elif not stuck(self.st, base, assign):
                level[None, state] = (state, assign, brk, cost)
        while not valid and level:
            nxt = {}
            for state, assign, brk, cost in level.values():
                nodes += 1
                if nodes > NODE_BUDGET:
                    self.inexact = True
                    return None, 1
                for o in self.mend_options(did, base, assign, brk, memo):
                    ns = tuple(sorted(state + (o,)))
                    ncost = self.cost_of([(pk, v) for pk, v, _ in ns])
                    if ncost > remaining:
                        pruned = True
                        continue
                    nassign = dict(assign)
                    nassign[o[0]] = o[1]
                    nbrk = broken_in(self.st, base, nassign)
                    if nbrk is None:
                        valid.append(ns)
                        continue
                    if valid:
                        continue
                    if stuck(self.st, base, nassign) \
                            or not self.mend_options(did, base, nassign, nbrk, memo):
                        continue                 # nothing can mend it: no set grows from here
                    key = self.future_key(ns, nassign, ncost)
                    old = nxt.get(key)
                    if old is None or ns < old[0]:
                        nxt[key] = (ns, nassign, nbrk, ncost)
            if valid:
                return min(valid), 0
            level = nxt
        if valid:
            return min(valid), 0
        return None, 2 if pruned else 1
