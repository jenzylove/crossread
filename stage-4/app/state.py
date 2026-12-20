"""The domain state of the Exposure service (stage 4).

The state is a deterministic function of the reset body and the ordered journal entries.
Every accepted or recorded request is one journal entry:

    {"caller", "key", "path", "body", "status", "resp", "event"}

`event` is the concrete effect of the request (or None for a recorded refusal).  The live
request path and import/replay both go through `State.apply_entry`, so a restored service
behaves as the exporting one did.  Stage-1 exports ("exposure-1") replay through the same
code: an event without "ecosystem" is a `plain` one.
"""
import bisect
import json
import time

from plan import Planner, broken_in

from validate import (ECOSYSTEMS, Invalid, check_fields, eco_of, order, v_criticality, v_day,
                      v_id, v_int_range, v_name, v_packages, v_range, v_ranges, v_requires,
                      v_token, v_windows, validate_reset)

FORMAT = "exposure-4"
FORMATS = ("exposure-1", "exposure-2", "exposure-3", "exposure-4")
INF = 1 << 62
LATE = 14
BANDS = ((90, 7), (70, 30), (40, 90), (0, 180))
ROLES = ("feed", "scanner", "ops")


def fix_days(severity):
    for floor, days in BANDS:
        if severity >= floor:
            return days
    raise AssertionError


def inside(vt, ranges):
    for a, b in ranges:
        if (a is None or vt >= a) and (b is None or vt < b):
            return True
    return False


def canon(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"))


class Ep:
    """One exposure: a deployment exposed to an advisory from a moment to a moment.

    `s_day, s_seq` is its first moment (the day and the log position of the request that made it
    hold); `e_day, e_seq` the moment it stopped (None while it holds).  A reader at log prefix P
    and day d sees the exposure when it started at or before P and d and had not stopped by
    then; `vers` holds (day, seq, version) for each change of the running version."""
    __slots__ = ("aid", "eco", "pkg", "s_day", "s_seq", "e_day", "e_seq", "vers")

    def __init__(self, aid, eco, pkg, day, seq, version):
        self.aid, self.eco, self.pkg = aid, eco, pkg
        self.s_day, self.s_seq, self.e_day, self.e_seq = day, seq, None, None
        self.vers = [(day, seq, version)]


class Gen:
    """What a deployment's exposures and scans were, from log position `seq0` until a late scan
    rewrote them.  `eps` are in order of their first moment, `scans` in (day, seq) order."""
    __slots__ = ("seq0", "eps", "scans")

    def __init__(self, seq0, eps, scans):
        self.seq0, self.eps, self.scans = seq0, eps, scans


class State:
    def __init__(self, reset=None):
        self.reset_doc = reset
        self.day = 0
        self.teams = {}
        self.deployments = {}
        self.dep_ids = []
        self.token_owner = {}
        self.ever_tokens = set()
        self.role_token = {}
        self.releases = {}            # (eco, package) -> {"by_key": {key: rel}, "sorted": [key]}
        self.advisories = {}          # id -> dict
        self.adv_by_pkg = {}          # (eco, package) -> [advisory_id] in publication order
        self.deps_by_pkg = {}         # (eco, package) -> set(deployment_id) running it now
        self.open = {}                # deployment_id -> {advisory_id: Ep} holding now
        self.plans = {}               # day -> plan
        self.idem = {}                # (caller, key) -> {"path","body","status","resp"}
        self.journal = []
        self.req_by = {}              # package -> packages some release of which requires it
        self.req_of = {}              # package -> packages some of its releases require
        self.nev = 0                  # accepted state changes so far (log positions 1..nev)
        self.exc_days = []            # highest accepted day each time it rose ...
        self.exc_seqs = []            # ... and the log position of the request that raised it
        self.floor = 0                # as_of reads below this day are refused (imported quarters)
        self.imp_day = 0              # highest day an imported document recorded
        self.cur = 0                  # log position of the event being applied
        self.gens = {}                # did -> [Gen] (one more for every late scan)
        self.gen_seqs = {}            # did -> [seq0 of each Gen]
        self.set_hist = {}            # did -> [(day, seq, criticality, windows)]
        self.accepts = {}             # (did, aid) -> [(from, until, seq)]
        if reset is not None:
            self._init(reset)

    def _init(self, r):
        for t in r["teams"]:
            self.teams[t["team_id"]] = {"token": t["token"]}
            self.token_owner[t["token"]] = ("team", t["team_id"])
            self.ever_tokens.add(t["token"])
        for role in ROLES:
            tok = r[role + "_token"]
            self.role_token[role] = tok
            self.token_owner[tok] = (role, None)
            self.ever_tokens.add(tok)
        for d in r["deployments"]:
            did = d["deployment_id"]
            self.deployments[did] = {
                "deployment_id": did, "team_id": d["team_id"],
                "criticality": d["criticality"], "windows": list(d["windows"]),
                "packages": {}, "last_scan_day": None, "freezes": [], "via": {}}
            self.open[did] = {}
            self.gens[did] = [Gen(0, [], [])]
            self.gen_seqs[did] = [0]
            self.set_hist[did] = [(0, 0, d["criticality"], list(d["windows"]))]
        self.dep_ids = sorted(self.deployments)

    # ---- views ------------------------------------------------------------------------

    def packages_json(self, dep):
        return [{"ecosystem": e, "package": p, "version": dep["packages"][(e, p)]}
                for e, p in sorted(dep["packages"])]

    def deployment_json(self, did):
        d = self.deployments[did]
        return {"deployment_id": d["deployment_id"], "team_id": d["team_id"],
                "criticality": d["criticality"], "windows": list(d["windows"]),
                "packages": self.packages_json(d), "last_scan_day": d["last_scan_day"]}

    def advisory_json(self, aid):
        a = self.advisories[aid]
        return {"advisory_id": aid, "ecosystem": a["ecosystem"], "package": a["package"],
                "ranges": [dict(r) for r in a["ranges"]],
                "severity": a["severity"], "likelihood": a["likelihood"],
                "published_day": a["published_day"], "exploited_day": a["exploited_day"],
                "amended_day": a["amended_day"], "withdrawn_day": a["withdrawn_day"]}

    # ---- reading a moment ---------------------------------------------------------------
    # A reader looks at day `d` as known at log position `P` (INF: everything accepted so far).
    # `cur` is the reading of everything now, which the live indexes answer directly.

    def prefix(self, k):
        """Log position of the last request accepted before the highest accepted day first
        exceeded `k` (INF when it has not)."""
        if k >= self.day:
            return INF
        return self.exc_seqs[bisect.bisect_right(self.exc_days, k)] - 1

    def is_cur(self, d, P):
        return P >= INF and (d is None or d == self.day)

    def gen_at(self, did, P):
        gens = self.gens[did]
        if len(gens) == 1 or P >= INF:
            return gens[-1]
        return gens[bisect.bisect_right(self.gen_seqs[did], P) - 1]

    def eps_at(self, did, d, P):
        """-> (gen, [Ep holding at the end of day d as known at P])"""
        gen = self.gen_at(did, P)
        out = []
        for ep in gen.eps:
            if ep.s_day > d or ep.s_seq > P:
                continue
            es = ep.e_seq
            if es is not None and es <= P and ep.e_day <= d:
                continue
            out.append(ep)
        return gen, out

    @staticmethod
    def scan_at(gen, d, P):
        """The scan last in (day, seq) order among those of `day` <= d and position <= P."""
        sc = gen.scans
        i = len(sc) - 1
        while i >= 0 and (sc[i][0] > d or sc[i][1] > P):
            i -= 1
        return sc[i] if i >= 0 else None

    def setting_at(self, did, d, P):
        for ent in reversed(self.set_hist[did]):
            if ent[0] <= d and ent[1] <= P:
                return ent
        raise AssertionError

    def acc_until(self, did, aid, d, P):
        """Highest `until` among the acceptances of the exposure that cover day d."""
        best = None
        for f, u, s in self.accepts.get((did, aid), ()):
            if s <= P and f <= d <= u and (best is None or u > best):
                best = u
        return best

    def advinfo(self, aid, d, P, memo):
        """-> (severity on day d, fix days, exploited on day d) as known at P."""
        r = memo.get(aid)
        if r is None:
            a = self.advisories[aid]
            sev = a["severity"]
            if P < INF or d < self.day:
                for rv in reversed(a["revs"]):
                    if rv[0] <= d and rv[1] <= P:
                        sev = rv[2]
                        break
            x = a["exploited_day"]
            r = memo[aid] = (sev, fix_days(sev), x is not None and a["x_seq"] <= P and x <= d)
        return r

    @staticmethod
    def version_at(ep, d, P):
        vers = ep.vers
        for i in range(len(vers) - 1, 0, -1):
            v = vers[i]
            if v[0] <= d and v[1] <= P:
                return v[2]
        return vers[0][2]

    def exposure_row(self, did, ep, d, P, memo, via):
        sev, fd, xf = self.advinfo(ep.aid, d, P, memo)
        fix = ep.s_day + fd
        until = self.acc_until(did, ep.aid, d, P) if self.accepts else None
        return {"deployment_id": did, "advisory_id": ep.aid, "ecosystem": ep.eco,
                "package": ep.pkg, "version": self.version_at(ep, d, P),
                "via": list(via.get((ep.eco, ep.pkg), ())),
                "opened_day": ep.s_day, "fix_by": fix, "exploited": xf,
                "overdue": d > fix and until is None, "accepted_until": until}

    def exposure_json(self, did, aid, ep):
        return self.exposure_row(did, ep, self.day, INF, {}, self.deployments[did]["via"])

    def summary(self, d=None, P=INF):
        cur = self.is_cur(d, P)
        if cur:
            d = self.day
        n = overdue = expl = risk = 0
        memo, accepts = {}, self.accepts
        for did in self.dep_ids:
            if cur:
                eps = self.open[did].values()
                if not eps:
                    continue
                crit = self.deployments[did]["criticality"]
            else:
                eps = self.eps_at(did, d, P)[1]
                if not eps:
                    continue
                crit = self.setting_at(did, d, P)[2]
            for ep in eps:
                sev, fd, xf = self.advinfo(ep.aid, d, P, memo)
                n += 1
                if xf:
                    expl += 1
                if accepts and self.acc_until(did, ep.aid, d, P) is not None:
                    continue
                w = crit * sev
                if xf:
                    w *= 10
                if d > ep.s_day + fd:
                    overdue += 1
                    w *= 5
                risk += w
        return {"day": d, "open_exposures": n, "overdue": overdue,
                "exploited_open": expl, "risk": risk}

    def list_exposures(self, team_id, deployment_id, limit, after, ecosystem=None, d=None,
                       P=INF):
        """-> (rows, has_more) in (deployment_id, advisory_id) order."""
        cur = self.is_cur(d, P)
        if cur:
            d = self.day
        if deployment_id is not None:
            ids = [deployment_id]
        else:
            ids = self.dep_ids
            if after is not None:
                ids = ids[bisect.bisect_left(ids, after[0]):]
        rows, memo = [], {}
        for did in ids:
            dep = self.deployments[did]
            if team_id is not None and dep["team_id"] != team_id:
                continue
            if cur:
                eps = list(self.open[did].values())
                if not eps:
                    continue
                via = dep["via"]
            else:
                gen, eps = self.eps_at(did, d, P)
                if not eps:
                    continue
                sc = self.scan_at(gen, d, P)
                via = sc[3] if sc else {}
            eps.sort(key=lambda x: x.aid)
            for ep in eps:
                if after is not None and (did, ep.aid) <= after:
                    continue
                if ecosystem is not None and ep.eco != ecosystem:
                    continue
                if len(rows) >= limit:
                    return rows, True
                rows.append(self.exposure_row(did, ep, d, P, memo, via))
        return rows, False

    def deployment_json_at(self, did, d):
        dep = self.deployments[did]
        ent = self.setting_at(did, d, INF)
        sc = self.scan_at(self.gens[did][-1], d, INF)
        packages, last = ([], None) if sc is None else \
            (self.packages_json({"packages": sc[2]}), sc[0])
        return {"deployment_id": did, "team_id": dep["team_id"], "criticality": ent[2],
                "windows": list(ent[3]), "packages": packages, "last_scan_day": last}

    # ---- plans ------------------------------------------------------------------------

    def frozen(self, dep, day):
        for start, until in dep["freezes"]:
            if start <= day <= until:
                return True
        return False

    def closers(self, aid, pk, running, memo):
        """Released, non-yanked versions newer than `running` outside every range of `aid`,
        oldest first: [(sort key, text as released)]."""
        k = (aid, running)
        found = memo.get(k)
        if found is not None:
            return found
        found = []
        rel = self.releases.get(pk)
        if rel:
            vs = rel["sorted"]
            ranges = self.advisories[aid]["ranges_t"]
            for i in range(bisect.bisect_right(vs, order(pk[0], running)), len(vs)):
                r = rel["by_key"][vs[i]]
                if r["yanked"] is None and not inside(vs[i], ranges):
                    found.append((vs[i], r["version"]))
        memo[k] = found
        return found

    def make_plan(self, day, slots):
        """Stage 3 starting policy, accepted exposures left off (see plan.py)."""
        started = time.monotonic()
        cands, memo, accepts = [], {}, self.accepts
        for did in self.dep_ids:
            dep = self.deployments[did]
            if day % 7 not in dep["windows"] or self.frozen(dep, day):
                continue
            crit = dep["criticality"]
            for aid, ex in self.open[did].items():
                if accepts and self.acc_until(did, aid, day, INF) is not None:
                    continue                 # accepted on the plan's day: left off the list
                sev, fd, xf = self.advinfo(aid, day, INF, memo)
                w = crit * sev
                if xf:
                    w *= 10
                if day > ex.s_day + fd:
                    w *= 5
                cands.append((-w, did, aid, (ex.eco, ex.pkg), ex.vers[-1][2]))
        cands.sort(key=lambda c: (c[0], c[1], c[2]))
        return Planner(self, day, slots, [(c[1], c[2], c[3], c[4]) for c in cands],
                       started).run()

    # ---- requirements ------------------------------------------------------------------

    def release_rec(self, pk, text):
        rel = self.releases.get(pk)
        if rel is None:
            return None
        try:
            return rel["by_key"].get(order(pk[0], text))
        except Invalid:
            return None

    def compute_via(self, packages):
        """pk -> sorted names of the top-level packages that reach it."""
        edges, required = {}, set()
        for pk, text in packages.items():
            rec = self.release_rec(pk, text)
            outs = [q for q, _ in rec["req_t"] if q in packages] if rec else []
            edges[pk] = outs
            required.update(outs)
        via = {pk: set() for pk in packages}
        for top in packages.keys() - required:
            seen, stack = set(), [top]
            while stack:
                k = stack.pop()
                if k not in seen:
                    seen.add(k)
                    via[k].add(top[1])
                    stack.extend(edges[k])
        return {pk: sorted(names) for pk, names in via.items()}

    # ---- journal / events ---------------------------------------------------------------

    def apply_entry(self, e):
        """Apply one journal entry; raises Invalid on anything inconsistent."""
        if type(e) is not dict or set(e) != {"caller", "key", "path", "body", "status",
                                             "resp", "event"}:
            raise Invalid("bad journal entry")
        caller, key = e["caller"], e["key"]
        if type(caller) is not str or type(key) is not str or not 1 <= len(key) <= 200:
            raise Invalid("bad journal entry")
        if caller not in ROLES and not (caller.startswith("team:") and caller[5:] in self.teams):
            raise Invalid("bad journal entry")
        if type(e["path"]) is not str or type(e["body"]) is not dict or \
                type(e["status"]) is not int or type(e["resp"]) is not dict:
            raise Invalid("bad journal entry")
        if (caller, key) in self.idem:
            raise Invalid("duplicate idempotency record")
        ev, status = e["event"], e["status"]
        if ev is not None:
            if status not in (200, 201):
                raise Invalid("event without success")
            self.apply_event(caller, ev)
        elif status in (200, 201):
            raise Invalid("success without event")
        self.idem[(caller, key)] = {"path": e["path"], "body": canon(e["body"]),
                                    "status": status, "resp": e["resp"]}
        self.journal.append(e)

    def apply_event(self, caller, ev):
        if type(ev) is not dict or ev.get("type") not in EVENTS:
            raise Invalid("unknown event")
        who, fn = EVENTS[ev["type"]]
        if who == "team":
            if caller != "ops" and not caller.startswith("team:"):
                raise Invalid("event from the wrong caller")
        elif who != caller:
            raise Invalid("event from the wrong caller")
        self.cur = self.nev + 1
        high = self.day
        fn(self, caller, ev)
        self.nev += 1
        if self.day > high:
            self.exc_days.append(self.day)
            self.exc_seqs.append(self.cur)

    def _stale(self, day):
        v_day(day)
        if day < self.day:
            raise Invalid("stale event")

    def scan_floor(self):
        """The lowest `day` a scan may carry now."""
        return max(self.imp_day, self.day - LATE)

    def _release(self, caller, ev):
        check_fields(ev, ("type", "package", "version", "day"), ("ecosystem", "requires"))
        eco, name = eco_of(ev), v_name(ev["package"])
        key = order(eco, ev["version"])
        requires, req_t = v_requires(ev.get("requires", []), eco, name)
        self._stale(ev["day"])
        rel = self.releases.setdefault((eco, name), {"by_key": {}, "sorted": []})
        if key in rel["by_key"]:
            raise Invalid("already released")
        rel["by_key"][key] = {"version": ev["version"], "day": ev["day"], "yanked": None,
                              "requires": requires, "req_t": req_t,
                              "req_map": {q: rng for q, rng in req_t}}
        for q, _ in req_t:
            self.req_by.setdefault(q, set()).add((eco, name))        # who may require q
            self.req_of.setdefault((eco, name), set()).add(q)       # what it may require
        bisect.insort(rel["sorted"], key)
        self.day = max(self.day, ev["day"])

    def _yank(self, caller, ev):
        check_fields(ev, ("type", "package", "version", "day"), ("ecosystem",))
        eco, name = eco_of(ev), v_name(ev["package"])
        key = order(eco, ev["version"])
        self._stale(ev["day"])
        rel = self.releases.get((eco, name))
        r = rel["by_key"].get(key) if rel else None
        if r is None or r["yanked"] is not None:
            raise Invalid("cannot yank")
        r["yanked"] = ev["day"]
        self.day = max(self.day, ev["day"])

    def _advisory(self, caller, ev):
        check_fields(ev, ("type", "advisory_id", "package", "ranges", "severity",
                          "likelihood", "day"), ("ecosystem",))
        aid, name, eco = v_id(ev["advisory_id"]), v_name(ev["package"]), eco_of(ev)
        ranges, ranges_t = v_ranges(ev["ranges"], eco)
        sev = v_int_range(ev["severity"], 0, 100, "severity")
        lik = v_int_range(ev["likelihood"], 0, 1000, "likelihood")
        self._stale(ev["day"])
        if aid in self.advisories:
            raise Invalid("advisory exists")
        day, pk = ev["day"], (eco, name)
        self.advisories[aid] = {"ecosystem": eco, "package": name, "pk": pk, "ranges": ranges,
                                "ranges_t": ranges_t, "severity": sev, "likelihood": lik,
                                "published_day": day, "exploited_day": None, "x_seq": None,
                                "amended_day": None, "withdrawn_day": None, "withdrawn": None,
                                "revs": [(day, self.cur, sev, ranges, ranges_t)]}
        self.adv_by_pkg.setdefault(pk, []).append(aid)
        self._retell(aid, day)
        self.day = max(self.day, day)

    def _retell(self, aid, day):
        """The advisory changed at the end of the moment order: see what every deployment
        running its package is exposed to now."""
        for did in self.deps_by_pkg.get(self.advisories[aid]["pk"], ()):
            self._moment(did, self.gens[did][-1], self.open[did],
                         self.deployments[did]["packages"], (aid,), None, day, self.cur)

    def _moment(self, did, gen, openmap, running, aids, act, day, seq):
        """Decide, at the moment (day, seq), whether `did` (running `running`) is exposed to each
        of `aids`; `act` maps an advisory to the ranges it has at that moment (None: the
        advisory's own current ones)."""
        advs = self.advisories
        for aid in aids:
            a = advs[aid]
            pk = a["pk"]
            v = running.get(pk)
            hold = False
            if v is not None:
                rt = act.get(aid) if act is not None else \
                    (a["ranges_t"] if a["withdrawn"] is None else None)
                hold = rt is not None and inside(order(pk[0], v), rt)
            ep = openmap.get(aid)
            if hold:
                if ep is None:
                    ep = Ep(aid, pk[0], pk[1], day, seq, v)
                    gen.eps.append(ep)
                    openmap[aid] = ep
                elif ep.vers[-1][2] != v:
                    ep.vers.append((day, seq, v))
            elif ep is not None:
                ep.e_day, ep.e_seq = day, seq
                del openmap[aid]

    def _amend(self, caller, ev):
        check_fields(ev, ("type", "advisory_id", "day"), ("ranges", "severity"))
        a = self.advisories.get(ev["advisory_id"])
        if a is None or ("ranges" not in ev and "severity" not in ev):
            raise Invalid("bad amendment")
        ranges = ranges_t = sev = None
        if "ranges" in ev:
            ranges, ranges_t = v_ranges(ev["ranges"], a["ecosystem"])
        if "severity" in ev:
            sev = v_int_range(ev["severity"], 0, 100, "severity")
        self._stale(ev["day"])
        if a["withdrawn"] is not None:
            raise Invalid("withdrawn")
        day = ev["day"]
        if ranges is not None:
            a["ranges"], a["ranges_t"] = ranges, ranges_t
        if sev is not None:
            a["severity"] = sev
        a["amended_day"] = day
        a["revs"].append((day, self.cur, a["severity"], a["ranges"], a["ranges_t"]))
        self._retell(ev["advisory_id"], day)
        self.day = max(self.day, day)

    def _withdraw(self, caller, ev):
        check_fields(ev, ("type", "advisory_id", "day"))
        a = self.advisories.get(ev["advisory_id"])
        if a is None:
            raise Invalid("unknown advisory")
        self._stale(ev["day"])
        if a["withdrawn"] is not None:
            raise Invalid("withdrawn")
        a["withdrawn"] = (ev["day"], self.cur)
        a["withdrawn_day"] = ev["day"]
        self._retell(ev["advisory_id"], ev["day"])
        self.day = max(self.day, ev["day"])

    def _exploited(self, caller, ev):
        check_fields(ev, ("type", "advisory_id", "day"), ("since",))
        a = self.advisories.get(ev["advisory_id"])
        day = v_day(ev["day"])
        since = v_int_range(ev["since"], 0, day, "since") if "since" in ev else day
        self._stale(day)
        if a is None or a["withdrawn"] is not None or a["exploited_day"] is not None \
                or since < a["published_day"]:
            raise Invalid("cannot flag")
        a["exploited_day"] = since
        a["x_seq"] = self.cur
        self.day = max(self.day, day)

    def _accept(self, caller, ev):
        check_fields(ev, ("type", "deployment_id", "advisory_id", "until", "day"))
        day = v_day(ev["day"])
        did, aid = v_id(ev["deployment_id"]), v_id(ev["advisory_id"])
        until = ev["until"]
        if type(until) is not int or until < day:
            raise Invalid("until must be an integer of at least day")
        self._stale(day)
        dep = self.deployments.get(did)
        if dep is None or (caller.startswith("team:") and dep["team_id"] != caller[5:]):
            raise Invalid("unknown deployment")
        if aid not in self.open[did]:
            raise Invalid("not exposed")
        self.accepts.setdefault((did, aid), []).append((day, until, self.cur))
        self.day = max(self.day, day)

    def _scan(self, caller, ev):
        check_fields(ev, ("type", "deployment_id", "day", "packages"))
        dep = self.deployments.get(ev["deployment_id"])
        if dep is None:
            raise Invalid("unknown deployment")
        new = v_packages(ev["packages"])
        day = v_day(ev["day"])
        if day < self.day - LATE:
            raise Invalid("stale event")
        for (eco, name), v in new.items():
            rel = self.releases.get((eco, name))
            if rel is None or order(eco, v) not in rel["by_key"]:
                raise Invalid("unknown release")
        did = ev["deployment_id"]
        via = self.compute_via(new)
        scan = (day, self.cur, new, via)
        gen = self.gens[did][-1]
        if day >= self.day:
            old = dep["packages"]
            changed = [pk for pk in old.keys() | new.keys() if old.get(pk) != new.get(pk)]
            self._set_running(did, dep, new, via, day)
            gen.scans.append(scan)
            aids = [a for pk in changed for a in self.adv_by_pkg.get(pk, ())]
            self._moment(did, gen, self.open[did], new, aids, None, day, self.cur)
        else:
            self._rebuild(did, dep, scan)
        self.day = max(self.day, day)

    def _set_running(self, did, dep, new, via, last_day):
        old = dep["packages"]
        for pk in old:
            if pk not in new:
                self.deps_by_pkg[pk].discard(did)
        for pk in new:
            if pk not in old:
                self.deps_by_pkg.setdefault(pk, set()).add(did)
        dep["packages"] = new
        dep["via"] = via
        dep["last_scan_day"] = last_day

    def _rebuild(self, did, dep, scan):
        """A scan dated before the highest day: the deployment's moments are replayed in
        (day, seq) order into a new generation; exposures a late scan does not change are
        shared with the old one."""
        old = self.gens[did][-1]
        scans = sorted(old.scans + [scan], key=lambda s: (s[0], s[1]))
        pks = set()
        for s in scans:
            pks.update(s[2])
        moments = [(s[0], s[1], None, i) for i, s in enumerate(scans)]
        for pk in pks:
            for aid in self.adv_by_pkg.get(pk, ()):
                a = self.advisories[aid]
                for rv in a["revs"]:
                    moments.append((rv[0], rv[1], aid, rv[4]))
                if a["withdrawn"] is not None:
                    moments.append((a["withdrawn"][0], a["withdrawn"][1], aid, None))
        moments.sort(key=lambda m: (m[0], m[1]))
        gen = Gen(self.cur, [], scans)
        openmap, act, running = {}, {}, {}
        for day, seq, aid, x in moments:
            if aid is None:
                new = scans[x][2]
                aids = [a for pk in running.keys() | new.keys() if running.get(pk) != new.get(pk)
                        for a in self.adv_by_pkg.get(pk, ())]
                running = new
                self._moment(did, gen, openmap, running, aids, act, day, seq)
            else:
                act[aid] = x
                self._moment(did, gen, openmap, running, (aid,), act, day, seq)
        # share what did not change
        before = {(ep.aid, ep.s_day, ep.s_seq): ep for ep in old.eps}
        shared = []
        for ep in gen.eps:
            o = before.get((ep.aid, ep.s_day, ep.s_seq))
            if o is not None and o.e_day == ep.e_day and o.e_seq == ep.e_seq \
                    and o.vers == ep.vers:
                ep = o
            shared.append(ep)
        gen.eps = shared
        self.open[did] = {ep.aid: ep for ep in shared if ep.e_seq is None}
        self.gens[did].append(gen)
        self.gen_seqs[did].append(self.cur)
        last = scans[-1]
        self._set_running(did, dep, last[2], last[3], last[0])

    def _change(self, caller, ev):
        check_fields(ev, ("type", "deployment_id", "day"), ("criticality", "windows"))
        dep = self.deployments.get(ev["deployment_id"])
        if dep is None or ("criticality" not in ev and "windows" not in ev):
            raise Invalid("bad change")
        crit = v_criticality(ev["criticality"]) if "criticality" in ev else None
        win = v_windows(ev["windows"]) if "windows" in ev else None
        self._stale(ev["day"])
        if crit is not None:
            dep["criticality"] = crit
        if win is not None:
            dep["windows"] = win
        self.set_hist[ev["deployment_id"]].append(
            (ev["day"], self.cur, dep["criticality"], list(dep["windows"])))
        self.day = max(self.day, ev["day"])

    def _freeze(self, caller, ev):
        check_fields(ev, ("type", "deployment_id", "from", "until", "day"))
        dep = self.deployments.get(ev["deployment_id"])
        if dep is None:
            raise Invalid("unknown deployment")
        if caller.startswith("team:") and dep["team_id"] != caller[5:]:
            raise Invalid("not the team's deployment")
        day = v_day(ev["day"])
        start, until = v_day(ev["from"]), v_day(ev["until"])
        if start < day or until < start:
            raise Invalid("bad freeze")
        self._stale(day)
        dep["freezes"].append((start, until))
        self.day = max(self.day, day)

    def _token(self, caller, ev):
        check_fields(ev, ("type", "token", "day"), ("team_id", "role"))
        if ("team_id" in ev) == ("role" in ev):
            raise Invalid("exactly one selector")
        tok = v_token(ev["token"])
        self._stale(ev["day"])
        if tok in self.ever_tokens:
            raise Invalid("token taken")
        if "team_id" in ev:
            tid = ev["team_id"]
            if tid not in self.teams:
                raise Invalid("unknown team")
            old = self.teams[tid]["token"]
            self.teams[tid]["token"] = tok
            owner = ("team", tid)
        else:
            role = ev["role"]
            if role not in ("feed", "scanner"):
                raise Invalid("bad role")
            old = self.role_token[role]
            self.role_token[role] = tok
            owner = (role, None)
        del self.token_owner[old]
        self.token_owner[tok] = owner
        self.ever_tokens.add(tok)
        self.day = max(self.day, ev["day"])

    def _plan(self, caller, ev):
        check_fields(ev, ("type", "day", "slots", "upgrades"))
        day = v_day(ev["day"])
        slots = v_int_range(ev["slots"], 0, 1000, "slots")
        self._stale(day)
        if day in self.plans:
            raise Invalid("already planned")
        ups = ev["upgrades"]
        if type(ups) is not list:
            raise Invalid("bad upgrades")
        seen, out, groups, plain = set(), [], set(), 0
        for u in ups:
            check_fields(u, ("deployment_id", "package", "version"), ("ecosystem",))
            dep = self.deployments.get(u["deployment_id"])
            if dep is None or day % 7 not in dep["windows"] or self.frozen(dep, day):
                raise Invalid("bad upgrade")
            eco, p = eco_of(u), v_name(u["package"])
            run = dep["packages"].get((eco, p))
            nk = order(eco, u["version"])
            rel = self.releases.get((eco, p))
            r = rel["by_key"].get(nk) if rel else None
            if run is None or r is None or r["yanked"] is not None or not nk > order(eco, run):
                raise Invalid("bad upgrade")
            if (u["deployment_id"], eco, p) in seen:
                raise Invalid("duplicate upgrade")
            seen.add((u["deployment_id"], eco, p))
            if eco == "plain":
                plain += 1
            else:
                groups.add((eco, p, nk))
            row = {"deployment_id": u["deployment_id"], "package": p, "version": u["version"]}
            if "ecosystem" in u:
                row = {"deployment_id": u["deployment_id"], "ecosystem": eco, "package": p,
                       "version": u["version"]}
            out.append(row)
        if plain + len(groups) > slots:
            raise Invalid("too many slots")
        per = {}
        for u in ups:
            eco, p_ = eco_of(u), u["package"]
            per.setdefault(u["deployment_id"], {})[(eco, p_)] = order(eco, u["version"])
        for did, assign in per.items():
            base = {pk: order(pk[0], t) for pk, t in self.deployments[did]["packages"].items()}
            if broken_in(self, base, assign) is not None:
                raise Invalid("a requirement would not hold")
        self.plans[day] = {"day": day, "slots": slots, "upgrades": out}
        self.day = max(self.day, day)

    # ---- export -----------------------------------------------------------------------

    def export_rows(self):
        return [self.exposure_json(d, a, x) for d in self.dep_ids
                for a, x in sorted(self.open[d].items())]

    def export(self):
        ev = [e["event"] for e in self.journal if e["event"] is not None]
        by = lambda t: [x for x in ev if x["type"] == t]  # noqa: E731
        return {
            "format": FORMAT,
            "reset": self.reset_doc,
            "day": self.day,
            "journal": self.journal,
            "releases": by("release"),
            "yanks": by("yank"),
            "advisories": [self.advisory_json(a) for a in self.advisories],
            "amendments": by("amend"),
            "withdrawals": by("withdraw"),
            "scans": by("scan"),
            "changes": by("change"),
            "freezes": by("freeze"),
            "tokens": by("token"),
            "plans": [self.plans[d] for d in sorted(self.plans)],
            "acceptances": by("accept"),
            "exposures": self.export_rows(),
        }


EVENTS = {
    "release": ("feed", State._release),
    "yank": ("feed", State._yank),
    "advisory": ("feed", State._advisory),
    "amend": ("feed", State._amend),
    "withdraw": ("feed", State._withdraw),
    "exploited": ("feed", State._exploited),
    "scan": ("scanner", State._scan),
    "change": ("ops", State._change),
    "freeze": ("team", State._freeze),
    "accept": ("team", State._accept),
    "token": ("ops", State._token),
    "plan": ("ops", State._plan),
}


def restore(doc, floor=0, imp=0):
    """Build a State from an export document (stage 1 to 4); raises Invalid for anything not
    produced by this service or its predecessors.  Documents of stages 3 and 4 carry their whole
    history, so they have no as_of floor; `floor` and `imp` are for the service's own restart,
    which restores what an earlier import set.  An imported quarter's highest day is the lowest
    day a scan may carry from then on and the lowest `known` (`imp`); stage-1 and 2 documents
    carry no history before their day: that day is also the as_of floor."""
    try:
        if type(doc) is not dict or doc.get("format") not in FORMATS:
            raise Invalid("not an export")
        if type(doc.get("journal")) is not list or "reset" not in doc:
            raise Invalid("not an export")
        reset = doc["reset"]
        if reset is None:
            if doc["journal"]:
                raise Invalid("journal without reset")
            return State(None)
        st = State(validate_reset(reset))
        for e in doc["journal"]:
            st.apply_entry(e)
        if "day" in doc and doc["day"] != st.day:
            raise Invalid("day mismatch")
        fmt = doc["format"]
        if fmt in ("exposure-3", FORMAT) and "exposures" in doc:
            rows = st.export_rows()
            if fmt != FORMAT:
                for r in rows:
                    del r["accepted_until"]
            if doc["exposures"] != rows:
                raise Invalid("exposures mismatch")
        if fmt == FORMAT:
            for x in (floor, imp):
                if type(x) is not int or not 0 <= x <= st.day:
                    raise Invalid("bad history floor")
            st.floor, st.imp_day = floor, imp
        elif fmt == "exposure-3":
            st.imp_day = st.day
        else:
            st.floor = st.imp_day = st.day     # an earlier quarter: no history before the export
        return st
    except Invalid:
        raise
    except Exception as exc:  # anything else is a document we did not produce
        raise Invalid("bad document: %r" % (exc,))
