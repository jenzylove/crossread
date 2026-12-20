"""The domain state of the Exposure service (stage 2).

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

FORMAT = "exposure-3"
FORMATS = ("exposure-1", "exposure-2", "exposure-3")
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
        self.deps_by_pkg = {}         # (eco, package) -> set(deployment_id)
        self.open = {}                # deployment_id -> {advisory_id: exposure}
        self.plans = {}               # day -> plan
        self.idem = {}                # (caller, key) -> {"path","body","status","resp"}
        self.journal = []
        self.req_by = {}              # package -> packages some release of which requires it
        self.req_of = {}              # package -> packages some of its releases require
        self.ev_days = []             # day of every accepted state change, in order (seq = index+1)
        self.floor = 0                # as_of reads below this day are refused (imported quarters)
        self.cur = 0                  # seq of the event being applied
        self.episodes = {}            # did -> [exposure episodes, in order opened]
        self.scan_hist = {}           # did -> ([seq], [(day, packages, via)])
        self.set_hist = {}            # did -> ([seq], [(criticality, windows)])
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
            self.deployments[d["deployment_id"]] = {
                "deployment_id": d["deployment_id"], "team_id": d["team_id"],
                "criticality": d["criticality"], "windows": list(d["windows"]),
                "packages": {}, "last_scan_day": None, "freezes": [], "via": {}}
            self.open[d["deployment_id"]] = {}
            self.episodes[d["deployment_id"]] = []
            self.scan_hist[d["deployment_id"]] = ([], [])
            self.set_hist[d["deployment_id"]] = ([0], [(d["criticality"], list(d["windows"]))])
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
                "published_day": a["published_day"], "exploited_day": a["exploited_day"]}

    def exposure_json(self, did, aid, ex):
        a = self.advisories[aid]
        return {"deployment_id": did, "advisory_id": aid, "ecosystem": ex["ecosystem"],
                "package": ex["package"], "version": ex["version"],
                "via": list(self.deployments[did]["via"].get((ex["ecosystem"], ex["package"]),
                                                             ())),
                "opened_day": ex["opened_day"], "fix_by": ex["fix_by"],
                "exploited": a["exploited_day"] is not None,
                "overdue": self.day > ex["fix_by"]}

    def weight(self, did, aid, ex, d):
        a = self.advisories[aid]
        w = self.deployments[did]["criticality"] * a["severity"]
        if a["exploited_day"] is not None and a["exploited_day"] <= d:
            w *= 10
        if d > ex["fix_by"]:
            w *= 5
        return w

    def summary(self):
        n = overdue = expl = risk = 0
        d = self.day
        for did in self.dep_ids:
            for aid, ex in self.open[did].items():
                n += 1
                a = self.advisories[aid]
                if d > ex["fix_by"]:
                    overdue += 1
                if a["exploited_day"] is not None:
                    expl += 1
                risk += self.weight(did, aid, ex, d)
        return {"day": d, "open_exposures": n, "overdue": overdue,
                "exploited_open": expl, "risk": risk}

    def list_exposures(self, team_id, deployment_id, limit, after, ecosystem=None):
        """-> (rows, has_more) in (deployment_id, advisory_id) order."""
        if deployment_id is not None:
            ids = [deployment_id]
        else:
            ids = self.dep_ids
            if after is not None:
                ids = ids[bisect.bisect_left(ids, after[0]):]
        rows = []
        for did in ids:
            if team_id is not None and self.deployments[did]["team_id"] != team_id:
                continue
            for aid in sorted(self.open[did]):
                if after is not None and (did, aid) <= after:
                    continue
                ex = self.open[did][aid]
                if ecosystem is not None and ex["ecosystem"] != ecosystem:
                    continue
                if len(rows) >= limit:
                    return rows, True
                rows.append(self.exposure_json(did, aid, ex))
        return rows, False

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
        """Stage 3 starting policy (see plan.py)."""
        started = time.monotonic()
        cands = []
        for did in self.dep_ids:
            dep = self.deployments[did]
            if day % 7 not in dep["windows"] or self.frozen(dep, day):
                continue
            crit, adv = dep["criticality"], self.advisories
            for aid, ex in self.open[did].items():
                a = adv[aid]
                w = crit * a["severity"]
                if a["exploited_day"] is not None and a["exploited_day"] <= day:
                    w *= 10
                if day > ex["fix_by"]:
                    w *= 5
                cands.append((-w, did, aid, (ex["ecosystem"], ex["package"]), ex["version"]))
        cands.sort(key=lambda c: (c[0], c[1], c[2]))
        return Planner(self, day, slots, [(c[1], c[2], c[3], c[4]) for c in cands],
                       started).run()

    # ---- the past ---------------------------------------------------------------------

    def seq_at(self, d):
        """Number of accepted state changes whose day is at most `d`."""
        return bisect.bisect_right(self.ev_days, d)

    def setting_at(self, did, seq):
        seqs, vals = self.set_hist[did]
        return vals[bisect.bisect_right(seqs, seq) - 1]

    def scan_at(self, did, seq):
        seqs, vals = self.scan_hist[did]
        i = bisect.bisect_right(seqs, seq)
        return vals[i - 1] if i else None

    def deployment_json_at(self, did, d):
        dep = self.deployments[did]
        seq = self.seq_at(d)
        crit, windows = self.setting_at(did, seq)
        sc = self.scan_at(did, seq)
        packages, last = ([], None) if sc is None else (self.packages_json({"packages": sc[1]}),
                                                         sc[0])
        return {"deployment_id": did, "team_id": dep["team_id"], "criticality": crit,
                "windows": list(windows), "packages": packages, "last_scan_day": last}

    @staticmethod
    def _open_at(ex, seq):
        return ex["open_seq"] <= seq and (ex["close_seq"] is None or ex["close_seq"] > seq)

    def list_exposures_at(self, d, team_id, deployment_id, limit, after, ecosystem=None):
        seq = self.seq_at(d)
        if deployment_id is not None:
            ids = [deployment_id]
        else:
            ids = self.dep_ids
            if after is not None:
                ids = ids[bisect.bisect_left(ids, after[0]):]
        rows = []
        for did in ids:
            if team_id is not None and self.deployments[did]["team_id"] != team_id:
                continue
            eps = [x for x in self.episodes[did] if self._open_at(x, seq)]
            if not eps:
                continue
            eps.sort(key=lambda x: x["aid"])
            sc = self.scan_at(did, seq)
            via = sc[2] if sc else {}
            for ex in eps:
                aid = ex["aid"]
                if after is not None and (did, aid) <= after:
                    continue
                if ecosystem is not None and ex["ecosystem"] != ecosystem:
                    continue
                if len(rows) >= limit:
                    return rows, True
                a = self.advisories[aid]
                vers = ex["vers"]
                ver = vers[0][1]
                if len(vers) > 1:
                    for s_, t_ in vers:
                        if s_ <= seq:
                            ver = t_
                rows.append({"deployment_id": did, "advisory_id": aid,
                             "ecosystem": ex["ecosystem"], "package": ex["package"],
                             "version": ver,
                             "via": list(via.get((ex["ecosystem"], ex["package"]), ())),
                             "opened_day": ex["opened_day"], "fix_by": ex["fix_by"],
                             "exploited": a["exploited_day"] is not None and
                             a["exploited_day"] <= d,
                             "overdue": d > ex["fix_by"]})
        return rows, False

    def summary_at(self, d):
        seq = self.seq_at(d)
        n = overdue = expl = risk = 0
        for did in self.dep_ids:
            eps = [x for x in self.episodes[did] if self._open_at(x, seq)]
            if not eps:
                continue
            crit = self.setting_at(did, seq)[0]
            for ex in eps:
                n += 1
                a = self.advisories[ex["aid"]]
                w = crit * a["severity"]
                if a["exploited_day"] is not None and a["exploited_day"] <= d:
                    expl += 1
                    w *= 10
                if d > ex["fix_by"]:
                    overdue += 1
                    w *= 5
                risk += w
        return {"day": d, "open_exposures": n, "overdue": overdue,
                "exploited_open": expl, "risk": risk}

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
        self.cur = len(self.ev_days) + 1
        fn(self, caller, ev)
        self.ev_days.append(ev["day"])

    def _stale(self, day):
        v_day(day)
        if day < self.day:
            raise Invalid("stale event")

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
        self.advisories[aid] = {"ecosystem": eco, "package": name, "ranges": ranges,
                                "ranges_t": ranges_t, "severity": sev, "likelihood": lik,
                                "published_day": day, "exploited_day": None}
        self.adv_by_pkg.setdefault(pk, []).append(aid)
        fb = day + fix_days(sev)
        for did in self.deps_by_pkg.get(pk, ()):
            running = self.deployments[did]["packages"][pk]
            if inside(order(eco, running), ranges_t):
                self._open_exposure(did, aid, eco, name, running, day, fb)
        self.day = max(self.day, day)

    def _open_exposure(self, did, aid, eco, name, version, day, fix_by):
        ex = {"aid": aid, "ecosystem": eco, "package": name, "version": version,
              "opened_day": day, "fix_by": fix_by, "open_seq": self.cur, "close_seq": None,
              "vers": [(self.cur, version)]}
        self.open[did][aid] = ex
        self.episodes[did].append(ex)

    def _exploited(self, caller, ev):
        check_fields(ev, ("type", "advisory_id", "day"))
        a = self.advisories.get(ev["advisory_id"])
        self._stale(ev["day"])
        if a is None or a["exploited_day"] is not None:
            raise Invalid("cannot flag")
        a["exploited_day"] = ev["day"]
        self.day = max(self.day, ev["day"])

    def _scan(self, caller, ev):
        check_fields(ev, ("type", "deployment_id", "day", "packages"))
        dep = self.deployments.get(ev["deployment_id"])
        if dep is None:
            raise Invalid("unknown deployment")
        new = v_packages(ev["packages"])
        self._stale(ev["day"])
        for (eco, name), v in new.items():
            rel = self.releases.get((eco, name))
            if rel is None or order(eco, v) not in rel["by_key"]:
                raise Invalid("unknown release")
        did, day = ev["deployment_id"], ev["day"]
        for pk in dep["packages"]:
            if pk not in new:
                self.deps_by_pkg[pk].discard(did)
        for pk in new:
            self.deps_by_pkg.setdefault(pk, set()).add(did)
        dep["packages"] = new
        dep["last_scan_day"] = day
        holding = {}
        for (eco, name), v in new.items():
            vt = order(eco, v)
            for aid in self.adv_by_pkg.get((eco, name), ()):
                if inside(vt, self.advisories[aid]["ranges_t"]):
                    holding[aid] = (eco, name, v)
        opened = self.open[did]
        for aid in [a for a in opened if a not in holding]:
            opened[aid]["close_seq"] = self.cur
            del opened[aid]
        for aid, (eco, name, v) in holding.items():
            ex = opened.get(aid)
            if ex is not None:
                if ex["version"] != v:
                    ex["version"] = v
                    ex["vers"].append((self.cur, v))
            else:
                self._open_exposure(did, aid, eco, name, v, day,
                                    day + fix_days(self.advisories[aid]["severity"]))
        dep["via"] = self.compute_via(new)
        seqs, vals = self.scan_hist[did]
        seqs.append(self.cur)
        vals.append((day, new, dep["via"]))
        self.day = max(self.day, day)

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
        seqs, vals = self.set_hist[ev["deployment_id"]]
        seqs.append(self.cur)
        vals.append((dep["criticality"], list(dep["windows"])))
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
            "scans": by("scan"),
            "changes": by("change"),
            "freezes": by("freeze"),
            "tokens": by("token"),
            "plans": [self.plans[d] for d in sorted(self.plans)],
            "exposures": [self.exposure_json(d, a, x) for d in self.dep_ids
                          for a, x in sorted(self.open[d].items())],
        }


EVENTS = {
    "release": ("feed", State._release),
    "yank": ("feed", State._yank),
    "advisory": ("feed", State._advisory),
    "exploited": ("feed", State._exploited),
    "scan": ("scanner", State._scan),
    "change": ("ops", State._change),
    "freeze": ("team", State._freeze),
    "token": ("ops", State._token),
    "plan": ("ops", State._plan),
}


def restore(doc, floor=0):
    """Build a State from an export document (stage 1, 2 or 3); raises Invalid for anything not
    produced by this service or its predecessors.  An exposure-3 document carries its whole
    history, so it has no as_of floor; `floor` is only for the service's own restart, which
    restores the floor that an earlier stage-1/2 import set.  Stage-1 and 2 documents carry no
    history before their day: the floor is that day."""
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
        if doc["format"] == FORMAT:
            if "exposures" in doc and doc["exposures"] != st.export()["exposures"]:
                raise Invalid("exposures mismatch")
            if type(floor) is not int or not 0 <= floor <= st.day:
                raise Invalid("bad history floor")
            st.floor = floor
        else:
            st.floor = st.day        # an earlier quarter: no history before the export
        return st
    except Invalid:
        raise
    except Exception as exc:  # anything else is a document we did not produce
        raise Invalid("bad document: %r" % (exc,))
