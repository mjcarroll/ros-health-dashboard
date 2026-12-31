import html
import json
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import re
import statistics
import urllib.parse

from . import ctest
from .alerts import Thresholds, evaluate
from .layout import BUILD_SERVER, CI_SERVER, DISTROS, RETIRED, TIMING_ONLY
from .store import Store

WINDOW_DAYS = 30
MATRIX_DAYS = 14
STATUS_PAGE_STALE_HOURS = 6  # the buildfarm normally regenerates these every hour or so
# A section whose jobs run on fewer than this share of recent calendar days (Lci runs every
# few days) shows only the days that had builds, instead of a mostly empty grid.
DAILY_COVERAGE = 0.7

GLYPH = {"SUCCESS": "✓", "UNSTABLE": "!", "FAILURE": "✗", "RUNNING": "●", "ABORTED": "–", "NOT_BUILT": "–",
         "INFRA": "↯"}

PAGE = """<!doctype html>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ROS 2 health</title>
<script>document.documentElement.classList.add('js')</script>
<style>
:root { color-scheme:light dark; --fg:#1a1a1a; --bg:#fff; --muted:#666; --line:#2563eb; --rule:#e5e5e5;
  --ok-bg:#dafbe1; --ok:#1a7f37; --warn-bg:#fff8c5; --warn:#9a6700; --bad-bg:#ffebe9; --bad:#cf222e;
  --off-bg:#eaeef2; --off:#57606a; --run-bg:#ddf4ff; --run:#0969da; --infra-bg:#f3e8ff; --infra:#8250df; }
@media (prefers-color-scheme: dark) {
  :root { --fg:#e8e8e8; --bg:#111; --muted:#999; --line:#60a5fa; --rule:#2a2a2a;
    --ok-bg:#12261e; --ok:#3fb950; --warn-bg:#272115; --warn:#d29922; --bad-bg:#2d1215; --bad:#f85149;
    --off-bg:#21262d; --off:#8b949e; --run-bg:#0c2d6b; --run:#58a6ff; --infra-bg:#261a3a; --infra:#a371f7; }
}
body { font:15px system-ui,sans-serif; color:var(--fg); background:var(--bg); max-width:70rem; margin:2rem auto; padding:0 1rem; }
h1 { margin-bottom:.25rem; } h2 { margin-top:1.5rem; } h3 { margin-bottom:.4rem; }
table { border-collapse:collapse; }
a { color:var(--line); }  /* browser default link colors are unreadable on the dark background */
table.repos { width:100%; font-size:.93em; }
table.repos tr:first-child td { font-size:.85em; color:var(--muted); }
table.repos td:not(:first-child) { text-align:right; white-space:nowrap; width:9.5rem; }
table.repos td svg { margin-left:.6rem; }
table.repos a { color:var(--fg); text-decoration:none; } table.repos a:hover { color:var(--line); text-decoration:underline; }
table.repos tr:not(:first-child):hover { background:var(--off-bg); }
td { padding:.4rem .5rem; border-bottom:1px solid var(--rule); }
td.v { text-align:right; font-variant-numeric:tabular-nums; }
svg { stroke:var(--line); fill:none; stroke-width:1.5; vertical-align:middle; }
.muted { color:var(--muted); font-size:.85em; }
.scroll { overflow-x:auto; }

.tabs { display:flex; flex-wrap:wrap; gap:.25rem; border-bottom:1px solid var(--rule); margin:1rem 0; }
.tabs a { padding:.5rem .8rem; text-decoration:none; color:var(--muted); border-bottom:2px solid transparent; white-space:nowrap; }
.tabs a[aria-selected=true] { color:var(--fg); border-bottom-color:var(--line); font-weight:600; }
.tabs a:hover { color:var(--fg); }
.tabs a.ext { margin-left:auto; }
.badge { background:var(--bad-bg); color:var(--bad); padding:0 .4rem; border-radius:999px; font-size:.75em; margin-left:.4rem; }
.js .panel { display:none; } .js .panel.active { display:block; }
.panel > h2:first-child { margin-top:0; }
table.release { width:100%; } table.release tr:first-child td:last-child { text-align:right; } table.release a { color:var(--fg); text-decoration:none; }
table.release a:hover { text-decoration:underline; } table.release code { font-size:.9em; }
table.release td.n { white-space:nowrap; } table.release td.n a { display:inline-block; min-width:2.5rem; text-align:right; margin-right:.5rem; }
.bar { display:inline-block; height:.6rem; border-radius:3px; background:var(--line); }
.js table.sortable tr:first-child td { cursor:pointer; user-select:none; font-weight:600; }
table.sortable td[aria-sort="ascending"]::after { content:" ▲"; }
table.sortable td[aria-sort="descending"]::after { content:" ▼"; }
.js .view { display:none; } .js .view.active { display:block; }
.subtabs { display:flex; gap:1rem; border-bottom:1px solid var(--rule); margin-top:1.5rem; }
.subtabs a { padding:.35rem 0; color:var(--muted); text-decoration:none; border-bottom:2px solid transparent; }
.subtabs a[aria-selected="true"] { color:var(--fg); border-bottom-color:var(--line); font-weight:600; }

table.ciqueue { width:100%; table-layout:fixed; min-width:42rem; }
table.ciqueue tr:first-child td { font-size:.8em; color:var(--muted); }
table.ciqueue td { padding:.45rem .5rem; }
table.ciqueue td:not(:first-child) { width:6.2rem; text-align:center; }
table.ciqueue .title { display:block; overflow:hidden; white-space:nowrap; text-overflow:ellipsis; color:var(--fg); text-decoration:none; }
table.ciqueue a.title:hover { text-decoration:underline; }
table.ciqueue .sub { display:block; font-size:.8em; color:var(--muted); margin-top:.1rem; }
table.ciqueue .sub a { color:var(--muted); }
.tag { background:var(--warn-bg); color:var(--warn); border-radius:.3rem; padding:0 .35rem; white-space:nowrap; }
.chip { display:inline-block; white-space:nowrap; border-radius:.3rem; padding:.1rem .4rem; text-decoration:none; font-weight:400; font-variant-numeric:tabular-nums; }
a.chip { display:block; font-size:.85em; }
.chip.passed { background:var(--ok-bg); color:var(--ok); } .chip.unstable { background:var(--warn-bg); color:var(--warn); }
.chip.failed { background:var(--bad-bg); color:var(--bad); }
.chip.running { background:var(--run-bg); color:var(--run); } .chip.waiting { background:var(--off-bg); color:var(--off); }
div.tile .n small { font-size:.9rem; font-weight:400; color:var(--muted); } div.tile svg { margin-top:.35rem; width:100%; height:28px; }
table.matrix { border-collapse:separate; border-spacing:2px; font-size:.85em; }
.matrix th { font-weight:500; color:var(--muted); padding:.1rem .2rem; text-align:center; white-space:nowrap; }
.matrix th.job { text-align:left; position:sticky; left:0; background:var(--bg); padding-right:.75rem; }
.matrix th.job a { color:var(--fg); text-decoration:none; }
.matrix th.job a:hover { text-decoration:underline; }
.matrix td { padding:0; border:0; }
.matrix tr.totals td { color:var(--muted); font-size:.85em; text-align:center; padding:.2rem .2rem 0; white-space:nowrap; }
.matrix tr.totals td .f { color:var(--warn); }
a.c { display:block; min-width:2rem; text-align:center; padding:.2rem 0; border-radius:4px; text-decoration:none; font-weight:600; }
a.c sup { font-weight:400; font-size:.7em; }
a.cc { min-width:3.4rem; } a.cc small { display:block; font-weight:400; }
.SUCCESS { background:var(--ok-bg); color:var(--ok); } .UNSTABLE { background:var(--warn-bg); color:var(--warn); }
.FAILURE { background:var(--bad-bg); color:var(--bad); } .RUNNING { background:var(--run-bg); color:var(--run); }
.ABORTED, .NOT_BUILT, .OTHER { background:var(--off-bg); color:var(--off); }
.INFRA { background:var(--infra-bg); color:var(--infra); }
.legend span { margin-right:1rem; }
details { margin:.5rem 0 1rem; } summary { cursor:pointer; color:var(--muted); }
table.pkgs td { padding:.15rem .5rem; font-size:.85em; }
table.pkgs a { color:inherit; }
.tag { padding:.05rem .35rem; border-radius:4px; font-size:.85em; }
header.top { display:flex; align-items:baseline; justify-content:space-between; gap:1rem; flex-wrap:wrap; }
header.top h1 { margin:0; }
#alerts-btn { font:inherit; font-size:.9em; cursor:pointer; padding:.3rem .7rem; border-radius:999px; border:1px solid var(--rule);
  background:none; color:var(--fg); }
#alerts-btn .n { font-weight:600; margin-left:.25rem; }
#alerts-btn.bad { background:var(--bad-bg); color:var(--bad); border-color:var(--bad); }
#alerts-btn.warn { background:var(--warn-bg); color:var(--warn); border-color:var(--warn); }
#alerts-btn.none { color:var(--muted); }
aside.side { position:fixed; top:0; right:0; z-index:20; width:min(26rem,100vw); height:100vh; overflow:auto;
  box-sizing:border-box; padding:1rem; background:var(--bg); border-left:1px solid var(--rule);
  box-shadow:-6px 0 18px rgba(0,0,0,.18); font-size:.9em; transform:translateX(105%); transition:transform .18s ease; }
aside.side.open { transform:none; }
html:not(.js) aside.side { position:static; transform:none; width:auto; height:auto; box-shadow:none;
  border:1px solid var(--rule); border-radius:8px; margin:1rem 0; }
html:not(.js) #alerts-btn, html:not(.js) aside.side .close { display:none; }
aside.side .close { position:absolute; top:.5rem; right:.6rem; background:none; border:0; color:var(--muted); cursor:pointer; font-size:1.4em; line-height:1; }
aside.side h2 { margin:0 0 .5rem; font-size:1em; }
aside.side .toggle { background:none; border:0; padding:0; color:var(--muted); cursor:pointer; text-decoration:underline; font:inherit; font-size:.85em; }
.alerts li { position:relative; padding-right:1.8rem !important; }
.alerts li.dismissed { display:none; }
.show-dismissed .alerts li.dismissed { display:block; opacity:.55; }
.show-dismissed .alerts li.dismissed a:first-of-type { text-decoration:line-through; }
button.dismiss { position:absolute; top:.2rem; right:.3rem; background:none; border:0; color:inherit; cursor:pointer; font-size:1.1em; line-height:1; opacity:.7; }
button.dismiss:hover { opacity:1; }
.alerts { margin:.5rem 0; padding:0; list-style:none; }
.alerts li { padding:.35rem .6rem; margin:.25rem 0; border-radius:4px; }
.alerts li.bad { background:var(--bad-bg); color:var(--bad); } .alerts li.warn { background:var(--warn-bg); color:var(--warn); }
.alerts a { color:inherit; } .alerts .muted { color:inherit; opacity:.8; }
.ok-note { background:var(--ok-bg); color:var(--ok); padding:.35rem .6rem; border-radius:4px; }
table.tests td { font-size:.85em; padding:.2rem .5rem; vertical-align:top; }
table.tests td.t { word-break:break-word; max-width:34rem; }
.new { background:var(--warn-bg); color:var(--warn); } .failing { background:var(--bad-bg); color:var(--bad); }
.flaky { background:var(--off-bg); color:var(--off); }
.tiles { display:grid; grid-template-columns:repeat(auto-fit,minmax(11rem,1fr)); gap:.75rem; margin:1rem 0; }
div.tile { display:flex; flex-direction:column; gap:.1rem; padding:.75rem .9rem; border:1px solid var(--rule); border-radius:8px; }
div.tile .n { font-size:1.9rem; font-weight:600; line-height:1.1; } div.tile .l { color:var(--muted); font-size:.85em; }
div.tile.warn { background:var(--warn-bg); border-color:var(--warn); } div.tile.warn .n { color:var(--warn); }
a.tile { display:flex; flex-direction:column; gap:.1rem; padding:.75rem .9rem; border:1px solid var(--rule); border-radius:8px;
  text-decoration:none; color:var(--fg); }
a.tile:hover { border-color:var(--line); }
a.tile .n { font-size:1.9rem; font-weight:600; font-variant-numeric:tabular-nums; line-height:1.1; }
a.tile .l { color:var(--muted); font-size:.85em; }
a.tile svg { margin-top:.35rem; width:100%; height:28px; }
a.tile.warn { background:var(--warn-bg); border-color:var(--warn); } a.tile.warn .n { color:var(--warn); }
a.tile.bad { background:var(--bad-bg); border-color:var(--bad); } a.tile.bad .n { color:var(--bad); }
table.times, table.people { width:100%; font-size:.93em; }
table.times tr:first-child td, table.people tr:first-child td { font-size:.85em; color:var(--muted); }
table.times td:not(:first-child), table.people td.v { text-align:right; white-space:nowrap; }
table.times td.slower { color:var(--warn); font-weight:600; } table.times td.faster { color:var(--ok); }
table.times a, table.people a { color:var(--fg); text-decoration:none; }
table.times a:hover, table.people a:hover { text-decoration:underline; }
table.people img { width:20px; height:20px; border-radius:50%; vertical-align:middle; margin-right:.4rem; }
table.people td.repos { color:var(--muted); font-size:.85em; }
details.person { margin:.3rem 0; } details.person summary img { width:18px; height:18px; border-radius:50%; vertical-align:middle; margin-right:.3rem; }
details.person ul { margin:.3rem 0 .6rem; } details.person li { margin:.15rem 0; }
table.facts { width:100%; max-width:34rem; } table.facts td:first-child { color:var(--muted); }
table.facts a { color:var(--fg); }
</style>
<header class="top"><h1>ROS 2 health</h1>%ALERTBTN%</header>
<p class="muted">Updated %UPDATED% UTC.%FOOTLINKS%</p>
%ALERTS%
<nav class="tabs" role="tablist">%TABS%<a class="ext" href="graph/" title="Dependency graph">Graph →</a></nav>
%PANELS%
<script>
function show() {
  var panels = [].slice.call(document.querySelectorAll('.panel'));
  var MOVED = { queue: 'ci/queue', repos: 'github/repos' };  // former tabs, now views of another
  var path = location.hash.slice(1);
  var hash = (MOVED[path] || path).split('/'), view = hash[1] || '';
  var target = panels.filter(function (p) { return p.id === hash[0]; })[0] || panels[0];
  panels.forEach(function (p) { p.classList.toggle('active', p === target); });
  [].forEach.call(document.querySelectorAll('.tabs a'), function (a) {
    a.setAttribute('aria-selected', a.getAttribute('href') === '#' + target.id);
  });
  [].forEach.call(target.querySelectorAll('.view'), function (v) {
    v.classList.toggle('active', v.dataset.view === view);
  });
  [].forEach.call(target.querySelectorAll('.subtabs a'), function (a) {
    a.setAttribute('aria-selected', a.dataset.view === view);
  });
}
addEventListener('hashchange', show);
show();
function ages(root) {
  [].forEach.call(root.querySelectorAll('time.age'), function (t) {
    var minutes = Math.max(0, Math.round((Date.now() - new Date(t.dateTime)) / 60000));
    t.title = t.textContent;
    t.textContent = minutes < 90 ? minutes + ' min ago' : Math.round(minutes / 60) + ' h ago';
  });
}
ages(document);

function sortable(table) {
  var heads = [].slice.call(table.rows[0].cells);
  heads.forEach(function (th, col) {
    th.tabIndex = 0;
    function sort() {
      var rows = [].slice.call(table.rows, 1);
      var text = function (r) { var c = r.cells[col]; return c.dataset.sort || c.textContent.trim(); };
      var numeric = rows.every(function (r) { return text(r) === '-' || !isNaN(parseFloat(text(r))); });
      // Numbers start largest first, names A to Z; a second click reverses.
      var current = th.getAttribute('aria-sort');
      var up = current ? current === 'descending' : !(numeric && col > 0);
      rows.sort(function (a, b) {
        var x = text(a), y = text(b);
        if (x === '-' || y === '-') return (x === '-') - (y === '-');
        var d = numeric ? parseFloat(x) - parseFloat(y) : x.localeCompare(y, undefined, { numeric: true });
        return up ? d : -d;
      });
      heads.forEach(function (h) { h.removeAttribute('aria-sort'); });
      th.setAttribute('aria-sort', up ? 'ascending' : 'descending');
      rows.forEach(function (r) { r.parentNode.appendChild(r); });
    }
    th.addEventListener('click', sort);
    th.addEventListener('keydown', function (e) { if (e.key === 'Enter') sort(); });
  });
}
[].forEach.call(document.querySelectorAll('table.sortable'), sortable);

// Replace the built-in snapshot with the live one; if the service is unreachable, keep what is there.
[].forEach.call(document.querySelectorAll('[data-live]'), function (box) {
  function refresh() {
    if (document.hidden) return;
    fetch(box.dataset.live).then(function (r) { return r.ok ? r.text() : Promise.reject(r.status); })
      .then(function (body) {
        var sorted = box.querySelector('td[aria-sort]'), col = sorted && sorted.cellIndex;
        var up = sorted && sorted.getAttribute('aria-sort') === 'ascending';
        box.innerHTML = body;
        ages(box);
        [].forEach.call(box.querySelectorAll('table.sortable'), function (table) {
          sortable(table);
          if (!sorted) return;
          var head = table.rows[0].cells[col];
          if (!head) return;
          head.click();
          if ((head.getAttribute('aria-sort') === 'ascending') !== up) head.click();
        });
      }).catch(function () {});
  }
  refresh();
  setInterval(refresh, 60000);
  addEventListener('visibilitychange', refresh);
});

// Alert dismissal lives in this browser only. A dismissed alert stays hidden until it gets worse
// (warn -> bad; bad -> warn stays hidden); dismissals of alerts that have resolved are forgotten, so a recurrence shows again.
(function () {
  var side = document.getElementById('alerts');
  if (!side) return;
  var RANK = { warn: 1, bad: 2 }, KEY = 'rhd.dismissed', items = [].slice.call(side.querySelectorAll('li[data-key]'));
  function load() { try { return JSON.parse(localStorage.getItem(KEY) || '{}'); } catch (e) { return {}; } }
  function save(d) { try { localStorage.setItem(KEY, JSON.stringify(d)); } catch (e) {} }
  var live = {}; items.forEach(function (li) { live[li.dataset.key] = 1; });
  var d = load(), pruned = false;
  Object.keys(d).forEach(function (k) { if (!live[k]) { delete d[k]; pruned = true; } });
  if (pruned) save(d);
  function apply() {
    var d = load(), hidden = 0, visible = 0;
    items.forEach(function (li) {
      var off = !!d[li.dataset.key] && RANK[d[li.dataset.key]] >= RANK[li.dataset.sev];
      li.classList.toggle('dismissed', off);
      li.querySelector('button.dismiss').textContent = off ? '↺' : '×';
      li.querySelector('button.dismiss').title = off ? 'Restore' : 'Dismiss until it gets worse';
      off ? hidden++ : visible++;
    });
    side.querySelector('.count').textContent = visible;
    var btn = document.getElementById('alerts-btn'), worst = 'none';
    items.forEach(function (li) {
      if (li.classList.contains('dismissed')) return;
      if (li.dataset.sev === 'bad') worst = 'bad'; else if (worst === 'none') worst = 'warn';
    });
    btn.className = worst; btn.querySelector('.n').textContent = visible;
    var t = side.querySelector('.toggle');
    t.hidden = hidden === 0;
    t.textContent = side.classList.contains('show-dismissed') ? 'hide ' + hidden + ' dismissed' : 'show ' + hidden + ' dismissed';
    side.querySelector('.none').hidden = visible !== 0;
  }
  var btn = document.getElementById('alerts-btn');
  function setOpen(open) { side.classList.toggle('open', open); btn.setAttribute('aria-expanded', open); }
  btn.addEventListener('click', function () { setOpen(!side.classList.contains('open')); });
  addEventListener('keydown', function (e) { if (e.key === 'Escape') setOpen(false); });
  side.addEventListener('click', function (e) {
    var b = e.target.closest('button');
    if (!b) return;
    if (b.classList.contains('close')) setOpen(false);
    else if (b.classList.contains('toggle')) side.classList.toggle('show-dismissed');
    else if (b.classList.contains('dismiss')) {
      var li = b.closest('li'), d = load();
      if (li.classList.contains('dismissed')) delete d[li.dataset.key]; else d[li.dataset.key] = li.dataset.sev;
      save(d);
    }
    apply();
  });
  apply();
})();
</script>
"""


def _spark(points: list[tuple[int, float]], w=140, h=28) -> str:
    if len(points) < 2:
        return ""
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    sx = (w - 2) / ((x1 - x0) or 1)
    sy = (h - 4) / ((y1 - y0) or 1)
    pts = " ".join(f"{1 + (x - x0) * sx:.1f},{h - 2 - (y - y0) * sy:.1f}" for x, y in points)
    return f'<svg width="{w}" height="{h}" role="img"><polyline points="{pts}"/></svg>'


def _fmt(v: float) -> str:
    return f"{v:.0f}" if abs(v - round(v)) < 0.05 else f"{v:.1f}"


def _job_url(build_url: str) -> str:
    return build_url.rstrip("/").rsplit("/", 1)[0] + "/"


def _duration(seconds: int) -> str:
    h, m = divmod(seconds // 60, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m"


def _cell(builds: list[dict]) -> str:
    """Latest build of the day links to Jenkins; extra same-day builds show as a count."""
    b = max(builds, key=lambda x: x["ts"])
    infra = b["result"] == "FAILURE" and b.get("kind") == "infra"
    cls = "INFRA" if infra else b["result"] if b["result"] in GLYPH else "OTHER"
    tests = ""
    if b["total"] is not None:
        tests = f" · {b['fail']} failed / {b['total']} tests"
    title = f"{'INFRA FAILURE (' + (b.get('reason') or 'infrastructure') + ')' if infra else b['result']} " \
            f"#{b['number']}{tests} · {_duration(b['duration_s'])}"
    if b.get("kind") == "code" and b.get("reason"):  # why a real failure failed, when the console said
        title += f" · {b['reason']}"
    if len(builds) > 1:
        title += f" · {len(builds)} builds that day"
    extra = f"<sup>{len(builds)}</sup>" if len(builds) > 1 else ""
    return (f'<td><a class="c {cls}" href="{html.escape(b["url"])}" '
            f'title="{html.escape(title)}">{GLYPH.get(cls, "?")}{extra}</a></td>')


def _columns(jobs: dict[str, dict], now: float) -> tuple[list, bool]:
    """-> (days newest first, collapsed). Daily sections show the last MATRIX_DAYS calendar days;
    sparse ones show their last MATRIX_DAYS days that had any build."""
    today = datetime.fromtimestamp(now, timezone.utc).date()
    calendar = [today - timedelta(days=i) for i in range(MATRIX_DAYS)]
    ran = {d for by_day in jobs.values() for d in by_day}
    if sum(d in ran for d in calendar) / MATRIX_DAYS >= DAILY_COVERAGE:
        return calendar, False
    return sorted(ran, reverse=True)[:MATRIX_DAYS], True


def _count(n: int) -> str:
    return f"{n / 1000:.0f}k" if n >= 10000 else f"{n / 1000:.1f}k" if n >= 1000 else str(n)


def _totals(jobs: dict[str, dict], days: list) -> str:
    """Footer row: tests run per day, summed over the build each cell shows."""
    cells = []
    for d in days:
        shown = [max(by_day[d], key=lambda x: x["ts"]) for by_day in jobs.values() if d in by_day]
        counted = [b for b in shown if b["total"] is not None]
        if not counted:
            cells.append("<td></td>")
            continue
        total, fail = sum(b["total"] for b in counted), sum(b["fail"] or 0 for b in counted)
        title = f"{total:,} tests in {len(counted)} build(s) · {fail:,} failed"
        if len(counted) < len(shown):
            title += f" · {len(shown) - len(counted)} build(s) without a test report"
        failed = f'<br><span class="f">{_count(fail)}✗</span>' if fail else ""
        cells.append(f'<td title="{html.escape(title)}">{_count(total)}{failed}</td>')
    if all(c == "<td></td>" for c in cells):
        return ""
    return f'<tr class="totals"><th class="job">tests</th>{"".join(cells)}</tr>'


def _matrix(jobs: dict[str, dict], now: float) -> tuple[str, int]:
    """-> (html, number of jobs whose most recent build failed)."""
    days, collapsed = _columns(jobs, now)
    head = "".join(f'<th title="{d:%Y-%m-%d}">{d:%m-%d}<br>{d:%a}</th>' for d in days)
    body, failing, infra_count = [], 0, 0
    for job, by_day in sorted(jobs.items()):
        everything = [b for day in by_day.values() for b in day]
        real = [b for b in everything if b.get("kind") != "infra"] or everything
        failing += max(real, key=lambda b: b["ts"])["result"] == "FAILURE"
        infra_count += sum(1 for b in everything if b["result"] == "FAILURE" and b.get("kind") == "infra")
        cells = "".join(_cell(by_day[d]) if d in by_day else "<td></td>" for d in days)
        body.append(
            f'<tr><th class="job"><a href="{html.escape(_job_url(everything[0]["url"]))}">'
            f"{html.escape(job)}</a></th>{cells}</tr>")
    note = ('<p class="muted">These jobs do not run daily: only days with builds are shown.</p>'
            if collapsed else "")
    if infra_count:
        note += (f'<p class="muted">{infra_count} failed build(s) in this view were infrastructure failures '
                 "(shown as ↯) and are excluded from failure streaks and the tab badge.</p>")
    table = (f'{note}<div class="scroll"><table class="matrix"><tr><th></th>{head}</tr>'
             f'{"".join(body)}{_totals(jobs, days)}</table></div>')
    return table, failing


def _ccache(store: Store, now: float) -> str:
    """Hit rate and duration of each nightly that uses ccache, one row per job and one column per day."""
    jobs: dict[str, dict] = defaultdict(lambda: defaultdict(list))
    for r in store.query(
        "SELECT s.job, s.number, s.ts, s.agent, s.hits, s.misses, s.cleanups, s.size_gb, s.limit_gb, "
        "b.duration_s, b.url FROM ccache_stats s JOIN build b USING (server, job, number) "
        "WHERE s.server = ? AND b.grp = 'nightly' AND s.ts >= ? AND s.hits + s.misses > 0",
        [CI_SERVER, int(now) - WINDOW_DAYS * 86400]):
        jobs[r["job"]][datetime.fromtimestamp(r["ts"], timezone.utc).date()].append(r)
    if not jobs:
        return ""
    days, _ = _columns(jobs, now)
    head = "".join(f'<th title="{d:%Y-%m-%d}">{d:%m-%d}<br>{d:%a}</th>' for d in days)
    body = []
    for job, by_day in sorted(jobs.items()):
        cells = []
        for d in days:
            if d not in by_day:
                cells.append("<td></td>")
                continue
            b = max(by_day[d], key=lambda x: x["ts"])
            rate = 100 * b["hits"] / (b["hits"] + b["misses"])
            title = (f"#{b['number']} · {b['hits']:,} hits, {b['misses']:,} misses · took "
                     f"{_duration(b['duration_s'])} · {b['agent'] or 'unknown agent'}")
            if b["size_gb"] is not None:
                title += f" · cache {b['size_gb']:g} of {b['limit_gb']:g} GB"
            if b["cleanups"]:
                title += f" · full: {b['cleanups']:,} cleanups"
            cls = "SUCCESS" if rate >= 80 else "UNSTABLE" if rate >= 40 else "FAILURE"
            cells.append(f'<td><a class="c cc {cls}" href="{html.escape(b["url"])}" '
                         f'title="{html.escape(title)}">{rate:.0f}%{"*" if b["cleanups"] else ""}'
                         f'<small>{_duration(b["duration_s"])}</small></a></td>')
        url = next(iter(by_day.values()))[0]["url"]
        body.append(f'<tr><th class="job"><a href="{html.escape(_job_url(url))}">{html.escape(job)}</a></th>'
                    f'{"".join(cells)}</tr>')
    note = ('<p class="muted">Share of compilations ccache answered from its cache, and how long the whole build '
            "took. Green is 80% or more, red is below 40%. * marks builds that ran with a full cache and evicted "
            "entries. Each agent has its own cache, so a job that moves to another agent can start cold.</p>")
    return f'{note}<div class="scroll"><table class="matrix"><tr><th></th>{head}</tr>{"".join(body)}</table></div>'


LEGEND = ('<p class="legend muted"><span>✓ success</span><span>! unstable (test failures)</span>'
          "<span>✗ failed</span><span>↯ infrastructure failure</span><span>● running</span><span>– aborted</span>"
          "<span>days are UTC; cells link to the build in Jenkins</span></p>")


def _load_matrix_data(store: Store, now: float) -> dict[tuple, dict]:
    since = int(now) - WINDOW_DAYS * 86400
    sections: dict[tuple, dict] = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for r in store.query(
        "SELECT b.server, b.grp, b.job, b.number, b.ts, b.result, b.duration_s, b.fail, b.total, b.url, "
        "c.kind, c.reason FROM build b LEFT JOIN build_class c USING (server, job, number) "
        "WHERE b.ts >= ? ORDER BY b.server, b.grp, b.job, b.ts", [since]):
        day = datetime.fromtimestamp(r["ts"], timezone.utc).date()
        sections[(r["server"], r["grp"])][r["job"]][day].append(r)
    return sections


def _repo_series(store: Store, since: int) -> dict[tuple, list[tuple[int, float]]]:
    out: dict[tuple, list[tuple[int, float]]] = defaultdict(list)
    for r in store.query(
        "SELECT ts, metric, labels, value FROM observation WHERE source = 'repo_status' "
        "AND ts >= ? ORDER BY ts", [since]):
        lab = json.loads(r["labels"])
        out[(lab["distro"], lab["column"], r["metric"])].append((r["ts"], r["value"]))
    return out


def _queue_series(store: Store, since: int) -> dict[tuple, list[tuple[int, float]]]:
    out: dict[tuple, list[tuple[int, float]]] = defaultdict(list)
    for r in store.query(
        "SELECT ts, metric, labels, value FROM observation WHERE source = 'build_queue' "
        "AND ts >= ? ORDER BY ts", [since]):
        out[(json.loads(r["labels"])["distro"], r["metric"])].append((r["ts"], r["value"]))
    return out


def _build_queue(distro: str, series: dict) -> str:
    total = series.get((distro, "queue_total"))
    if not total:
        return ""
    when = datetime.fromtimestamp(total[-1][0], timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    rows = []
    for metric, label, fmt in (
            ("queue_total", "queued", _fmt),
            ("queue_buildable", "waiting for an executor", _fmt),
            ("queue_blocked", "blocked on upstream", _fmt),
            ("queue_oldest_s", "oldest wait", lambda v: _dur(v / 86400) if v else "-")):
        pts = series.get((distro, metric)) or []
        rows.append(f"<tr><td>{label}</td><td>{_spark(pts)}</td>"
                    f'<td class="v">{fmt(pts[-1][1]) if pts else "-"}</td></tr>')
    return ("<h3>Build queue</h3>"
            f'<p class="muted">Jobs queued on {BUILD_SERVER} as of {when}. <b>Blocked</b> jobs wait for an '
            "upstream job, as in a release cascade.</p>"
            f"<table>{''.join(rows)}</table>")


def _page_age(distro: str, series: dict, now: float) -> str:
    pts = series.get((distro, "", "page_generated_ts"))
    if not pts:
        return ""
    generated = pts[-1][1]
    age_days = (now - generated) / 86400
    stamp = datetime.fromtimestamp(generated, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    late = ' <span class="tag UNSTABLE">stale</span>' if age_days > STATUS_PAGE_STALE_HOURS / 24 else ""
    return (f'<p class="muted">Status page last generated <b>{stamp}</b> ({_dur(age_days)} ago){late}. '
            "Package data below is as of then.</p>")


def _packages(distro: str, series: dict, failures: list[dict], now: float) -> str:
    cols = sorted({k[1] for k in series if k[0] == distro} - {""})
    rows = []
    for col in cols:
        unbuilt, failed, total = (series.get((distro, col, m), []) for m in
                                  ("pkgs_unbuilt", "pkgs_failed", "pkgs_total"))
        if not total:
            continue
        rows.append(
            f"<tr><td>{html.escape(col)}</td><td>{_spark(unbuilt)}</td>"
            f'<td class="v">{_fmt(unbuilt[-1][1] if unbuilt else 0)} / {_fmt(total[-1][1])} unbuilt</td>'
            f'<td class="v">{_fmt(failed[-1][1] if failed else 0)} failing</td></tr>')
    if not rows:
        return ""
    items = []
    for f in sorted(failures, key=lambda f: (f["jenkins"] != "FAILURE", f["first_seen"])):
        cls = f["jenkins"] if f["jenkins"] in GLYPH else "OTHER"
        age = (now - f["first_seen"]) / 86400
        items.append(
            f'<tr><td><a href="{html.escape(f["url"])}">{html.escape(f["pkg"])}</a></td>'
            f'<td>{html.escape(f["col"])}</td>'
            f'<td><span class="tag {cls}">{html.escape(f["jenkins"] or "unknown")}</span></td>'
            f'<td class="muted">{f["state"]}</td><td class="v muted">{age:.0f}d</td></tr>')
    detail = (f"<details><summary>{len(items)} unbuilt packages, red jobs first</summary>"
              f'<div class="scroll"><table class="pkgs">{"".join(items)}</table></div></details>'
              if items else "")
    return ("<h3>Package build status</h3>" + _page_age(distro, series, now) +
            '<p class="muted">From the repo.ros2.org status page. <b>Unbuilt</b>: no repo has the current '
            "version. <b>Failing</b>: the Jenkins job is red; the rest are mostly aborted behind a failing "
            "dependency, or disabled.</p>"
            f"<table>{''.join(rows)}</table>{detail}")


def _release(store: Store, distro: str, since: int) -> str:
    latest: dict[str, dict] = {}
    for r in store.query(
        "SELECT ts, metric, labels, value FROM observation WHERE source = 'release_status' "
        "AND ts >= ? AND json_extract(labels, '$.distro') = ? ORDER BY ts", [since, distro]):
        lab = json.loads(r["labels"])
        cur = latest.get(lab["repo"])
        if cur is None or cur["ts"] != r["ts"]:
            cur = latest[lab["repo"]] = {"ts": r["ts"], **lab}
        cur[r["metric"]] = r["value"]
    if not latest:
        return ""
    pending = {r: v for r, v in latest.items() if v["commits_since_release"] > 0}
    untagged = {r: v for r, v in latest.items() if not v["tag"]}
    current = {r: v for r, v in latest.items() if r not in pending and r not in untagged}
    most = max((v["commits_since_release"] for v in pending.values()), default=0)

    def table(repos: dict, bars: bool = False) -> str:
        trs = []
        for repo, v in sorted(repos.items(), key=lambda kv: (-kv[1]["commits_since_release"], kv[0])):
            n, tag = v["commits_since_release"], v["tag"]
            org, name = repo.split("/", 1)
            cells = (f'<td><a href="https://github.com/{repo}"><span class="muted">{html.escape(org)}/</span>'
                     f"<b>{html.escape(name)}</b></a></td>"
                     f'<td><code>{html.escape(tag)}</code></td>' if tag else
                     f'<td><a href="https://github.com/{repo}">{html.escape(repo)}</a></td><td class="muted">none</td>')
            link = (f'<a href="https://github.com/{repo}/compare/{html.escape(tag)}...{html.escape(v["branch"])}">'
                    f"{_fmt(n)}</a>") if tag else "-"
            # square root, so one huge backlog does not flatten every other bar
            bar = f'<span class="bar" style="width:{6 * (n / most) ** 0.5:.2f}rem"></span>' if bars else ""
            age = _fmt(v["days_since_release"]) + "d" if tag else "-"
            trs.append(f'<tr>{cells}<td class="n">{link}{bar}</td><td class="v muted">{age}</td></tr>')
        head = "<tr><td>Repository</td><td>Latest tag</td><td>Commits since</td><td>Tag age</td></tr>"
        return f'<div class="scroll"><table class="sortable release">{head}{"".join(trs)}</table></div>'

    tiles = [(len(pending), "repos with unreleased commits", "warn" if pending else ""),
             (len(current), "repos up to date", ""),
             (_fmt(sum(v["commits_since_release"] for v in pending.values())), "unreleased commits", "")]
    if untagged:
        tiles.append((len(untagged), "repos with no tag found", ""))
    out = "<h3>Release status</h3><div class=\"tiles\">" + "".join(
        f'<div class="tile {cls}"><span class="n">{n}</span><span class="l">{label}</span></div>'
        for n, label, cls in tiles) + "</div>"
    if pending:
        out += "<h4>Needs a release</h4>" + table(pending, bars=True)
    for repos, label in ((untagged, "with no tag found"), (current, "up to date")):
        if repos:
            out += f"<details><summary>{len(repos)} repos {label}</summary>{table(repos)}</details>"
    return out


def _subtabs(slug: str, views: list[tuple[str, str, str]]) -> str:
    """Peer views [(name, label, body)] of one tab; `#<tab>/<name>` opens a view other than the
    first, whose name is "". Views without a body are dropped."""
    views = [v for v in views if v[2]]
    if len(views) < 2:
        return "".join(body for _, _, body in views)
    links = "".join(f'<a role="tab" data-view="{v}" href="#{slug}{"/" + v if v else ""}">{label}</a>'
                    for v, label, _ in views)
    bodies = "".join(f'<div class="view" data-view="{v}">{body}</div>' for v, _, body in views)
    return f'<nav class="subtabs" role="tablist">{links}</nav>{bodies}'


def _repos(store: Store, since: int) -> str:
    series: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for r in store.query(
        "SELECT ts, metric, labels, value FROM observation WHERE source = 'ros2_repos' "
        "AND ts >= ? ORDER BY ts", [since]):
        series[json.loads(r["labels"])["repo"]][r["metric"]].append((r["ts"], r["value"]))
    if not series:
        return ""
    cols = [("open_issues", "Open issues"), ("open_prs", "Open PRs"),
            ("issues_closed_7d", "Issues closed (7d)"), ("prs_closed_7d", "PRs closed (7d)")]
    head = "<tr><td>Repository</td>" + "".join(f"<td>{label}</td>" for _, label in cols) + "</tr>"
    trs = []
    for repo, m in sorted(series.items()):
        cells = "".join(f'<td class="v">{_fmt(m[k][-1][1]) if m.get(k) else "-"} {_spark(m.get(k, []), 80)}</td>'
                        for k, _ in cols)
        trs.append(f'<tr><td><a href="https://github.com/{repo}">{html.escape(repo)}</a></td>{cells}</tr>')
    return f'<div class="scroll"><table class="sortable repos">{head}{"".join(trs)}</table></div>'


def _generic(rows: list[dict]) -> str:
    series: dict[tuple, list[tuple[int, float]]] = defaultdict(list)
    for r in rows:
        series[(r["metric"], r["labels"])].append((r["ts"], r["value"]))
    trs = []
    for (metric, labels), pts in series.items():
        label = metric + (f" {json.loads(labels)}" if labels != "{}" else "")
        trs.append(f"<tr><td>{html.escape(label)}</td><td>{_spark(pts)}</td>"
                   f'<td class="v">{_fmt(pts[-1][1])}</td></tr>')
    return f"<table>{''.join(trs)}</table>"


def _alerts_button(alerts) -> str:
    worst = "bad" if any(a.severity == "bad" for a in alerts) else "warn" if alerts else "none"
    return (f'<button id="alerts-btn" class="{worst}" type="button" aria-controls="alerts" aria-expanded="false">'
            f'Alerts <span class="n">{len(alerts)}</span></button>')


def _alerts_aside(alerts) -> str:
    items = []
    for a in alerts:
        title = html.escape(a.title)
        if a.url:
            title = f'<a href="{html.escape(a.url)}">{title}</a>'
        detail = f' <span class="muted">{html.escape(a.detail)}</span>' if a.detail else ""
        key = html.escape(a.key or a.title, quote=True)
        items.append(
            f'<li class="{a.severity}" data-key="{key}" data-sev="{a.severity}"><b>{a.severity.upper()}</b> '
            f'{title}{detail} <a class="muted" href="#{a.tab}">[{html.escape(a.tab)}]</a>'
            '<button class="dismiss" type="button" title="Dismiss until it gets worse">×</button></li>')
    return (f'<aside class="side" id="alerts" aria-label="Alerts"><button class="close" type="button" '
            f'aria-label="Close alerts">×</button><h2>Alerts (<span class="count">{len(alerts)}</span>)</h2>'
            f'<p class="ok-note none"{" hidden" if alerts else ""}>No alerts firing.</p>'
            f'<ul class="alerts">{"".join(items)}</ul>'
            '<button class="toggle" type="button" hidden></button></aside>')


def _test_url(build_url: str, cls: str, name: str) -> str:
    """Deep link to a test in a build's JUnit report; Jenkins rewrites odd characters to '_'."""
    pkg, _, leaf = ctest.split(cls)[1].rpartition(".")
    safe = lambda x: re.sub(r"[^\w.\-]", "_", x)
    return f"{build_url}testReport/{safe(pkg) if pkg else '(root)'}/{safe(leaf)}/{safe(name)}/"


def _tests(store: Store, server: str, now: float, limit: int = 60, job_prefix: str = "") -> str:
    since = int(now) - MATRIX_DAYS * 86400
    fails = [r for r in store.query(
        "SELECT job, number, ts, class, name, age FROM test_failure WHERE server = ? AND ts >= ?", [server, since])
        if r["job"].startswith(job_prefix)]
    fetched = [r for r in store.query("SELECT job, number FROM test_fetch WHERE server = ? AND ts >= ?",
                                      [server, since]) if r["job"].startswith(job_prefix)]
    if not fetched:
        return ""
    urls = {(r["job"], r["number"]): r["url"] for r in store.query(
        "SELECT job, number, url FROM build WHERE server = ? AND ts >= ?", [server, since])}
    per_job: dict[str, list[int]] = defaultdict(list)
    for r in fetched:
        per_job[r["job"]].append(r["number"])
    latest = {job: max(nums) for job, nums in per_job.items()}

    tests: dict[tuple, dict] = {}
    for r in fails:
        t = tests.setdefault((r["class"], r["name"]), {"jobs": {}, "last_ts": 0})
        j = t["jobs"].setdefault(r["job"], {"builds": 0, "last": 0, "age": 0})
        j["builds"] += 1
        if r["number"] > j["last"]:
            j["last"], j["age"] = r["number"], r["age"] or 1
        t["last_ts"] = max(t["last_ts"], r["ts"])

    rows = []
    for (cls, name), t in tests.items():
        current = {job: j for job, j in t["jobs"].items() if j["last"] == latest.get(job)}
        age = max((j["age"] for j in current.values()), default=0)
        kind = "flaky" if not current else "new" if age <= 1 else "failing"
        t.update(current=current, age=age, kind=kind)
        rows.append(((cls, name), t))
    order = {"failing": 0, "new": 1, "flaky": 2}
    rows.sort(key=lambda kv: (order[kv[1]["kind"]], -len(kv[1]["current"]), -kv[1]["age"],
                              -sum(j["builds"] for j in kv[1]["jobs"].values())))

    trs = []
    for (cls, name), t in rows[:limit]:
        ctest_pkg = ctest.split(cls)[0]
        label = f'{html.escape(ctest_pkg)} <span class="muted">(CTest)</span>' if ctest_pkg else html.escape(cls)
        links = []
        for job, j in sorted(t["jobs"].items(), key=lambda kv: (kv[0] not in t["current"], kv[0])):
            url = urls.get((job, j["last"]))
            if url:
                links.append(f'<a href="{html.escape(_test_url(url, cls, name))}">{html.escape(job)}</a>'
                             f" #{j['last']}" + ("" if job in t["current"] else ' <span class="muted">(earlier)</span>'))
        runs = sum(j["builds"] for j in t["jobs"].values())
        of = sum(len(per_job[job]) for job in t["jobs"])
        trs.append(
            f'<tr><td class="t">{label}<br><b>{html.escape(name)}</b></td>'
            f'<td><span class="tag {t["kind"]}">{t["kind"]}</span></td>'
            f"<td>{'<br>'.join(links)}</td>"
            f'<td class="v">{runs}/{of} builds</td>'
            f'<td class="v">{t["age"] or ""}</td>'
            f'<td class="v muted">{(now - t["last_ts"]) / 86400:.0f}d ago</td></tr>')
    head = ("<tr><td>Test</td><td></td><td>Jobs (latest failing build)</td><td>Failed in</td>"
            "<td>Streak</td><td>Last failed</td></tr>")
    note = (f'<p class="muted">Tests that failed in the last {MATRIX_DAYS} days. <b>failing</b>: failing in the latest '
            "build of a job for 2+ builds; <b>new</b>: started failing in the latest build; <b>flaky</b>: failed "
            "earlier but passed in the latest build. Streak = consecutive failing builds. "
            f"{len(rows)} distinct tests{', showing ' + str(limit) if len(rows) > limit else ''}.</p>")
    body = f'<div class="scroll"><table class="tests">{head}{"".join(trs)}</table></div>' if trs else \
        '<p class="ok-note">No failing tests in the fetched builds.</p>'
    counts = {k: sum(1 for _, t in rows if t["kind"] == k) for k in ("failing", "new", "flaky")}
    summary = (f"{len(rows)} tests failed in the last {MATRIX_DAYS} days: "
               f"{counts['failing']} failing, {counts['new']} new, {counts['flaky']} flaky")
    return f"<h3>Failing tests</h3><details><summary>{summary}</summary>{note}{body}</details>"


ROSDISTRO_REPO = "ros/rosdistro"


def _gh(repo: str, query: str, kind: str = "pulls") -> str:
    return f"https://github.com/{repo}/{kind}?q=" + urllib.parse.quote_plus(query)


def _dur(days: float) -> str:
    if days < 1 / 24:
        return f"{days * 1440:.0f} min"
    if days < 1:
        return f"{days * 24:.0f} h"
    return f"{days:.1f} d" if days < 10 else f"{days:.0f} d"


def _queue(repo: str, rows: list[dict], now: float, t: Thresholds, flag_stale: bool = False) -> str:
    """Open PR (and, where collected, issue) health of one GitHub repo; every number links to the
    matching GitHub search."""
    series: dict[str, list[tuple[int, float]]] = defaultdict(list)
    for r in rows:
        series[r["metric"]].append((r["ts"], r["value"]))
    latest = {m: pts[-1][1] for m, pts in series.items()}
    day = lambda n: (datetime.fromtimestamp(now, timezone.utc) - timedelta(days=n)).strftime("%Y-%m-%d")
    pr = lambda q: _gh(repo, q)
    issue = lambda q: _gh(repo, q, "issues")
    oldest_pr = "is:pr is:open sort:created-asc"
    oldest_issue = "is:issue is:open sort:created-asc"

    days = latest.get("days_since_last_merge")
    stale = ("bad" if days >= t.rosdistro_days_since_merge_bad else
             "warn" if days >= t.rosdistro_days_since_merge_warn else "") if flag_stale and days is not None else ""
    tiles = [  # (metric, label, formatter, url, severity)
        ("open_prs", "open PRs", None, pr("is:pr is:open"), ""),
        ("open_prs_unreviewed", "open PRs, no review or comment", None,
         pr("is:pr is:open draft:false review:none comments:0"), ""),
        ("merged_7d", "PRs merged in 7 days", None, pr(f"is:pr is:merged merged:>={day(7)}"), ""),
        ("merged_30d", "PRs merged in 30 days", None, pr(f"is:pr is:merged merged:>={day(30)}"), ""),
        ("days_since_last_merge", "since last merge", _dur, pr("is:pr is:merged sort:updated-desc"), stale),
        ("open_issues", "open issues", None, issue("is:issue is:open"), ""),
        ("open_issues_no_reply", "open issues, no reply", None, issue("is:issue is:open comments:0"), ""),
        ("issues_opened_7d", "issues opened in 7 days", None, issue(f"is:issue created:>={day(7)}"), ""),
        ("issues_closed_7d", "issues closed in 7 days", None, issue(f"is:issue is:closed closed:>={day(7)}"), ""),
        ("issues_closed_30d", "issues closed in 30 days", None, issue(f"is:issue is:closed closed:>={day(30)}"), ""),
    ]
    out = []
    for metric, label, fmt, url, sev in tiles:
        if metric not in latest:
            continue
        value = fmt(latest[metric]) if fmt else _fmt(latest[metric])
        out.append(f'<a class="tile {sev}" href="{html.escape(url)}"><span class="n">{value}</span>'
                   f'<span class="l">{label}</span>{_spark(series[metric], 200)}</a>')

    facts = []
    for metric, label, url in [
        ("open_pr_age_p50_days", "Median open PR age", pr(oldest_pr)),
        ("open_pr_age_p90_days", "90th percentile open PR age", pr(oldest_pr)),
        ("open_pr_age_max_days", "Oldest open PR", pr(oldest_pr)),
        ("time_to_merge_p50_days", "Median PR time to merge (last 30 days)", pr(f"is:pr is:merged merged:>={day(30)}")),
        ("open_issue_age_p50_days", "Median open issue age", issue(oldest_issue)),
        ("open_issue_age_p90_days", "90th percentile open issue age", issue(oldest_issue)),
        ("open_issue_age_max_days", "Oldest open issue", issue(oldest_issue)),
    ]:
        if metric in latest:
            facts.append(f"<tr><td>{label}</td><td class=\"v\"><a href=\"{html.escape(url)}\">"
                         f"{_dur(latest[metric])}</a></td></tr>")
    return (f'<h3><a href="https://github.com/{repo}">{html.escape(repo)}</a></h3>'
            f'<div class="tiles">{"".join(out)}</div><table class="facts">{"".join(facts)}</table>')


def _span(seconds: float | None) -> str:
    if seconds is None:
        return "?"
    minutes = round(seconds / 60)
    return f"{minutes} min" if minutes < 90 else f"{minutes / 60:.1f} h"


# ci.ros2.org job suffix -> column heading, in display order. Anything else gets its own column.
PLATFORMS = {"linux": "Linux", "linux-aarch64": "aarch64", "linux-rhel": "RHEL", "windows": "Windows"}
POOL_LABELS = {"linux": "Linux", "linux_aarch64": "Linux aarch64", "windows-container": "Windows"}


def _platform(job: str) -> str:
    return re.sub(r"^(test_)?ci_", "", job)


# Jenkins result -> (CSS class, glyph, label) of a finished platform.
RESULTS = {"SUCCESS": ("passed", "✓", "passed"), "UNSTABLE": ("unstable", "!", "unstable"),
           "FAILURE": ("failed", "✗", "failed")}


def _pool_tiles(pools: list[dict], series: dict[str, list]) -> str:
    out = []
    for p in sorted(pools, key=lambda p: list(POOL_LABELS).index(p["name"]) if p["name"] in POOL_LABELS else 99):
        if not (p["agents"] or p["offline"] or p["waiting"]):
            continue
        detail = f'{p["busy"]} of {p["agents"]} agents busy'
        if p["offline"]:
            detail += f', {p["offline"]} offline'
        if p["waiting"]:
            detail += f' · longest wait {_span(p["oldest_s"])}'
        points = series.get(p["name"], [])
        out.append(
            f'<div class="tile{" warn" if p["offline"] else ""}">'
            f'<span class="l">{html.escape(POOL_LABELS.get(p["name"], p["name"]))}</span>'
            f'<span class="n">{p["waiting"]} <small>waiting</small></span>'
            f'<span class="l">{detail}</span>{_spark(points, 200) if len(points) > 1 else ""}</div>')
    return f'<div class="tiles">{"".join(out)}</div>'


def _ci_queue(store: Store, since: int) -> str:
    found = store.query("SELECT ts, data FROM queue_snapshot WHERE source = 'ci_queue'")
    if not found:
        return ""
    taken, data = found[0]["ts"], json.loads(found[0]["data"])
    series: dict[str, list] = defaultdict(list)
    for r in store.query(
        "SELECT ts, labels, value FROM observation WHERE source = 'ci_queue' AND metric = 'waiting' "
        "AND ts >= ? ORDER BY ts", [since]):
        series[json.loads(r["labels"])["pool"]].append((r["ts"], r["value"]))

    stamp = datetime.fromtimestamp(taken, timezone.utc)
    age = f'<time class="age" datetime="{stamp.isoformat()}">at {stamp:%Y-%m-%d %H:%M} UTC</time>'
    out = (f'<p class="muted">Snapshot of <a href="https://{CI_SERVER}">{CI_SERVER}</a> taken {age}.</p>'
           + _pool_tiles(data["pools"], series))

    requests = data["requests"]
    if not requests:
        return out + "<p>Nothing queued or running.</p>"
    present = {_platform(j["job"]) for q in requests for j in q["jobs"]}
    columns = [c for c in PLATFORMS if c in present] + sorted(present - set(PLATFORMS))

    def identity(q, job):
        return (tuple((p["repo"], p["number"]) for p in q["prs"]), q["distro"], q["packages"], job["job"])

    seen: dict[tuple, int] = defaultdict(int)
    for q in requests:
        for key in {identity(q, j) for j in q["jobs"] if q["prs"] and j["state"] != "done"}:
            seen[key] += 1

    def finish(q):
        etas = [j["eta_s"] for j in q["jobs"]]
        return None if None in etas else max(etas)

    trs = []
    # Soonest to finish first: the order in which results will arrive.
    for q in sorted(requests, key=lambda q: (finish(q) is None, finish(q) or 0)):
        tags = []
        if q["prs"] and all(p["state"] in ("merged", "closed") for p in q["prs"]):
            tags.append("PR already " + " / ".join(sorted({p["state"] for p in q["prs"]})))
        if q["prs"] and any(seen[identity(q, j)] > 1 for j in q["jobs"] if j["state"] != "done"):
            tags.append("queued twice")
        if q["prs"]:
            first = q["prs"][0]
            title = html.escape(first["title"])
            more = f" +{len(q['prs']) - 1} more" if len(q["prs"]) > 1 else ""
            links = ", ".join(
                f'<a href="https://github.com/{html.escape(p["repo"])}/pull/{p["number"]}">'
                f'{html.escape(p["repo"].split("/")[-1])}#{p["number"]}</a>' for p in q["prs"])
            authors = ", ".join(html.escape(a) for a in dict.fromkeys(p["author"] for p in q["prs"]) if a)
            head = (f'<a class="title" title="{title}" href="https://github.com/{html.escape(first["repo"])}'
                    f'/pull/{first["number"]}">{title or links}</a>')
            meta = [links + more, f"by {authors}" if authors else ""]
        else:
            name = html.escape(", ".join(q["branches"]) or q["jobs"][0]["job"])
            head, meta = f'<span class="title" title="{name}">{name}</span>', []
        scope = html.escape(f'{q["distro"]} · {q["packages"]}')
        if q.get("started_by"):
            meta.append(f'started by <b>{html.escape(q["started_by"])}</b>')
        meta.append(scope)
        sub = " · ".join(m for m in meta if m) + "".join(f' <span class="tag">{t}</span>' for t in tags)

        cells = []
        for column in columns:
            jobs = [j for j in q["jobs"] if _platform(j["job"]) == column]
            if not jobs:
                cells.append('<td class="p" data-sort="-"></td>')
                continue
            # Show whatever is still in progress ahead of anything already finished.
            job = max(jobs, key=lambda j: (j["state"] != "done", j["eta_s"] or 0))
            if job["state"] == "done":
                css, glyph, label = RESULTS.get(job["result"], ("waiting", "–", job["result"].lower()))
                tip, text = f'{label} after {_span(job["seconds"])}', f"{glyph} {label}"
            else:
                running = job["state"] == "running"
                css = job["state"]
                tip = f'{"running" if running else "waiting"} for {_span(job["seconds"])}'
                text = f'{"▶" if running else "◷"} {_span(job["eta_s"])}'
            cells.append(
                f'<td class="p" data-sort="{job["eta_s"] if job["eta_s"] is not None else "-"}">'
                f'<a class="chip {css}" href="{html.escape(job["url"])}" title="{tip}">{html.escape(text)}</a></td>')
        trs.append(f'<tr><td class="pr">{head}<span class="sub">{sub}</span></td>{"".join(cells)}</tr>')

    heads = "".join(f"<td>{html.escape(PLATFORMS.get(c, c))}</td>" for c in columns)
    return out + (
        '<h3>Pull requests</h3><p class="legend muted"><span><b class="chip running">▶</b> running</span>'
        '<span><b class="chip waiting">◷</b> waiting for an agent</span>'
        '<span><b class="chip passed">✓</b> passed</span><span><b class="chip unstable">!</b> test failures</span>'
        '<span><b class="chip failed">✗</b> failed</span>'
        "<span>Times are a rough estimate of how long until that platform finishes.</span></p>"
        f'<div class="scroll"><table class="sortable ciqueue"><tr><td>Pull request</td>{heads}</tr>'
        f'{"".join(trs)}</table></div>')


COMPLETED = ("SUCCESS", "UNSTABLE")  # failed and aborted builds stop early and would flatter the times
TIMES_DAYS = 7
SLOWER = 0.2  # last week's median this much above the window's is flagged


def _section_label(server: str, grp: str) -> str:
    if (server, grp) == (CI_SERVER, "pr"):
        return f"PR jobs on {CI_SERVER}"
    if (server, grp) == (CI_SERVER, "nightly"):
        return f"Nightly jobs on {CI_SERVER}"
    label = next((lab for _, view, lab in DISTROS if server == BUILD_SERVER and grp == view), None)
    return f"{label} ({grp}) nightly jobs on {server}" if label else f"{grp} on {server}"


def _build_times(sections: dict[tuple, dict], now: float) -> str:
    """Duration statistics of the completed builds of every collected job, per section."""
    order = [(CI_SERVER, "pr"), (CI_SERVER, "nightly")] + [(BUILD_SERVER, v) for _, v, _ in DISTROS]
    keys = sorted((k for k in sections if not (k[0] == BUILD_SERVER and k[1] in RETIRED.values())),
                  key=lambda k: (order.index(k) if k in order else len(order), k))
    week = now - TIMES_DAYS * 86400
    out = []
    for key in keys:
        trs = []
        for job, by_day in sorted(sections[key].items()):
            done = sorted((b for day in by_day.values() for b in day if b["result"] in COMPLETED),
                          key=lambda b: b["ts"])
            if not done:
                continue
            secs = [b["duration_s"] for b in done]
            p90 = statistics.quantiles(secs, n=10)[8] if len(secs) > 1 else secs[0]
            median = statistics.median(secs)
            recent = [b["duration_s"] for b in done if b["ts"] >= week]
            change, css = "-", ""
            if recent and median:
                delta = statistics.median(recent) / median - 1
                change = f"{delta:+.0%}"
                css = "slower" if delta >= SLOWER else "faster" if delta <= -SLOWER else ""
            daily = [(int(datetime.combine(day, datetime.min.time(), timezone.utc).timestamp()),
                      statistics.median(b["duration_s"] for b in builds if b["result"] in COMPLETED) / 60)
                     for day, builds in sorted(by_day.items()) if any(b["result"] in COMPLETED for b in builds)]
            url = html.escape(_job_url(done[-1]["url"]))
            trs.append(
                f'<tr><td><a href="{url}">{html.escape(job)}</a></td><td data-sort="{len(secs)}">{len(secs)}</td>'
                f'<td data-sort="{median:.0f}">{_duration(int(median))}</td>'
                f'<td data-sort="{statistics.mean(secs):.0f}">{_duration(int(statistics.mean(secs)))}</td>'
                f'<td data-sort="{p90:.0f}">{_duration(int(p90))}</td>'
                f'<td class="{css}" data-sort="{change}">{change}</td><td>{_spark(daily, 100)}</td></tr>')
        if trs:
            head = ("<tr><td>Job</td><td>Builds</td><td>Median</td><td>Mean</td><td>90th pct</td>"
                    f"<td>Last {TIMES_DAYS}d vs median</td><td>Daily median</td></tr>")
            out.append(f"<h3>{html.escape(_section_label(*key))}</h3>"
                       f'<div class="scroll"><table class="sortable times">{head}{"".join(trs)}</table></div>')
    if not out:
        return ""
    return (f'<p class="muted">How long builds take, over the last {WINDOW_DAYS} days. Only builds that '
            "completed (passed, or finished with test failures) count, since failed and aborted builds stop early. "
            f"Highlighted changes: the {TIMES_DAYS}-day median {SLOWER:.0%} or more away from the "
            f"{WINDOW_DAYS}-day one.</p>" + "".join(out))


PEOPLE_DAYS = (7, 30)


def _avatar(login: str, size: int = 40) -> str:
    return (f'<img src="https://github.com/{urllib.parse.quote(login)}.png?size={size}" alt="" loading="lazy">')


def _people(store: Store, now: float) -> str:
    found = store.query("SELECT ts, data FROM queue_snapshot WHERE source = 'contributions'")
    if not found:
        return ""
    taken, prs = found[0]["ts"], json.loads(found[0]["data"])["prs"]
    short, long_ = (now - d * 86400 for d in PEOPLE_DAYS)
    people: dict[str, dict] = defaultdict(lambda: {"merged": [0, 0], "reviewed": [0, 0], "open": [],
                                                    "repos": defaultdict(int)})
    for pr in prs:
        if pr["a"] and pr["s"] == "merged" and pr["m"] >= long_:
            p = people[pr["a"]]
            p["merged"][1] += 1
            p["merged"][0] += pr["m"] >= short
            p["repos"][pr["r"]] += 1
        if pr["a"] and pr["s"] == "open":
            people[pr["a"]]["open"].append(pr)
            people[pr["a"]]["repos"][pr["r"]] += 1
        for who, at in pr["v"].items():
            if at >= long_:
                p = people[who]
                p["reviewed"][1] += 1
                p["reviewed"][0] += at >= short
                p["repos"][pr["r"]] += 1
    people = {k: v for k, v in people.items() if v["merged"][1] or v["reviewed"][1] or v["open"]}
    if not people:
        return ""
    score = lambda kv: (-(kv[1]["merged"][1] + kv[1]["reviewed"][1]), -len(kv[1]["open"]), kv[0].lower())
    ranked = sorted(people.items(), key=score)

    def name(login):
        return f'<a href="https://github.com/{html.escape(login)}">{_avatar(login)}{html.escape(login)}</a>'

    def repos(p, n=3):
        top = sorted(p["repos"].items(), key=lambda kv: (-kv[1], kv[0]))
        more = f" +{len(top) - n}" if len(top) > n else ""
        return ", ".join(html.escape(r.split("/")[-1]) for r, _ in top[:n]) + more

    trs = []
    for rank, (login, p) in enumerate(ranked, 1):
        nums = [p["merged"][1], p["merged"][0], p["reviewed"][1], p["reviewed"][0], len(p["open"])]
        cells = "".join(f'<td class="v" data-sort="{n}">{n or ""}</td>' for n in nums)
        trs.append(f'<tr><td class="v" data-sort="{rank}">{rank}</td><td>{name(login)}</td>{cells}'
                   f'<td class="repos">{repos(p)}</td></tr>')
    s7, s30 = PEOPLE_DAYS
    head = (f"<tr><td>#</td><td>Person</td><td>Merged {s30}d</td><td>Merged {s7}d</td><td>Reviewed {s30}d</td>"
            f"<td>Reviewed {s7}d</td><td>Open PRs</td><td>Most active in</td></tr>")
    merged = sum(1 for pr in prs if pr["s"] == "merged" and pr["m"] >= long_)
    reviewed = sum(1 for pr in prs if any(at >= long_ for at in pr["v"].values()))
    tiles = [(len(people), f"people active in {s30} days"), (merged, f"PRs merged in {s30} days"),
             (reviewed, f"PRs reviewed in {s30} days"), (sum(len(p["open"]) for p in people.values()), "open PRs")]
    stamp = datetime.fromtimestamp(taken, timezone.utc)
    note = (f'<p class="muted">Pull requests to the repositories in ros2.repos, as of {stamp:%Y-%m-%d %H:%M} UTC. '
            f"Ranked by PRs merged plus PRs reviewed in the last {s30} days; click a heading to sort by it. "
            "<b>Reviewed</b> counts PRs someone else authored that the person submitted a review on. "
            "<b>Open PRs</b> are ones updated in the last 30 days. Bots are left out.</p>")
    board = (note + '<div class="tiles">' + "".join(
        f'<div class="tile"><span class="n">{n}</span><span class="l">{label}</span></div>' for n, label in tiles)
        + f'</div><div class="scroll"><table class="sortable people">{head}{"".join(trs)}</table></div>')

    busy = sorted(((login, p) for login, p in people.items() if p["open"]),
                  key=lambda kv: (-len(kv[1]["open"]), kv[0].lower()))
    def mine(open_prs):
        return repos({"repos": {r: sum(pr["r"] == r for pr in open_prs) for r in {pr["r"] for pr in open_prs}}})

    items = []
    for login, p in busy:
        lis = []
        for pr in sorted(p["open"], key=lambda pr: -pr["c"]):
            age = _dur((now - pr["c"]) / 86400)
            draft = ' <span class="tag">draft</span>' if pr["d"] else ""
            reviewers = (f' <span class="muted">reviewed by {html.escape(", ".join(sorted(pr["v"])))}</span>'
                         if pr["v"] else "")
            lis.append(f'<li><a href="https://github.com/{html.escape(pr["r"])}/pull/{pr["n"]}">'
                       f'{html.escape(pr["r"].split("/")[-1])}#{pr["n"]}</a> {html.escape(pr["t"])}{draft} '
                       f'<span class="muted">opened {age} ago</span>{reviewers}</li>')
        items.append(f'<details class="person"><summary>{_avatar(login, 36)}<b>{html.escape(login)}</b> '
                     f'<span class="muted">{len(p["open"])} open · {mine(p["open"])}</span></summary>'
                     f'<ul>{"".join(lis)}</ul></details>')
    working = ('<p class="muted">Open pull requests updated in the last 30 days, by author.</p>'
               + "".join(items)) if items else ""
    return _subtabs("people", [("", "Leaderboard", board), ("open", "Working on", working)])


def _tab(slug: str, label: str, content: str, failing: int = 0) -> tuple[str, str]:
    badge = f'<span class="badge" title="jobs whose latest build failed">{failing} ✗</span>' if failing else ""
    link = f'<a role="tab" href="#{slug}">{html.escape(label)}{badge}</a>'
    return link, f'<section class="panel" id="{slug}"><h2>{html.escape(label)}</h2>{content}</section>'


def render(store: Store, out_dir: str, thresholds: Thresholds | None = None,
           live_queue_url: str | None = None) -> Path:
    now = time.time()
    thresholds = thresholds or Thresholds()
    alerts = evaluate(store, now, thresholds)
    matrices = _load_matrix_data(store, now)
    series = _repo_series(store, int(now) - WINDOW_DAYS * 86400)
    queue = _queue_series(store, int(now) - WINDOW_DAYS * 86400)
    failures: dict[str, list[dict]] = defaultdict(list)
    for f in store.query(
        "SELECT distro, col, pkg, state, jenkins, version, url, first_seen FROM pkg_failure "
        "WHERE resolved IS NULL ORDER BY first_seen"):
        failures[f["distro"]].append(f)

    tabs: list[tuple[str, str]] = []

    times = _build_times(matrices, now)
    for key in TIMING_ONLY:
        matrices.pop(key, None)
    jobs = matrices.pop((CI_SERVER, "nightly"), None)
    nightlies, failing = "", 0
    if jobs:
        table, failing = _matrix(jobs, now)
        nightlies = LEGEND + table + _tests(store, CI_SERVER, now)
    queued = _ci_queue(store, int(now) - WINDOW_DAYS * 86400)
    if queued and live_queue_url:
        queued = f'<div data-live="{html.escape(live_queue_url)}">{queued}</div>'
    if content := _subtabs("ci", [("", "Nightlies", nightlies), ("queue", "Queue", queued),
                                  ("times", "Build times", times),
                                  ("cache", "Compiler cache", _ccache(store, now))]):
        tabs.append(_tab("ci", "CI", content, failing))

    for distro, view, label in DISTROS:
        jobs = matrices.pop((BUILD_SERVER, view), None)
        content, failing = "", 0
        if jobs:
            table, failing = _matrix(jobs, now)
            content += (f"<h3>{view} nightly jobs on {BUILD_SERVER}</h3>" + LEGEND + table
                        + _tests(store, BUILD_SERVER, now, job_prefix=f"{view}__"))
        content += _build_queue(distro, queue)
        content += _subtabs(distro, [
            ("", "Package build status", _packages(distro, series, failures.get(distro, []), now)),
            ("release", "Release status", _release(store, distro, int(now) - WINDOW_DAYS * 86400))])
        if content:
            tabs.append(_tab(distro, label, content, failing))

    for view in RETIRED.values():
        matrices.pop((BUILD_SERVER, view), None)
    known = {d for d, _, _ in DISTROS} | set(RETIRED)
    for distro in sorted({k[0] for k in series} - known):
        if content := _packages(distro, series, failures.get(distro, []), now):
            tabs.append(_tab(distro, distro, content))

    # Anything left: other Jenkins sections, then generic metric sources such as rosdistro.
    for (server, grp), jobs in sorted(matrices.items()):
        table, failing = _matrix(jobs, now)
        tabs.append(_tab(f"{server}-{grp}".replace(".", "-"), f"{server} {grp}", LEGEND + table, failing))
    by_source: dict[str, list[dict]] = defaultdict(list)
    for r in store.query(
        "SELECT ts, source, metric, labels, value FROM observation WHERE ts >= ? "
        "ORDER BY source, metric, labels, ts", [int(now) - WINDOW_DAYS * 86400]):
        if r["source"] not in ("repo_status", "build_queue", "ros2_repos", "release_status", "ci_queue",
                               "contributions"):  # drawn above
            by_source[r["source"]].append(r)

    # rosdistro first, then every other GitHub repo ("owner/name") that is being tracked.
    repos = [s_ for s_ in by_source if s_ == "rosdistro" or "/" in s_]
    repos.sort(key=lambda s_: (s_ != "rosdistro", s_))
    pulls = ""
    if repos:
        pulls = "".join(
            _queue(ROSDISTRO_REPO if src == "rosdistro" else src, by_source.pop(src), now, thresholds,
                   flag_stale=src == "rosdistro") for src in repos)
        pulls += (f'<p class="muted">Tiles and values link to the matching search on github.com. '
                  f"Trend lines cover the last {WINDOW_DAYS} days.</p>")
    if content := _subtabs("github", [("", "Pull requests", pulls),
                                      ("repos", "Repositories", _repos(store, int(now) - WINDOW_DAYS * 86400))]):
        tabs.append(_tab("github", "GitHub", content))
    if content := _people(store, now):
        tabs.append(_tab("people", "People", content))
    footlinks = ""
    for source, rows in sorted(by_source.items()):
        link, panel = _tab(source, source, f'<p class="muted">Last {WINDOW_DAYS} days.</p>' + _generic(rows))
        if source == "collector":  # about the dashboard itself: linked from the header, not a tab
            footlinks, link = ' <a class="muted" href="#collector">Collector status</a>', ""
        tabs.append((link, panel))

    page = PAGE.replace("%UPDATED%", time.strftime("%Y-%m-%d %H:%M", time.gmtime())).replace(
        "%TABS%", "".join(t[0] for t in tabs)).replace(
        "%PANELS%", "".join(t[1] for t in tabs) or "<p>No data yet.</p>").replace(
        "%FOOTLINKS%", footlinks).replace(
        "%ALERTS%", _alerts_aside(alerts)).replace("%ALERTBTN%", _alerts_button(alerts))
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    path = out / "index.html"
    path.write_text(page)
    return path
