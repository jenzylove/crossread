"""Input validation shared by the request path and by import (stage 1 §3, §4; stage 2 versions)."""
import functools
import re

NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")
ECOSYSTEMS = ("plain", "wren", "heron", "crane")
LONGEST = 64


class Invalid(Exception):
    """A value that is not acceptable: 422 validation_failed."""


def is_int(x):
    return type(x) is int


def check_fields(obj, required, optional=()):
    if type(obj) is not dict:
        raise Invalid("expected an object")
    keys = set(obj)
    if not set(required) <= keys:
        raise Invalid("missing field: " + ", ".join(sorted(set(required) - keys)))
    extra = keys - set(required) - set(optional)
    if extra:
        raise Invalid("unknown field: " + ", ".join(sorted(map(str, extra))))


# ---- versions: one grammar and one order per ecosystem ----------------------------------

_N = r"(?:0|[1-9][0-9]{0,8})"
_PLAIN = re.compile(rf"({_N})\.({_N})\.({_N})")
_IDS = r"[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*"
_WREN = re.compile(rf"({_N})\.({_N})\.({_N})(?:-({_IDS}))?(?:\+{_IDS})?")
_HERON = re.compile(rf"(?:({_N})!)?({_N}(?:\.{_N}){{0,4}})(?:(a|b|rc)({_N})|\.(post|dev)({_N}))?")
_CRANE = re.compile(rf"(?:({_N}):)?([0-9][0-9A-Za-z.+~]*)(?:-([0-9A-Za-z.+~]+))?")
_RANK = {"dev": 0, "a": 1, "b": 2, "rc": 3, None: 4, "post": 5}
_END = ((0,), 0)                    # the end of a crane part
_RUNS = re.compile(r"([^0-9]*)([0-9]*)")


def _plain(text):
    m = _PLAIN.fullmatch(text)
    if not m:
        raise Invalid("not a plain version")
    return tuple(int(g) for g in m.groups())


def _wren(text):
    m = _WREN.fullmatch(text)
    if not m:
        raise Invalid("not a wren version")
    core = tuple(int(g) for g in m.groups()[:3])
    if m.group(4) is None:
        return core, 1, ()
    ids = []
    for ident in m.group(4).split("."):
        if ident.isdigit():
            if not re.fullmatch(_N, ident):
                raise Invalid("not a wren version")
            ids.append((1, int(ident)))
        else:
            ids.append((0, ident))
    return core, 0, tuple(ids)


def _heron(text):
    m = _HERON.fullmatch(text)
    if not m:
        raise Invalid("not a heron version")
    epoch, release, pre, pre_n, other, other_n = m.groups()
    numbers = [int(n) for n in release.split(".")]
    while numbers and numbers[-1] == 0:
        numbers.pop()
    kind, n = (pre, pre_n) if pre else (other, other_n)
    return int(epoch or 0), tuple(numbers), _RANK[kind], int(n or 0)


def _weight(ch):
    # `~` < end of a run < letters < `.` < `+`
    return {"~": -1, ".": 300, "+": 301}.get(ch, ord(ch))


def _part(text):
    runs = [((*map(_weight, letters), 0), int(digits or 0))
            for letters, digits in _RUNS.findall(text) if letters or digits]
    return (*runs, _END)


def _crane(text):
    m = _CRANE.fullmatch(text)
    if not m or re.search(r"[0-9]{10}", text):
        raise Invalid("not a crane version")
    epoch, upstream, revision = m.groups()
    return int(epoch or 0), _part(upstream), _part(revision or "0")


_ORDERS = {"plain": _plain, "wren": _wren, "heron": _heron, "crane": _crane}


@functools.lru_cache(maxsize=200000)
def _order(ecosystem, text):
    return _ORDERS[ecosystem](text)


def order(ecosystem, text):
    """The sort key of a version of `ecosystem`; equal keys are the same version."""
    if type(text) is not str or not text.isascii() or len(text) > LONGEST \
            or ecosystem not in _ORDERS:
        raise Invalid("not a %s version" % (ecosystem,))
    return _order(ecosystem, text)


def v_ecosystem(x):
    if type(x) is not str or x not in ECOSYSTEMS:
        raise Invalid("unknown ecosystem")
    return x


def eco_of(obj):
    """Validated ecosystem of a request object (default plain)."""
    return v_ecosystem(obj["ecosystem"]) if "ecosystem" in obj else "plain"


# ---- simple values -------------------------------------------------------------------------

def v_day(x):
    if not is_int(x) or x < 0:
        raise Invalid("day must be an integer 0 or more")
    return x


def v_name(x):
    if type(x) is not str or not NAME_RE.fullmatch(x):
        raise Invalid("bad package name")
    return x


def v_id(x):
    if type(x) is not str or not ID_RE.fullmatch(x):
        raise Invalid("bad id")
    return x


def v_token(x):
    if type(x) is not str or not x:
        raise Invalid("token must be a non-empty string")
    return x


def v_int_range(x, lo, hi, what):
    if not is_int(x) or x < lo or x > hi:
        raise Invalid("%s must be an integer from %d to %d" % (what, lo, hi))
    return x


def v_criticality(x):
    return v_int_range(x, 1, 5, "criticality")


def v_windows(x):
    if type(x) is not list or not x:
        raise Invalid("windows must be a non-empty list")
    for w in x:
        v_int_range(w, 0, 6, "window")
    if len(set(x)) != len(x):
        raise Invalid("windows must be distinct")
    return list(x)


def v_range(r, ecosystem):
    """-> (normalized dict, (introduced key|None, fixed key|None))"""
    check_fields(r, ("introduced", "fixed"))
    a = None if r["introduced"] is None else order(ecosystem, r["introduced"])
    b = None if r["fixed"] is None else order(ecosystem, r["fixed"])
    if a is not None and b is not None and not a < b:
        raise Invalid("introduced must be older than fixed")
    return {"introduced": r["introduced"], "fixed": r["fixed"]}, (a, b)


def v_ranges(rs, ecosystem):
    if type(rs) is not list or not 1 <= len(rs) <= 10:
        raise Invalid("ranges must hold 1 to 10 ranges")
    out, tup = [], []
    for r in rs:
        d, t = v_range(r, ecosystem)
        out.append(d)
        tup.append(t)
    return out, tup


def v_requires(rs, ecosystem, own):
    """A release's requirements -> (normalized list, [((ecosystem, package), (lo key, hi key))])."""
    if type(rs) is not list or len(rs) > 10:
        raise Invalid("requires must be a list of at most 10 requirements")
    out, tup, seen = [], [], set()
    for r in rs:
        check_fields(r, ("package", "range"))
        name = v_name(r["package"])
        if name == own or name in seen:
            raise Invalid("a requirement names another package, once")
        seen.add(name)
        rng, t = v_range(r["range"], ecosystem)
        out.append({"package": name, "range": rng})
        tup.append(((ecosystem, name), t))
    return out, tup


def v_packages(ps):
    """Scan package list -> dict (ecosystem, package) -> version text (validated)."""
    if type(ps) is not list:
        raise Invalid("packages must be a list")
    out = {}
    for p in ps:
        check_fields(p, ("package", "version"), ("ecosystem",))
        eco = eco_of(p)
        name = v_name(p["package"])
        order(eco, p["version"])
        if (eco, name) in out:
            raise Invalid("package listed twice")
        out[(eco, name)] = p["version"]
    return out


def validate_reset(doc):
    """Validate a reset body; return a normalized deep copy."""
    check_fields(doc, ("teams", "deployments", "feed_token", "scanner_token", "ops_token"))
    teams, deps = doc["teams"], doc["deployments"]
    if type(teams) is not list or type(deps) is not list:
        raise Invalid("teams and deployments must be lists")
    tokens, team_ids, out_teams = set(), set(), []
    for t in teams:
        check_fields(t, ("team_id", "token"))
        tid, tok = v_id(t["team_id"]), v_token(t["token"])
        if tid in team_ids or tok in tokens:
            raise Invalid("duplicate team id or token")
        team_ids.add(tid)
        tokens.add(tok)
        out_teams.append({"team_id": tid, "token": tok})
    roles = {}
    for name in ("feed_token", "scanner_token", "ops_token"):
        tok = v_token(doc[name])
        if tok in tokens:
            raise Invalid("tokens must be unique")
        tokens.add(tok)
        roles[name] = tok
    dep_ids, out_deps = set(), []
    for d in deps:
        check_fields(d, ("deployment_id", "team_id", "criticality", "windows"))
        did = v_id(d["deployment_id"])
        if did in dep_ids:
            raise Invalid("duplicate deployment id")
        dep_ids.add(did)
        tid = v_id(d["team_id"])
        if tid not in team_ids:
            raise Invalid("unknown team")
        out_deps.append({"deployment_id": did, "team_id": tid,
                         "criticality": v_criticality(d["criticality"]),
                         "windows": v_windows(d["windows"])})
    return {"teams": out_teams, "deployments": out_deps, **roles}
