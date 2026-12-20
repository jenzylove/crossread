"""The operations dashboard: one self-contained page, no outside requests."""

_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Exposure dashboard</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  [hidden] { display: none !important; }
  body { font: 14px/1.4 system-ui, sans-serif; margin: 0; background: #f4f5f7; color: #1d2330; }
  header { background: #1d2330; color: #fff; padding: 12px 20px; }
  header h1 { margin: 0; font-size: 18px; }
  main { padding: 16px 20px; max-width: 1100px; }
  .bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-bottom: 12px; }
  input[type=text], input[type=password], select { padding: 6px 8px; border: 1px solid #aab; border-radius: 4px; }
  input { min-width: 280px; }
  button { padding: 6px 14px; border: 0; border-radius: 4px; background: #2457d6; color: #fff; cursor: pointer; }
  #dashboard-error { background: #fde8e8; color: #9b1c1c; border: 1px solid #f3b4b4; padding: 8px 12px; border-radius: 4px; margin-bottom: 12px; }
  .cards { display: flex; gap: 12px; flex-wrap: wrap; margin-bottom: 16px; }
  .card { background: #fff; border-radius: 6px; padding: 10px 16px; min-width: 130px; box-shadow: 0 1px 2px rgba(0,0,0,.12); }
  .card .k { font-size: 12px; color: #667; text-transform: uppercase; }
  .card .v { font-size: 22px; font-weight: 600; }
  #exposures { background: #fff; border-radius: 6px; box-shadow: 0 1px 2px rgba(0,0,0,.12); }
  .row { display: grid; grid-template-columns: 1.4fr 1.6fr 1fr 1fr 80px 90px; gap: 8px; padding: 6px 12px; border-bottom: 1px solid #eef; }
  .row .id { font-weight: 600; }
  .row .state { font-weight: 600; }
  .st-exploited { color: #b42318; } .st-overdue { color: #b54708; } .st-open { color: #067647; }
</style>
</head>
<body>
<header><h1>Exposure &mdash; operations</h1></header>
<main>
  <div class="bar">
    <label>Ops token <input type="text" id="token-field" data-testid="dashboard-token" autocomplete="off"></label>
    <button type="button" id="open-btn" data-testid="dashboard-open">Open</button>
    <button type="button" id="refresh-btn" data-testid="dashboard-refresh">Refresh</button>
    <label>Ecosystem
      <select id="eco" data-testid="exposures-ecosystem">
        <option value="">All ecosystems</option>
        <option value="plain">plain</option>
        <option value="wren">wren</option>
        <option value="heron">heron</option>
        <option value="crane">crane</option>
      </select>
    </label>
  </div>
  <div id="dashboard-error" data-testid="dashboard-error" role="alert" hidden></div>
  <section id="fleet" hidden>
    <div class="cards">
      <div class="card"><div class="k">Day</div><div class="v" id="summary-day" data-testid="summary-day"></div></div>
      <div class="card"><div class="k">Open exposures</div><div class="v" id="summary-open-exposures" data-testid="summary-open-exposures"></div></div>
      <div class="card"><div class="k">Overdue</div><div class="v" id="summary-overdue" data-testid="summary-overdue"></div></div>
      <div class="card"><div class="k">Exploited open</div><div class="v" id="summary-exploited-open" data-testid="summary-exploited-open"></div></div>
      <div class="card"><div class="k">Risk</div><div class="v" id="summary-risk" data-testid="summary-risk"></div></div>
    </div>
    <div id="exposures" data-testid="exposures"></div>
  </section>
</main>
<script>
(function () {
  "use strict";
  var $ = function (id) { return document.getElementById(id); };
  var seq = 0, attempted = false;

  function show(el, on) { if (on) { el.removeAttribute("hidden"); } else { el.setAttribute("hidden", ""); } }

  function fail(msg) {
    $("exposures").textContent = "";
    ["day", "open-exposures", "overdue", "exploited-open", "risk"].forEach(function (k) {
      $("summary-" + k).textContent = "";
    });
    show($("fleet"), false);
    $("dashboard-error").textContent = msg;
    show($("dashboard-error"), true);
  }

  function cell(cls, text, testid) {
    var d = document.createElement("div");
    d.className = cls;
    d.textContent = text;
    if (testid) { d.setAttribute("data-testid", testid); }
    return d;
  }

  function render(summary, list) {
    var map = {"day": "day", "open-exposures": "open_exposures", "overdue": "overdue",
               "exploited-open": "exploited_open", "risk": "risk"};
    Object.keys(map).forEach(function (k) { $("summary-" + k).textContent = String(summary[map[k]]); });
    var box = $("exposures");
    box.textContent = "";
    list.exposures.slice(0, 50).forEach(function (e) {
      var id = "exposure-" + e.deployment_id + "/" + e.advisory_id;
      var state = e.exploited ? "exploited" : (e.overdue ? "overdue" : "open");
      var row = document.createElement("div");
      row.className = "row";
      row.setAttribute("data-testid", id);
      row.appendChild(cell("id", e.deployment_id + " / " + e.advisory_id, null));
      row.appendChild(cell("pkg", e.ecosystem + " " + e.package, id + "-package"));
      row.appendChild(cell("ver", e.version, id + "-version"));
      row.appendChild(cell("opened", "opened " + e.opened_day, null));
      row.appendChild(cell("due", String(e.fix_by), id + "-due"));
      row.appendChild(cell("state st-" + state, state, id + "-state"));
      box.appendChild(row);
    });
    show($("dashboard-error"), false);
    $("dashboard-error").textContent = "";
    show($("fleet"), true);
  }

  function get(path, token) {
    return fetch(path, {headers: {"Authorization": "Bearer " + token}, cache: "no-store"})
      .then(function (r) { return r.json().then(function (j) { return {status: r.status, body: j}; }); });
  }

  function load() {
    attempted = true;
    var mine = ++seq;
    var token = $("token-field").value;
    var eco = $("eco").value;
    if (!token) { fail("Enter the ops token."); return; }
    var q = "/exposures?limit=50" + (eco ? "&ecosystem=" + encodeURIComponent(eco) : "");
    Promise.all([get("/summary", token), get(q, token)]).then(function (rs) {
      if (mine !== seq) { return; }
      if (rs[0].status !== 200 || rs[1].status !== 200) {
        fail("That token is not the ops token (status " + (rs[0].status !== 200 ? rs[0].status : rs[1].status) + ").");
        return;
      }
      render(rs[0].body, rs[1].body);
    }).catch(function () {
      if (mine === seq) { fail("The service could not be reached."); }
    });
  }

  $("open-btn").addEventListener("click", load);
  $("refresh-btn").addEventListener("click", load);
  $("eco").addEventListener("change", function () { if (attempted) { load(); } });
  $("token-field").addEventListener("keydown", function (ev) { if (ev.key === "Enter") { load(); } });
})();
</script>
</body>
</html>
"""

HTML = _HTML.encode()
