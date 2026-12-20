import json, sys, urllib.request, uuid
from playwright.sync_api import sync_playwright
BASE = sys.argv[1].rstrip("/")
def call(m, p, tok=None, body=None):
    h = {"Authorization": "Bearer " + tok} if tok else {}
    if m == "POST": h["Idempotency-Key"] = uuid.uuid4().hex
    req = urllib.request.Request(BASE + p, data=json.dumps(body).encode() if body is not None else None, method=m, headers=h)
    r = urllib.request.urlopen(req); t = r.read(); return json.loads(t) if t else None
F, S, O = "f", "s", "o"
call("POST", "/_test/reset", body={"teams": [{"team_id": "t", "token": "tt"}], "deployments": [{"deployment_id": "d1", "team_id": "t", "criticality": 3, "windows": [0]}], "feed_token": F, "scanner_token": S, "ops_token": O})
for e in ("wren", "heron"):
    for v in ("1.0.0", "1.1.0") if e == "wren" else ("1.0", "2.0"):
        call("POST", "/releases", F, {"ecosystem": e, "package": "libz", "version": v, "day": 0})
call("POST", "/advisories", F, {"advisory_id": "A1", "ecosystem": "wren", "package": "libz", "ranges": [{"introduced": None, "fixed": "1.1.0"}], "severity": 75, "likelihood": 1, "day": 0})
call("POST", "/advisories", F, {"advisory_id": "A2", "ecosystem": "heron", "package": "libz", "ranges": [{"introduced": None, "fixed": "2.0"}], "severity": 95, "likelihood": 1, "day": 0})
call("POST", "/deployments/d1/scans", S, {"day": 0, "packages": [{"ecosystem": "wren", "package": "libz", "version": "1.0.0"}, {"ecosystem": "heron", "package": "libz", "version": "1.0"}]})
t = lambda x: '[data-testid="%s"]' % x
with sync_playwright() as p:
    b = p.chromium.launch(); pg = b.new_page(); pg.goto(BASE + "/dashboard")
    reqs = []; pg.on("request", lambda r: reqs.append(r.url))
    assert not pg.locator(t("dashboard-error")).is_visible()
    assert not pg.locator(t("summary-day")).is_visible() and not pg.locator(t("exposures")).is_visible()
    pg.fill(t("dashboard-token"), "tt"); pg.click(t("dashboard-open"))
    pg.locator(t("dashboard-error")).wait_for(); assert pg.locator(t("dashboard-error")).inner_text().strip()
    assert not pg.locator(t("summary-day")).is_visible()
    pg.fill(t("dashboard-token"), O); pg.click(t("dashboard-open")); pg.locator(t("summary-day")).wait_for()
    assert not pg.locator(t("dashboard-error")).is_visible()
    s = call("GET", "/summary", O)
    for k in ("day", "open_exposures", "overdue", "exploited_open", "risk"):
        assert pg.locator(t("summary-" + k.replace("_", "-"))).inner_text().strip() == str(s[k]), k
    assert pg.locator(t("exposures") + " > *").count() == 2
    assert pg.locator(t("exposure-d1/A2-package")).inner_text().strip() == "heron libz"
    assert pg.locator(t("exposure-d1/A2-due")).inner_text().strip() == "7"
    assert pg.locator(t("exposure-d1/A2-state")).inner_text().strip() == "open"
    assert [o.get_attribute("value") for o in pg.locator(t("exposures-ecosystem") + " option").all()] == ["", "plain", "wren", "heron", "crane"]
    pg.select_option(t("exposures-ecosystem"), "wren"); pg.wait_for_timeout(400)
    assert pg.locator(t("exposures") + " > *").count() == 1 and pg.locator(t("exposure-d1/A1-package")).inner_text().strip() == "wren libz"
    call("POST", "/advisories/A1/exploited", F, {"day": 3}); 
    pg.click(t("dashboard-refresh")); pg.wait_for_timeout(400)
    assert pg.locator(t("exposure-d1/A1-state")).inner_text().strip() == "exploited"
    assert pg.locator(t("summary-day")).inner_text().strip() == "3"
    pg.select_option(t("exposures-ecosystem"), "plain"); pg.wait_for_timeout(400)
    assert pg.locator(t("exposures") + " > *").count() == 0
    pg.fill(t("dashboard-token"), "tt"); pg.click(t("dashboard-refresh")); pg.wait_for_timeout(400)
    assert pg.locator(t("dashboard-error")).is_visible() and not pg.locator(t("summary-day")).is_visible()
    pg.fill(t("dashboard-token"), ""); pg.click(t("dashboard-open")); pg.wait_for_timeout(300)
    assert pg.locator(t("dashboard-error")).is_visible()
    assert all(u.startswith(BASE) for u in reqs), reqs
    print("dashboard ok", len(reqs), "requests, all same-origin")
    b.close()
