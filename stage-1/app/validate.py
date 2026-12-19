"""Input validation shared by the request path and by import (spec §3, §4)."""
import re

VERSION_RE = re.compile(r"(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})")
NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,64}")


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


def parse_version(s):
    if type(s) is not str:
        raise Invalid("version must be a string")
    m = VERSION_RE.fullmatch(s)
    if not m:
        raise Invalid("not a version")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def fmt_version(t):
    return "%d.%d.%d" % t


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


def v_range(r):
    """-> (normalized dict, (introduced tuple|None, fixed tuple|None))"""
    check_fields(r, ("introduced", "fixed"))
    a = None if r["introduced"] is None else parse_version(r["introduced"])
    b = None if r["fixed"] is None else parse_version(r["fixed"])
    if a is not None and b is not None and not a < b:
        raise Invalid("introduced must be older than fixed")
    return {"introduced": r["introduced"], "fixed": r["fixed"]}, (a, b)


def v_ranges(rs):
    if type(rs) is not list or not 1 <= len(rs) <= 10:
        raise Invalid("ranges must hold 1 to 10 ranges")
    out, tup = [], []
    for r in rs:
        d, t = v_range(r)
        out.append(d)
        tup.append(t)
    return out, tup


def v_packages(ps):
    """Scan package list -> dict package -> version string (validated)."""
    if type(ps) is not list:
        raise Invalid("packages must be a list")
    out = {}
    for p in ps:
        check_fields(p, ("package", "version"))
        name = v_name(p["package"])
        parse_version(p["version"])
        if name in out:
            raise Invalid("package listed twice")
        out[name] = p["version"]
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
