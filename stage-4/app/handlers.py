"""Request handling: routing, the §4 check order, idempotency (§12), and the endpoints."""
import collections
import json
import re
import threading
from urllib.parse import parse_qsl, unquote

import state as S
from state import canon
from dashboard import HTML
from validate import (ECOSYSTEMS, ID_RE, Invalid, check_fields, eco_of, order, v_criticality,
                      v_day, v_id, v_int_range, v_name, v_packages, v_ranges, v_requires,
                      v_token, v_windows, validate_reset)

CODES = {401: "unauthenticated", 403: "forbidden", 404: "not_found", 422: "validation_failed"}


def err(status, code, message):
    return status, {"error": {"code": code, "message": message}}


def _no_dups(pairs):
    d = {}
    for k, v in pairs:
        if k in d:
            raise ValueError("duplicate key")
        d[k] = v
    return d


def _bad_const(c):
    raise ValueError(c)


def parse_json(raw):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_no_dups,
                          parse_constant=_bad_const)
    except (ValueError, UnicodeDecodeError, RecursionError):
        raise Invalid("malformed JSON body")


# route: (method, regex, name, allowed callers)
ROUTES = [
    ("POST", r"/releases", "release", {"feed"}),
    ("POST", r"/yanks", "yank", {"feed"}),
    ("POST", r"/freezes", "freeze", {"team", "ops"}),
    ("POST", r"/advisories", "advisory", {"feed"}),
    ("POST", r"/advisories/([^/]+)/exploited", "exploited", {"feed"}),
    ("POST", r"/advisories/([^/]+)/amendments", "amend", {"feed"}),
    ("POST", r"/advisories/([^/]+)/withdrawal", "withdraw", {"feed"}),
    ("POST", r"/acceptances", "accept", {"team", "ops"}),
    ("GET", r"/advisories/([^/]+)", "get_advisory", {"ops"}),
    ("POST", r"/deployments/([^/]+)/scans", "scan", {"scanner"}),
    ("POST", r"/deployments/([^/]+)/changes", "change", {"ops"}),
    ("GET", r"/deployments/([^/]+)", "get_deployment", {"team", "ops"}),
    ("GET", r"/exposures", "exposures", {"team", "ops"}),
    ("POST", r"/plans", "plans", {"ops"}),
    ("POST", r"/tokens", "tokens", {"ops"}),
    ("GET", r"/summary", "summary", {"ops"}),
]
ROUTES = [(m, re.compile(p), n, a) for m, p, n, a in ROUTES]


class Html(bytes):
    """A pre-serialized text/html body."""


PAGE = Html(HTML)


class FairLock:
    """FIFO lock: a waiter is never starved by threads that arrive later."""

    def __init__(self):
        self._mutex = threading.Lock()
        self._held = False
        self._waiters = collections.deque()

    def __enter__(self):
        with self._mutex:
            if not self._held:
                self._held = True
                return
            w = threading.Lock()
            w.acquire()
            self._waiters.append(w)
        w.acquire()          # ownership is handed over by __exit__

    def __exit__(self, *exc):
        with self._mutex:
            if self._waiters:
                self._waiters.popleft().release()
            else:
                self._held = False


class RespCache:
    """Serialized GET answers, bounded in count and bytes."""

    def __init__(self, max_items=4000, max_bytes=160 * 1024 * 1024):
        self.d, self.bytes, self.max_items, self.max_bytes = {}, 0, max_items, max_bytes

    def get(self, key):
        return self.d.get(key)

    def put(self, key, val):
        if len(self.d) >= self.max_items or self.bytes + len(val[1]) > self.max_bytes:
            self.clear()
        self.d[key] = val
        self.bytes += len(val[1])

    def clear(self):
        if self.d:
            self.d = {}
            self.bytes = 0

    def __len__(self):
        return len(self.d)


class App:
    def __init__(self, journal, st):
        self.journal = journal
        self.st = st
        self.lock = FairLock()
        # GET responses (status, serialized bytes) of the current state; cleared whenever the
        # state changes, so a hit is exactly what a fresh computation would answer.
        self.cache = RespCache()
        # Answers about days before the highest accepted one: no later request can change
        # them, so only tokens, reset and import clear them.
        self.past_cache = RespCache()

    # ---- entry point ------------------------------------------------------------------

    def handle(self, method, path, query, headers, raw):
        """-> (status, payload) where payload is a dict, bytes (pre-serialized) or None."""
        cacheable = method == "GET" and path not in ("/health", "/dashboard") \
            and not path.startswith("/_test/")
        if cacheable:
            key = (path, query, headers.get("Authorization"))
            hit = self.cache.get(key) or self.past_cache.get(key)
            if hit is not None:
                self.journal.sync()
                return hit
        with self.lock:
            try:
                status, payload = self._route(method, path, query, headers, raw)
                if cacheable and status < 500:
                    payload = json.dumps(payload, separators=(",", ":")).encode()
                    into = self.cache
                    if status == 200 and "as_of=" in query:
                        m = re.search(r"(?:^|&)as_of=([0-9]+)(?:&|$)", query)
                        if m and int(m.group(1)) < self.st.day:
                            into = self.past_cache
                    into.put(key, (status, payload))
            except Exception:  # a bug: do not leak, do not die
                import traceback
                traceback.print_exc()
                status, payload = err(500, "internal_error", "internal error")
            seq = self.journal.last()
        self.journal.wait(seq)
        return status, payload

    def _route(self, method, path, query, headers, raw):
        if path == "/health":
            if method != "GET":
                return err(404, "not_found", "no such route")
            return 200, {"status": "ok"}
        if path.startswith("/_test/"):
            return self._test(method, path, raw)
        if path == "/dashboard" and method == "GET":
            return 200, PAGE
        matched = None
        for m, rx, name, allowed in ROUTES:
            mt = rx.fullmatch(path)
            if mt:
                if m == method:
                    matched = (name, allowed, mt)
                    break
        if matched is None:
            return err(404, "not_found", "no such route")
        name, allowed, mt = matched
        st = self.st
        # 1. token
        auth = headers.get("Authorization")
        owner = None
        if auth is not None and auth.startswith("Bearer "):
            owner = st.token_owner.get(auth[7:])
        if owner is None:
            return err(401, "unauthenticated", "missing or unknown token")
        # 2. what the caller may do
        kind, team_id = owner
        if kind not in allowed:
            return err(403, "forbidden", "not allowed")
        args = [unquote(g) for g in mt.groups()]
        caller = "team:" + team_id if kind == "team" else kind
        return getattr(self, "h_" + name)(kind, team_id, path, args, query, headers, raw,
                                          caller)

    # ---- helpers ----------------------------------------------------------------------

    def _need_deployment(self, did, kind, team_id):
        dep = self.st.deployments.get(did)
        if dep is None or (kind == "team" and dep["team_id"] != team_id):
            raise _Refuse(*err(404, "not_found", "unknown deployment"))
        return dep

    def _mutation(self, caller, path, headers, raw, parse, decide, late=False):
        """Common flow for POSTs after auth and path checks.

        parse(obj) -> validated body (raises Invalid); decide(body) -> (status, resp, event).
        `late`: the request is a scan, which may be dated up to 14 days before the highest day."""
        st = self.st
        key = headers.get("Idempotency-Key")
        try:
            if key is None or not 1 <= len(key) <= 200:
                raise Invalid("Idempotency-Key must be 1 to 200 characters")
            obj = parse_json(raw)
            body = parse(obj)
        except Invalid as exc:
            return err(422, "validation_failed", str(exc))
        rec = st.idem.get((caller, key))
        if rec is not None:
            if rec["path"] != path or rec["body"] != canon(obj):
                return err(409, "idempotency_key_reuse",
                           "the key was used for a different request")
            return rec["status"], rec["resp"]
        if body["day"] < (st.scan_floor() if late else st.day):
            status, resp, event = (*err(409, "stale_time", "day is before the latest accepted day"),
                                   None)
        else:
            status, resp, event = decide(body)
        entry = {"caller": caller, "key": key, "path": path, "body": obj, "status": status,
                 "resp": resp, "event": event}
        before = st.day
        st.apply_entry(entry)
        if event is not None:
            self.cache.clear()
            # a day already past changes only by a late scan, a flag that says "since", or a
            # token that makes older cached answers unreachable
            if event["type"] in ("token", "exploited") or \
                    (event["type"] == "scan" and event["day"] < before):
                self.past_cache.clear()
        self.journal.submit(("append", entry))
        return status, resp

    # ---- endpoints --------------------------------------------------------------------

    def h_release(self, kind, team_id, path, args, query, headers, raw, caller):
        def parse(o):
            check_fields(o, ("package", "version", "day"), ("ecosystem", "requires"))
            eco = eco_of(o)
            v_name(o["package"])
            order(eco, o["version"])
            v_day(o["day"])
            if "requires" in o:
                v_requires(o["requires"], eco, o["package"])
            return o

        def decide(b):
            eco = eco_of(b)
            rel = self.st.releases.get((eco, b["package"]))
            if rel and order(eco, b["version"]) in rel["by_key"]:
                return (*err(409, "already_released", "already released"), None)
            requires, _ = v_requires(b.get("requires", []), eco, b["package"])
            ev = {"type": "release", "ecosystem": eco, "package": b["package"],
                  "version": b["version"], "day": b["day"], "requires": requires}
            return 201, {"release": {"ecosystem": eco, "package": b["package"],
                                     "version": b["version"], "day": b["day"],
                                     "requires": [{"package": r["package"],
                                                   "range": dict(r["range"])}
                                                  for r in requires]}}, ev
        return self._mutation(caller, path, headers, raw, parse, decide)

    def h_yank(self, kind, team_id, path, args, query, headers, raw, caller):
        def parse(o):
            check_fields(o, ("package", "version", "day"), ("ecosystem",))
            v_name(o["package"])
            order(eco_of(o), o["version"])
            v_day(o["day"])
            return o

        def decide(b):
            eco = eco_of(b)
            rel = self.st.releases.get((eco, b["package"]))
            r = rel["by_key"].get(order(eco, b["version"])) if rel else None
            if r is None:
                return (*err(409, "unknown_release", "that version is not released"), None)
            if r["yanked"] is not None:
                return (*err(409, "already_yanked", "that release is already yanked"), None)
            ev = {"type": "yank", "ecosystem": eco, "package": b["package"],
                  "version": r["version"], "day": b["day"]}
            return 200, {"yank": {"ecosystem": eco, "package": b["package"],
                                  "version": r["version"], "day": b["day"]}}, ev
        return self._mutation(caller, path, headers, raw, parse, decide)

    def h_freeze(self, kind, team_id, path, args, query, headers, raw, caller):
        def parse(o):
            check_fields(o, ("deployment_id", "from", "until", "day"))
            v_id(o["deployment_id"])
            day, start, until = v_day(o["day"]), v_day(o["from"]), v_day(o["until"])
            if start < day or until < start:
                raise Invalid("from must be at least day, until at least from")
            return o

        def decide(b):
            dep = self.st.deployments.get(b["deployment_id"])
            if dep is None or (kind == "team" and dep["team_id"] != team_id):
                return (*err(404, "not_found", "unknown deployment"), None)
            ev = {"type": "freeze", "deployment_id": b["deployment_id"], "from": b["from"],
                  "until": b["until"], "day": b["day"]}
            return 201, {"freeze": {"deployment_id": b["deployment_id"], "from": b["from"],
                                    "until": b["until"], "day": b["day"]}}, ev
        return self._mutation(caller, path, headers, raw, parse, decide)

    def h_advisory(self, kind, team_id, path, args, query, headers, raw, caller):
        def parse(o):
            check_fields(o, ("advisory_id", "package", "ranges", "severity", "likelihood",
                             "day"), ("ecosystem",))
            v_id(o["advisory_id"])
            v_name(o["package"])
            v_ranges(o["ranges"], eco_of(o))
            v_int_range(o["severity"], 0, 100, "severity")
            v_int_range(o["likelihood"], 0, 1000, "likelihood")
            v_day(o["day"])
            return o

        def decide(b):
            if b["advisory_id"] in self.st.advisories:
                return (*err(409, "already_exists", "advisory exists"), None)
            eco = eco_of(b)
            ranges, _ = v_ranges(b["ranges"], eco)
            ev = {"type": "advisory", "advisory_id": b["advisory_id"], "ecosystem": eco,
                  "package": b["package"], "ranges": ranges, "severity": b["severity"],
                  "likelihood": b["likelihood"], "day": b["day"]}
            resp = {"advisory": {"advisory_id": b["advisory_id"], "ecosystem": eco,
                                 "package": b["package"],
                                 "ranges": [dict(r) for r in ranges], "severity": b["severity"],
                                 "likelihood": b["likelihood"], "published_day": b["day"],
                                 "exploited_day": None, "amended_day": None,
                                 "withdrawn_day": None}}
            return 201, resp, ev
        return self._mutation(caller, path, headers, raw, parse, decide)

    def h_exploited(self, kind, team_id, path, args, query, headers, raw, caller):
        aid = args[0]
        a = self.st.advisories.get(aid)
        if a is None:
            return err(404, "not_found", "unknown advisory")

        def parse(o):
            check_fields(o, ("day",), ("since",))
            day = v_day(o["day"])
            if "since" in o:
                v_int_range(o["since"], 0, day, "since")
            return o

        def decide(b):
            if a["withdrawn"] is not None:
                return (*err(409, "withdrawn", "the advisory is withdrawn"), None)
            if a["exploited_day"] is not None:
                return (*err(409, "already_exploited", "already exploited"), None)
            since = b.get("since", b["day"])
            if since < a["published_day"]:
                return (*err(409, "before_publication",
                             "since is before the advisory was published"), None)
            ev = {"type": "exploited", "advisory_id": aid, "day": b["day"]}
            if "since" in b:
                ev["since"] = b["since"]
            resp = {"advisory": {**self.st.advisory_json(aid), "exploited_day": since}}
            return 200, resp, ev
        return self._mutation(caller, path, headers, raw, parse, decide)

    def h_amend(self, kind, team_id, path, args, query, headers, raw, caller):
        aid = args[0]
        a = self.st.advisories.get(aid)
        if a is None:
            return err(404, "not_found", "unknown advisory")

        def parse(o):
            check_fields(o, ("day",), ("ranges", "severity"))
            v_day(o["day"])
            if "ranges" not in o and "severity" not in o:
                raise Invalid("an amendment needs ranges or severity")
            if "ranges" in o:
                v_ranges(o["ranges"], a["ecosystem"])
            if "severity" in o:
                v_int_range(o["severity"], 0, 100, "severity")
            return o

        def decide(b):
            if a["withdrawn"] is not None:
                return (*err(409, "withdrawn", "the advisory is withdrawn"), None)
            ev = {"type": "amend", "advisory_id": aid, "day": b["day"]}
            resp = self.st.advisory_json(aid)
            if "ranges" in b:
                ranges, _ = v_ranges(b["ranges"], a["ecosystem"])
                ev["ranges"] = ranges
                resp["ranges"] = [dict(r) for r in ranges]
            if "severity" in b:
                ev["severity"] = b["severity"]
                resp["severity"] = b["severity"]
            resp["amended_day"] = b["day"]
            return 200, {"advisory": resp}, ev
        return self._mutation(caller, path, headers, raw, parse, decide)

    def h_withdraw(self, kind, team_id, path, args, query, headers, raw, caller):
        aid = args[0]
        a = self.st.advisories.get(aid)
        if a is None:
            return err(404, "not_found", "unknown advisory")

        def parse(o):
            check_fields(o, ("day",))
            v_day(o["day"])
            return o

        def decide(b):
            if a["withdrawn"] is not None:
                return (*err(409, "withdrawn", "the advisory is withdrawn"), None)
            ev = {"type": "withdraw", "advisory_id": aid, "day": b["day"]}
            resp = self.st.advisory_json(aid)
            resp["withdrawn_day"] = b["day"]
            return 200, {"advisory": resp}, ev
        return self._mutation(caller, path, headers, raw, parse, decide)

    def h_accept(self, kind, team_id, path, args, query, headers, raw, caller):
        def parse(o):
            check_fields(o, ("deployment_id", "advisory_id", "until", "day"))
            v_id(o["deployment_id"])
            v_id(o["advisory_id"])
            day = v_day(o["day"])
            if type(o["until"]) is not int or o["until"] < day:
                raise Invalid("until must be an integer of at least day")
            return o

        def decide(b):
            did, aid = b["deployment_id"], b["advisory_id"]
            dep = self.st.deployments.get(did)
            if dep is None or (kind == "team" and dep["team_id"] != team_id):
                return (*err(404, "not_found", "unknown deployment"), None)
            if aid not in self.st.open[did]:
                return (*err(409, "not_exposed", "the deployment is not exposed to it"), None)
            ev = {"type": "accept", "deployment_id": did, "advisory_id": aid,
                  "until": b["until"], "day": b["day"]}
            return 201, {"acceptance": {"deployment_id": did, "advisory_id": aid,
                                        "from": b["day"], "until": b["until"]}}, ev
        return self._mutation(caller, path, headers, raw, parse, decide)

    def h_get_advisory(self, kind, team_id, path, args, query, headers, raw, caller):
        if args[0] not in self.st.advisories:
            return err(404, "not_found", "unknown advisory")
        return 200, {"advisory": self.st.advisory_json(args[0])}

    def h_scan(self, kind, team_id, path, args, query, headers, raw, caller):
        did = args[0]
        if did not in self.st.deployments:
            return err(404, "not_found", "unknown deployment")

        def parse(o):
            check_fields(o, ("day", "packages"))
            v_day(o["day"])
            v_packages(o["packages"])
            return o

        def decide(b):
            new = v_packages(b["packages"])
            for (eco, name), v in new.items():
                rel = self.st.releases.get((eco, name))
                if rel is None or order(eco, v) not in rel["by_key"]:
                    return (*err(409, "unknown_release",
                                 "%s %s %s is not released" % (eco, name, v)), None)
            pkgs = [{"ecosystem": e, "package": p, "version": new[(e, p)]}
                    for e, p in sorted(new)]
            ev = {"type": "scan", "deployment_id": did, "day": b["day"], "packages": pkgs}
            dep = self.st.deployments[did]
            later = dep["last_scan_day"] is not None and dep["last_scan_day"] > b["day"]
            resp = {"deployment": {"deployment_id": did, "team_id": dep["team_id"],
                                   "criticality": dep["criticality"],
                                   "windows": list(dep["windows"]),
                                   "packages": [dict(p) for p in pkgs],
                                   "last_scan_day": b["day"]}}
            if later:        # a scan that is not the deployment's latest: the deployment as is
                resp = {"deployment": self.st.deployment_json(did)}
            return 200, resp, ev
        return self._mutation(caller, path, headers, raw, parse, decide, late=True)

    def h_change(self, kind, team_id, path, args, query, headers, raw, caller):
        did = args[0]
        if did not in self.st.deployments:
            return err(404, "not_found", "unknown deployment")

        def parse(o):
            check_fields(o, ("day",), ("criticality", "windows"))
            v_day(o["day"])
            if "criticality" not in o and "windows" not in o:
                raise Invalid("a change needs criticality or windows")
            if "criticality" in o:
                v_criticality(o["criticality"])
            if "windows" in o:
                v_windows(o["windows"])
            return o

        def decide(b):
            ev = {"type": "change", "deployment_id": did, "day": b["day"]}
            dep = self.st.deployments[did]
            now = {"deployment_id": did, "team_id": dep["team_id"],
                   "criticality": dep["criticality"], "windows": list(dep["windows"]),
                   "packages": self.st.packages_json(dep),
                   "last_scan_day": dep["last_scan_day"]}
            for f in ("criticality", "windows"):
                if f in b:
                    ev[f] = list(b[f]) if f == "windows" else b[f]
                    now[f] = ev[f] if f == "criticality" else list(ev[f])
            return 200, {"deployment": now}, ev
        return self._mutation(caller, path, headers, raw, parse, decide)

    def h_tokens(self, kind, team_id, path, args, query, headers, raw, caller):
        def parse(o):
            check_fields(o, ("token", "day"), ("team_id", "role"))
            v_token(o["token"])
            v_day(o["day"])
            if ("team_id" in o) == ("role" in o):
                raise Invalid("name exactly one of team_id and role")
            if "team_id" in o:
                v_id(o["team_id"])
            elif o["role"] not in ("feed", "scanner"):
                raise Invalid("role must be feed or scanner")
            return o

        def decide(b):
            if "team_id" in b and b["team_id"] not in self.st.teams:
                return (*err(404, "not_found", "unknown team"), None)
            if b["token"] in self.st.ever_tokens:
                return (*err(409, "token_taken", "token is taken"), None)
            ev = {"type": "token", "token": b["token"], "day": b["day"]}
            if "team_id" in b:
                ev["team_id"] = b["team_id"]
                info = {"team_id": b["team_id"], "day": b["day"]}
            else:
                ev["role"] = b["role"]
                info = {"role": b["role"], "day": b["day"]}
            return 200, {"token": info}, ev
        return self._mutation(caller, path, headers, raw, parse, decide)

    def h_plans(self, kind, team_id, path, args, query, headers, raw, caller):
        def parse(o):
            check_fields(o, ("day", "slots"))
            v_day(o["day"])
            v_int_range(o["slots"], 0, 1000, "slots")
            return o

        def decide(b):
            if b["day"] in self.st.plans:
                return (*err(409, "already_planned", "a plan exists for that day"), None)
            ups = self.st.make_plan(b["day"], b["slots"])
            ev = {"type": "plan", "day": b["day"], "slots": b["slots"], "upgrades": ups}
            resp = {"plan": {"day": b["day"], "slots": b["slots"],
                             "upgrades": [dict(u) for u in ups]}}
            return 201, resp, ev
        return self._mutation(caller, path, headers, raw, parse, decide)

    def _as_of(self, params):
        """-> (day or None) ; raises Invalid"""
        if "as_of" not in params:
            return None
        txt = params["as_of"]
        if isinstance(txt, list):
            raise Invalid("as_of is repeated")
        if not re.fullmatch(r"0|[1-9][0-9]*", txt):
            raise Invalid("as_of must be a day")
        d = int(txt)
        if d > self.st.day or d < self.st.floor:
            raise Invalid("as_of is outside the days the service can show")
        return d

    def _known(self, params, d):
        """-> (known day or None, log position it stands for); raises Invalid"""
        if "known" not in params:
            return None, S.INF
        txt = params["known"]
        if isinstance(txt, list):
            raise Invalid("known is repeated")
        if not re.fullmatch(r"0|[1-9][0-9]*", txt):
            raise Invalid("known must be a day")
        k = int(txt)
        if d is None:
            raise Invalid("known needs as_of")
        if k < d or k > self.st.day or k < self.st.imp_day:
            raise Invalid("known is outside the days the service can show")
        return k, self.st.prefix(k)

    def _params(self, query, allowed):
        """Query parameters: {name: value}; raises Invalid for unknown or repeated ones."""
        try:
            pairs = parse_qsl(query, keep_blank_values=True)
        except ValueError:
            raise Invalid("bad query")
        params = {}
        for k, v in pairs:
            if k not in allowed:
                raise Invalid("unknown or repeated parameter %s" % k)
            if k in params:
                if k not in ("as_of", "known"):
                    raise Invalid("unknown or repeated parameter %s" % k)
                params[k] = [params[k]] if not isinstance(params[k], list) else params[k]
                params[k].append(v)
                continue
            params[k] = v
        return params

    def h_get_deployment(self, kind, team_id, path, args, query, headers, raw, caller):
        try:
            self._need_deployment(args[0], kind, team_id)
        except _Refuse as r:
            return r.status, r.payload
        try:
            params = self._params(query, ("as_of",))
            d = self._as_of(params)
        except Invalid as exc:
            return err(422, "validation_failed", str(exc))
        if d is None:
            return 200, {"deployment": self.st.deployment_json(args[0])}
        if d == self.st.day:
            return 200, {"deployment": self.st.deployment_json(args[0])}
        return 200, {"deployment": self.st.deployment_json_at(args[0], d)}

    def h_summary(self, kind, team_id, path, args, query, headers, raw, caller):
        try:
            params = self._params(query, ("as_of", "known"))
            d = self._as_of(params)
            _, P = self._known(params, d)
        except Invalid as exc:
            return err(422, "validation_failed", str(exc))
        return 200, self.st.summary(d, P)

    def h_exposures(self, kind, team_id, path, args, query, headers, raw, caller):
        try:
            params = self._params(query, ("deployment_id", "limit", "after", "ecosystem",
                                          "as_of", "known"))
        except Invalid as exc:
            return err(422, "validation_failed", str(exc))
        did = params.get("deployment_id")
        if did is not None:
            try:
                self._need_deployment(did, kind, team_id)
            except _Refuse as r:
                return r.status, r.payload
        limit = 100
        if "limit" in params:
            s = params["limit"]
            if not re.fullmatch(r"[0-9]{1,6}", s) or not 1 <= int(s) <= 500:
                return err(422, "validation_failed", "limit must be 1 to 500")
            limit = int(s)
        after = None
        if "after" in params:
            parts = params["after"].split("/")
            if len(parts) != 2 or not ID_RE.fullmatch(parts[0]) or not ID_RE.fullmatch(parts[1]):
                return err(422, "validation_failed", "after must be <deployment_id>/<advisory_id>")
            after = (parts[0], parts[1])
        eco = None
        if "ecosystem" in params:
            eco = params["ecosystem"]
            if eco not in ECOSYSTEMS:
                return err(422, "validation_failed", "unknown ecosystem")
        try:
            d = self._as_of(params)
            _, P = self._known(params, d)
        except Invalid as exc:
            return err(422, "validation_failed", str(exc))
        who = team_id if kind == "team" else None
        rows, more = self.st.list_exposures(who, did, limit, after, eco, d, P)
        return 200, {"exposures": rows, "has_more": more}

    # ---- /_test -----------------------------------------------------------------------

    def _test(self, method, path, raw):
        if path == "/_test/reset" and method == "POST":
            try:
                doc = validate_reset(parse_json(raw))
            except Invalid as exc:
                return err(422, "validation_failed", str(exc))
            self.st = S.State(doc)
            self.cache.clear()
            self.past_cache.clear()
            self.journal.submit(("replace", doc, [], 0, 0))
            return 204, None
        if path == "/_test/export" and method == "GET":
            doc = self.st.export()
            doc["journal"] = list(doc["journal"])
            return 200, doc
        if path == "/_test/import" and method == "POST":
            try:
                st = S.restore(parse_json(raw))
            except Invalid as exc:
                return err(422, "validation_failed", str(exc))
            self.st = st
            self.cache.clear()
            self.past_cache.clear()
            self.journal.submit(("replace", st.reset_doc, list(st.journal), st.floor,
                                 st.imp_day))
            return 204, None
        return err(404, "not_found", "no such route")


class _Refuse(Exception):
    def __init__(self, status, payload):
        self.status, self.payload = status, payload
