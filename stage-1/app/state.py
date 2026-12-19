"""The domain state of the Exposure service (stage 1).

The state is a deterministic function of the reset body and the ordered journal entries.
Every accepted or recorded request is one journal entry:

    {"caller", "key", "path", "body", "status", "resp", "event"}

`event` is the concrete effect of the request (or None for a recorded refusal).  The live
request path and import/replay both go through `State.apply_entry`, so a restored service
behaves as the exporting one did.  Later stages extend `EVENTS` and the export document.
"""
import bisect
import functools
import json

from validate import (Invalid, check_fields, fmt_version, parse_version, v_criticality, v_day,
                      v_id, v_int_range, v_name, v_packages, v_ranges, v_token, v_windows,
                      validate_reset)

FORMAT = "exposure-1"
BANDS = ((90, 7), (70, 30), (40, 90), (0, 180))
CALLERS = ("feed", "scanner", "ops")


def fix_days(severity):
    for floor, days in BANDS:
        if severity >= floor:
            return days
    raise AssertionError


@functools.lru_cache(maxsize=None)
def ver(text):
    return parse_version(text)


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
        self.releases = {}            # package -> {"set": set(tuples), "sorted": [tuples]}
        self.advisories = {}          # id -> dict
        self.adv_by_pkg = {}          # package -> [advisory_id] in publication order
        self.deps_by_pkg = {}         # package -> set(deployment_id)
        self.open = {}                # deployment_id -> {advisory_id: exposure}
        self.plans = {}               # day -> plan
        self.idem = {}                # (caller, key) -> {"path","body","status","resp"}
        self.journal = []
        if reset is not None:
            self._init(reset)

    def _init(self, r):
        for t in r["teams"]:
            self.teams[t["team_id"]] = {"token": t["token"]}
            self.token_owner[t["token"]] = ("team", t["team_id"])
            self.ever_tokens.add(t["token"])
        for role in ("feed", "scanner", "ops"):
            tok = r[role + "_token"]
            self.role_token[role] = tok
            self.token_owner[tok] = (role, None)
            self.ever_tokens.add(tok)
        for d in r["deployments"]:
            self.deployments[d["deployment_id"]] = {
                "deployment_id": d["deployment_id"], "team_id": d["team_id"],
                "criticality": d["criticality"], "windows": list(d["windows"]),
                "packages": {}, "last_scan_day": None}
            self.open[d["deployment_id"]] = {}
        self.dep_ids = sorted(self.deployments)

    # ---- views ------------------------------------------------------------------------

    def deployment_json(self, did):
        d = self.deployments[did]
        return {"deployment_id": d["deployment_id"], "team_id": d["team_id"],
                "criticality": d["criticality"], "windows": list(d["windows"]),
                "packages": [{"package": p, "version": d["packages"][p]}
                             for p in sorted(d["packages"])],
                "last_scan_day": d["last_scan_day"]}

    def advisory_json(self, aid):
        a = self.advisories[aid]
        return {"advisory_id": aid, "package": a["package"],
                "ranges": [dict(r) for r in a["ranges"]],
                "severity": a["severity"], "likelihood": a["likelihood"],
                "published_day": a["published_day"], "exploited_day": a["exploited_day"]}

    def exposure_json(self, did, aid, ex):
        a = self.advisories[aid]
        return {"deployment_id": did, "advisory_id": aid, "package": ex["package"],
                "version": ex["version"], "opened_day": ex["opened_day"],
                "fix_by": ex["fix_by"], "exploited": a["exploited_day"] is not None,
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

    def list_exposures(self, team_id, deployment_id, limit, after):
        """-> (rows, has_more) in (deployment_id, advisory_id) order."""
        if deployment_id is not None:
            ids = [deployment_id]
        else:
            ids = self.dep_ids
            if after is not None:
                ids = ids[bisect.bisect_left(ids, after[0]):]
        rows, more = [], False
        for did in ids:
            if team_id is not None and self.deployments[did]["team_id"] != team_id:
                continue
            for aid in sorted(self.open[did]):
                if after is not None and (did, aid) <= after:
                    continue
                if len(rows) >= limit:
                    return rows, True
                rows.append(self.exposure_json(did, aid, self.open[did][aid]))
        return rows, more

    # ---- plans ------------------------------------------------------------------------

    def closer(self, aid, package, running, memo):
        """Oldest released version newer than `running` outside every range of `aid`."""
        k = (aid, running)
        if k in memo:
            return memo[k]
        rel = self.releases.get(package)
        found = None
        if rel:
            vs = rel["sorted"]
            rt = ver(running)
            ranges = self.advisories[aid]["ranges_t"]
            for i in range(bisect.bisect_right(vs, rt), len(vs)):
                if not inside(vs[i], ranges):
                    found = vs[i]
                    break
        memo[k] = found
        return found

    def make_plan(self, day, slots):
        """Section 14 policy."""
        memo, cands = {}, []
        for did in self.dep_ids:
            dep = self.deployments[did]
            if day % 7 not in dep["windows"]:
                continue
            for aid, ex in self.open[did].items():
                target = self.closer(aid, ex["package"], ex["version"], memo)
                if target is None:
                    continue
                cands.append((-self.weight(did, aid, ex, day), did, aid, ex["package"], target))
        cands.sort()
        chosen, ups = set(), []
        for _, did, aid, package, target in cands:
            if len(ups) >= slots:
                break
            if (did, package) in chosen:
                continue
            chosen.add((did, package))
            ups.append({"deployment_id": did, "package": package,
                        "version": fmt_version(target)})
        return ups

    # ---- journal / events ---------------------------------------------------------------

    def apply_entry(self, e):
        """Apply one journal entry; raises Invalid on anything inconsistent."""
        if type(e) is not dict or set(e) != {"caller", "key", "path", "body", "status",
                                             "resp", "event"}:
            raise Invalid("bad journal entry")
        caller, key = e["caller"], e["key"]
        if caller not in CALLERS or type(key) is not str or not 1 <= len(key) <= 200:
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
        if who != caller:
            raise Invalid("event from the wrong caller")
        fn(self, ev)

    def _stale(self, day):
        v_day(day)
        if day < self.day:
            raise Invalid("stale event")

    def _release(self, ev):
        check_fields(ev, ("type", "package", "version", "day"))
        package, version = v_name(ev["package"]), ver(ev["version"])
        self._stale(ev["day"])
        rel = self.releases.setdefault(package, {"set": set(), "sorted": []})
        if version in rel["set"]:
            raise Invalid("already released")
        rel["set"].add(version)
        bisect.insort(rel["sorted"], version)
        self.day = max(self.day, ev["day"])

    def _advisory(self, ev):
        check_fields(ev, ("type", "advisory_id", "package", "ranges", "severity",
                          "likelihood", "day"))
        aid, package = v_id(ev["advisory_id"]), v_name(ev["package"])
        ranges, ranges_t = v_ranges(ev["ranges"])
        sev = v_int_range(ev["severity"], 0, 100, "severity")
        lik = v_int_range(ev["likelihood"], 0, 1000, "likelihood")
        self._stale(ev["day"])
        if aid in self.advisories:
            raise Invalid("advisory exists")
        day = ev["day"]
        self.advisories[aid] = {"package": package, "ranges": ranges, "ranges_t": ranges_t,
                                "severity": sev, "likelihood": lik, "published_day": day,
                                "exploited_day": None}
        self.adv_by_pkg.setdefault(package, []).append(aid)
        fb = day + fix_days(sev)
        for did in self.deps_by_pkg.get(package, ()):
            running = self.deployments[did]["packages"][package]
            if inside(ver(running), ranges_t):
                self.open[did][aid] = {"package": package, "version": running,
                                       "opened_day": day, "fix_by": fb}
        self.day = max(self.day, day)

    def _exploited(self, ev):
        check_fields(ev, ("type", "advisory_id", "day"))
        a = self.advisories.get(ev["advisory_id"])
        self._stale(ev["day"])
        if a is None or a["exploited_day"] is not None:
            raise Invalid("cannot flag")
        a["exploited_day"] = ev["day"]
        self.day = max(self.day, ev["day"])

    def _scan(self, ev):
        check_fields(ev, ("type", "deployment_id", "day", "packages"))
        dep = self.deployments.get(ev["deployment_id"])
        if dep is None:
            raise Invalid("unknown deployment")
        new = v_packages(ev["packages"])
        self._stale(ev["day"])
        for p, v in new.items():
            if p not in self.releases or ver(v) not in self.releases[p]["set"]:
                raise Invalid("unknown release")
        did, day = ev["deployment_id"], ev["day"]
        for p in dep["packages"]:
            if p not in new:
                self.deps_by_pkg[p].discard(did)
        for p in new:
            self.deps_by_pkg.setdefault(p, set()).add(did)
        dep["packages"] = new
        dep["last_scan_day"] = day
        holding = {}
        for p, v in new.items():
            vt = ver(v)
            for aid in self.adv_by_pkg.get(p, ()):
                if inside(vt, self.advisories[aid]["ranges_t"]):
                    holding[aid] = (p, v)
        opened = self.open[did]
        for aid in [a for a in opened if a not in holding]:
            del opened[aid]
        for aid, (p, v) in holding.items():
            ex = opened.get(aid)
            if ex is not None:
                ex["version"] = v
            else:
                opened[aid] = {"package": p, "version": v, "opened_day": day,
                               "fix_by": day + fix_days(self.advisories[aid]["severity"])}
        self.day = max(self.day, day)

    def _change(self, ev):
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
        self.day = max(self.day, ev["day"])

    def _token(self, ev):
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

    def _plan(self, ev):
        check_fields(ev, ("type", "day", "slots", "upgrades"))
        day = v_day(ev["day"])
        slots = v_int_range(ev["slots"], 0, 1000, "slots")
        self._stale(day)
        if day in self.plans:
            raise Invalid("already planned")
        ups = ev["upgrades"]
        if type(ups) is not list or len(ups) > slots:
            raise Invalid("bad upgrades")
        seen, out = set(), []
        for u in ups:
            check_fields(u, ("deployment_id", "package", "version"))
            dep = self.deployments.get(u["deployment_id"])
            if dep is None or day % 7 not in dep["windows"]:
                raise Invalid("bad upgrade")
            p = v_name(u["package"])
            run = dep["packages"].get(p)
            nv = ver(u["version"])
            rel = self.releases.get(p)
            if run is None or rel is None or nv not in rel["set"] or not nv > ver(run):
                raise Invalid("bad upgrade")
            if (u["deployment_id"], p) in seen:
                raise Invalid("duplicate upgrade")
            seen.add((u["deployment_id"], p))
            out.append({"deployment_id": u["deployment_id"], "package": p,
                        "version": u["version"]})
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
            "advisories": [self.advisory_json(a) for a in self.advisories],
            "scans": by("scan"),
            "changes": by("change"),
            "tokens": by("token"),
            "plans": [self.plans[d] for d in sorted(self.plans)],
            "exposures": [self.exposure_json(d, a, x) for d in self.dep_ids
                          for a, x in sorted(self.open[d].items())],
        }


EVENTS = {
    "release": ("feed", State._release),
    "advisory": ("feed", State._advisory),
    "exploited": ("feed", State._exploited),
    "scan": ("scanner", State._scan),
    "change": ("ops", State._change),
    "token": ("ops", State._token),
    "plan": ("ops", State._plan),
}


def restore(doc):
    """Build a State from an export document; raises Invalid for anything not produced by us."""
    try:
        if type(doc) is not dict or doc.get("format") != FORMAT:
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
        if "exposures" in doc and doc["exposures"] != st.export()["exposures"]:
            raise Invalid("exposures mismatch")
        return st
    except Invalid:
        raise
    except Exception as exc:  # anything else is a document we did not produce
        raise Invalid("bad document: %r" % (exc,))
