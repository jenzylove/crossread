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
MERGE_AT = 8                  # states in a level from which equivalent ones are merged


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
        self.sup_memo = {}       # (did, pk, vkey) -> see supported
        self.asked_memo = {}     # (did, q) -> see asked_of
        self.usable_memo = {}    # (did, pk) -> newer versions whose requirements are all running
        self.dead_memo = set()   # (did, pk, vkey, dver): no set closes with pk at vkey
        self.dver = {}           # did -> number of times the plan changed that deployment
        self.win_memo = {}       # (did, pk) -> (lo, hi), dropped when a requirer of pk moves
        self.fit_memo = {}       # (did, pk) -> {vkey: holds}, dropped when a package it needs moves
        self.run_memo = {}       # (did, pk, vkey) -> its requirements ask only for packages running there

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
            # a closing version that asks for a package the deployment does not run can never be
            # part of a plan: leave it out
            did, pk = e.did, e.pk
            e.closers = [c for c in self.st.closers(e.aid, pk, self.running[e.i], self.closer_memo)
                         if self.runs_all(did, pk, c[0])]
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

    def window(self, did, pk):
        """(lo, hi): the range of versions of `pk` that its requirers in `did` allow."""
        got = self.win_memo.get((did, pk))
        if got is not None:
            return got
        st, rels = self.st, self.st.releases
        base = self.base_of(did)
        plan = self.assign.get(did) or {}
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
        self.win_memo[did, pk] = got = (lo, hi)
        return got

    def fits(self, did, pk, vk):
        """Do the requirements of `pk` at `vk` hold in `did` as the plan stands (nothing else moved)?"""
        memo = self.fit_memo.get((did, pk))
        if memo is None:
            memo = self.fit_memo[did, pk] = {}
        else:
            got = memo.get(vk)
            if got is not None:
                return got
        base = self.base_of(did)
        plan = self.assign.get(did) or {}
        ok = True
        for q, (a, b) in self.st.releases[pk]["by_key"][vk]["req_t"]:
            vq = plan[q] if q in plan else base.get(q)
            if vq is None or not in_range(vq, a, b):
                ok = False
                break
        memo[vk] = ok
        return ok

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
        self.dver[did] = self.dver.get(did, 0) + 1
        asg = self.assign.setdefault(did, {})
        txt = self.texts.setdefault(did, {})
        for pk, vk, text in items:
            for q in st.req_of.get(pk, ()):
                self.win_memo.pop((did, q), None)
            for p in st.req_by.get(pk, ()):
                self.fit_memo.pop((did, p), None)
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
            # requirements of other running packages on `pk` bound the versions it may move to
            lo, hi = self.window(did, pk)
            ck = e.ckeys
            i0 = bisect.bisect_left(ck, lo) if lo is not None else 0
            i1 = bisect.bisect_left(ck, hi) if hi is not None else len(ck)
            placed = False
            plain = pk[0] == "plain"
            for j in range(i0, i1):
                vk, text = closers[j]
                if used + (0 if (not plain and (pk, vk) in groups) else 1) > slots:
                    continue
                if self.fits(did, pk, vk):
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

    def future_key(self, state, new, plan, cost):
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
                if k not in new and k not in plan:
                    places.append((pk, k, bisect.bisect_right(self.pair_bounds(pk, k), vk)))
            for q, (a, b) in rels[pk]["by_key"][vk]["req_t"]:
                if q in new or q in plan:
                    continue
                lo, hi = pend.get(q, (None, None))
                if a is not None and (lo is None or a > lo):
                    lo = a
                if b is not None and (hi is None or b < hi):
                    hi = b
                pend[q] = (lo, hi)
        places.sort()
        return (cost, tuple(pk for pk, _, _ in state), tuple(places), tuple(sorted(pend.items())))

    def asked_of(self, did, q):
        """[(k, lo, hi)]: the packages `did` runs, at the version it runs, whose requirements
        put a range on `q`."""
        got = self.asked_memo.get((did, q))
        if got is None:
            base, rels, got = self.base_of(did), self.st.releases, []
            for k in self.st.req_by.get(q, ()):
                vk = base.get(k)
                if vk is not None:
                    rec = rels[k]["by_key"].get(vk)
                    r = rec["req_map"].get(q) if rec is not None else None
                    if r is not None:
                        got.append((k, r[0], r[1]))
            self.asked_memo[did, q] = got
        return got

    def runs_all(self, did, pk, vk):
        """Do the requirements of `pk` at `vk` ask only for packages that `did` runs?"""
        ok = self.run_memo.get((did, pk, vk))
        if ok is None:
            base = self.base_of(did)
            ok = self.run_memo[did, pk, vk] = all(
                q in base for q, _ in self.st.releases[pk]["by_key"][vk]["req_t"])
        return ok

    def supported(self, did, q, w):
        """Can `q` at `w` possibly be part of a valid set in `did`?  Looks only at the
        requirements of `q` at `w` and, recursively, of the versions that could meet them
        (cycles are assumed fine, and the plan's own upgrades are ignored), so a False is
        certain and a True only means that no quick argument rules it out."""
        key = (did, q, w)
        got = self.sup_memo.get(key)
        if got is not None:
            return got
        self.sup_memo[key] = True
        base = self.base_of(did)
        ok = True
        for r, (a, b) in self.st.releases[q]["by_key"][w]["req_t"]:
            vr = base.get(r)
            if vr is None:
                ok = False
                break
            if (a is None or vr >= a) and (b is None or vr < b):
                continue
            for u, _ in self.newer_usable(did, r):
                if (a is None or u >= a) and (b is None or u < b) and self.supported(did, r, u):
                    break
            else:
                ok = False
                break
        self.sup_memo[key] = ok
        return ok

    def newer_usable(self, did, pk):
        """`newer`, without the versions that ask for a package `did` does not run."""
        got = self.usable_memo.get((did, pk))
        if got is None:
            got = self.usable_memo[did, pk] = [(vk, t) for vk, t in self.newer(did, pk)
                                               if self.runs_all(did, pk, vk)]
        return got

    def mend_options(self, did, base, new, plan, brk, memo):
        """Ways to mend the broken requirement `brk` = (k, q, a, b): move q into the range, or
        move k itself.  Only versions no constraint distinguishes from a smaller one are tried."""
        k, q, a, b = brk
        opts = []
        if q in base and q not in new and q not in plan:
            # q must also satisfy every other requirement that moved packages put on it
            rels = self.st.releases
            for k2, vk2 in new.items():
                r = rels[k2]["by_key"][vk2]["req_map"].get(q)
                if r is not None:
                    if r[0] is not None and (a is None or r[0] > a):
                        a = r[0]
                    if r[1] is not None and (b is None or r[1] < b):
                        b = r[1]
            for k2, vk2 in plan.items():
                r = rels[k2]["by_key"][vk2]["req_map"].get(q)
                if r is not None:
                    if r[0] is not None and (a is None or r[0] > a):
                        a = r[0]
                    if r[1] is not None and (b is None or r[1] < b):
                        b = r[1]
            mk = (0, q, a, b)
            got = memo.get(mk)
            if got is None:
                fit = [(vk, text) for vk, text in self.newer_usable(did, q)
                       if in_range(vk, a, b) and self.supported(did, q, vk)]
                got = memo[mk] = self.classes(q, fit)
            for vk, text in got:
                opts.append((q, vk, text))
        if k in base and k not in new and k not in plan:
            mk = (1, k)
            got = memo.get(mk)
            if got is None:
                got = memo[mk] = self.classes(
                    k, [c for c in self.newer_usable(did, k) if self.supported(did, k, c[0])])
            for vk, text in got:
                opts.append((k, vk, text))
        return opts

    def check(self, did, base, plan, new):
        """Rule 3 for a partial set `new` on top of the plan's own upgrades of the deployment
        (`plan`, which already holds): -> (first broken requirement or None, hopeless).  A broken
        requirement is hopeless when both packages have moved already (or the one it needs is
        not running), so that nothing added later can mend it."""
        rels, req_by = self.st.releases, self.st.req_by
        brk = None
        hopeless = False
        for k, vk in new.items():
            for q, (a, b) in rels[k]["by_key"][vk]["req_t"]:
                if q in new:
                    vq = new[q]
                elif q in plan:
                    vq = plan[q]
                else:
                    vq = base.get(q)
                    if vq is None:
                        return (k, q, a, b), True
                    if (a is None or vq >= a) and (b is None or vq < b):
                        continue
                    if brk is None:
                        brk = (k, q, a, b)
                    continue
                if not ((a is None or vq >= a) and (b is None or vq < b)):
                    return (k, q, a, b), True
        for q, vq in new.items():
            for k, a, b in self.asked_of(did, q):
                if k in new or k in plan:
                    continue
                if brk is None and not ((a is None or vq >= a) and (b is None or vq < b)):
                    brk = (k, q, a, b)
            for k, vk in plan.items():
                if k in new:
                    continue
                r = rels[k]["by_key"][vk]["req_map"].get(q)
                if r is not None and not in_range(vq, r[0], r[1]):
                    return (k, q, r[0], r[1]), True
        return brk, hopeless

    def find_set(self, e):
        """Smallest set of upgrades of e's deployment that includes e's package at one of its
        closing versions, keeps rule 3 and the slot limit; ties: smallest in canonical order.
        -> (set or None, kind of failure)

        Breadth first by set size.  A set that breaks a requirement is extended by every way of
        mending the first broken one, so every smallest valid set is reached.  The number of
        states is kept down by (1) trying only versions that no constraint can tell apart from a
        smaller one (`classes`), and (2) merging partial sets that the rest of the search cannot
        tell apart (`future_key`), keeping the canonically smaller one.  A search that ends with
        nothing found and without ever having been cut short by the slot limit shows that none of
        its closing versions can be used while the deployment's plan stays as it is; that is
        remembered, because other exposures of the package and later passes ask the same."""
        did = e.did
        remaining = self.slots - self.used()
        if remaining <= 0 and (e.pk[0] == "plain" or not self.group_pk.get(e.pk)):
            return None, 2
        plan = self.assign.get(did) or {}
        base = self.base_of(did)
        ver = self.dver.get(did, 0)
        dead, pkey = self.dead_memo, e.pk
        # a closing version that asks for a package this deployment does not run cannot be used
        usable = []
        for vk, text in e.closers:
            if (did, pkey, vk, ver) in dead:
                continue
            if self.runs_all(did, pkey, vk) and self.supported(did, pkey, vk):
                usable.append((vk, text))
        if not usable:
            return None, 1
        pruned = False
        memo = {}
        nodes = 0
        skip = 0
        level = {}                 # future key -> (state, new, broken requirement, cost)
        valid = []
        for vk, text in self.classes(pkey, usable):
            state = ((pkey, vk, text),)
            cost = self.cost_of([(pkey, vk)])
            if cost > remaining:
                pruned = True
                continue
            new = {pkey: vk}
            brk, hopeless = self.check(did, base, plan, new)
            if brk is None:
                valid.append(state)
            elif not hopeless:
                level[None, state] = (state, new, brk, cost)
        while not valid and level:
            nxt = {}
            for state, new, brk, cost in level.values():
                nodes += 1
                if nodes > NODE_BUDGET:
                    self.inexact = True
                    return None, 1
                for o in self.mend_options(did, base, new, plan, brk, memo):
                    ns = tuple(sorted(state + (o,)))
                    ncost = self.cost_of([(pk, v) for pk, v, _ in ns])
                    if ncost > remaining:
                        pruned = True
                        continue
                    nnew = dict(new)
                    nnew[o[0]] = o[1]
                    nbrk, hopeless = self.check(did, base, plan, nnew)
                    if nbrk is None:
                        valid.append(ns)
                        continue
                    if valid or hopeless:
                        continue
                    if not self.mend_options(did, base, nnew, plan, nbrk, memo):
                        continue                 # nothing can mend it: no set grows from here
                    nxt[None, ns] = (ns, nnew, nbrk, ncost)
            if valid:
                return min(valid), 0
            if skip:
                skip -= 1
            elif len(nxt) >= MERGE_AT:               # many states: merge those that look alike
                merged = {}
                for ns, nnew, nbrk, ncost in nxt.values():
                    key = self.future_key(ns, nnew, plan, ncost)
                    old = merged.get(key)
                    if old is None or ns < old[0]:
                        merged[key] = (ns, nnew, nbrk, ncost)
                if len(merged) * 5 > len(nxt) * 4:   # hardly any merged: not worth it for a while
                    skip = 3
                nxt = merged
            level = nxt
        if valid:
            return min(valid), 0
        if not pruned:
            for vk, _ in usable:
                dead.add((did, pkey, vk, ver))
        return None, 2 if pruned else 1
