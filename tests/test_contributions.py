import json
import time

from rhd.collectors import contributions
from rhd.collectors.contributions import ContributionsCollector, compact
from rhd.render import _build_times, render
from rhd.store import SqliteStore

NOW = int(time.time())
DAY = 86400
REPOS = """repositories:
  ros2/rcl:
    type: git
    url: https://github.com/ros2/rcl.git
    version: rolling
"""


def iso(days_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - days_ago * DAY))


def user(login, bot=False):
    return {"__typename": "Bot" if bot else "User", "login": login}


def pr(number, author, state="OPEN", merged=None, reviews=(), draft=False):
    return {"number": number, "title": f"PR {number}", "isDraft": draft, "state": state,
            "createdAt": iso(20), "mergedAt": iso(merged) if merged is not None else None,
            "author": author,
            "reviews": {"nodes": [{"author": a, "submittedAt": iso(d)} for a, d in reviews]}}


NODES = [
    pr(1, user("alice"), "MERGED", merged=2, reviews=[(user("bob"), 3), (user("alice"), 3)]),
    pr(2, user("alice"), "MERGED", merged=20, reviews=[(user("bob"), 40)]),  # review before the window
    pr(3, user("bob"), reviews=[(user("mergify", bot=True), 1), (user("carol"), 1)], draft=True),
    pr(4, user("dependabot[bot]")),
    {},  # an issue the search matched
]


def test_compact_drops_bots_self_reviews_and_old_reviews():
    since = NOW - 30 * DAY
    first = compact("ros2/rcl", NODES[0], since)
    assert first["a"] == "alice" and first["s"] == "merged" and list(first["v"]) == ["bob"]
    assert compact("ros2/rcl", NODES[1], since)["v"] == {}
    assert list(compact("ros2/rcl", NODES[2], since)["v"]) == ["carol"]
    assert compact("ros2/rcl", NODES[3], since) is None
    assert compact("ros2/rcl", NODES[4], since) is None
    assert compact("ros2/rcl", NODES[2], since, frozenset({"carol"}))["v"] == {}


def collect(monkeypatch, tmp_path):
    pages = [{"nodes": NODES[:2], "pageInfo": {"hasNextPage": True, "endCursor": "c"}},
             {"nodes": NODES[2:], "pageInfo": {"hasNextPage": False, "endCursor": None}}]
    calls = []

    def graphql(query, variables):
        calls.append(variables)
        return {"search": pages[len(calls) - 1]}
    monkeypatch.setattr(contributions, "graphql", graphql)
    store = SqliteStore(str(tmp_path / "t.db"))
    c = ContributionsCollector(page_fetch=lambda url: REPOS)
    c.bind(store)
    records = c.collect()
    store.write(NOW, records)
    return store, c, calls


def test_collects_every_page_once_per_interval(monkeypatch, tmp_path):
    store, c, calls = collect(monkeypatch, tmp_path)
    assert [v["after"] for v in calls] == [None, "c"]
    assert calls[0]["q"].startswith("repo:ros2/rcl is:pr updated:>=")
    data = json.loads(store.query("SELECT data FROM queue_snapshot WHERE source = 'contributions'")[0]["data"])
    assert [p["n"] for p in data["prs"]] == [1, 2, 3]
    assert c.collect() == []  # ran recently


def test_people_tab_ranks_and_lists_open_prs(monkeypatch, tmp_path):
    store, _, _ = collect(monkeypatch, tmp_path)
    text = render(store, str(tmp_path / "site")).read_text()
    people = text[text.index('id="people"'):]
    board = people[:people.index('data-view="open"', people.index("</table>"))]
    order = [board.index(f">{who}</a>") for who in ("alice", "bob", "carol")]
    assert order == sorted(order)  # alice: 2 merged; bob: 1 reviewed + 1 open; carol: 1 reviewed
    assert "dependabot" not in people and "mergify" not in people
    assert 'href="https://github.com/ros2/rcl/pull/3"' in people and "draft" in people
    assert 'href="#people/open"' in text


def build(job, days_ago, minutes, result="SUCCESS", server="ci.ros2.org", grp="pr"):
    from datetime import datetime, timezone
    ts = NOW - int(days_ago * DAY)
    return {"server": server, "grp": grp, "job": job, "number": int(ts), "ts": ts, "result": result,
            "duration_s": minutes * 60, "url": f"https://ci.ros2.org/job/{job}/{ts}/",
            "day": datetime.fromtimestamp(ts, timezone.utc).date()}


def sections(builds):
    from collections import defaultdict
    out = defaultdict(lambda: defaultdict(lambda: defaultdict(list)))
    for b in builds:
        out[(b["server"], b["grp"])][b["job"]][b["day"]].append(b)
    return out


def test_build_times_use_completed_builds_and_flag_slowdowns():
    builds = [build("ci_linux", d, 60) for d in range(8, 28)] + [build("ci_linux", d, 120) for d in range(0, 6)]
    builds += [build("ci_linux", 1, 5, "FAILURE"), build("ci_windows", 2, 90, "UNSTABLE"),
               build("nightly_linux_release", 1, 200, grp="nightly")]
    text = _build_times(sections(builds), NOW)
    assert text.index("PR jobs on ci.ros2.org") < text.index("Nightly jobs on ci.ros2.org")
    linux = text[text.index(">ci_linux<"):text.index("</tr>", text.index(">ci_linux<"))]
    assert '<td data-sort="26">26</td>' in linux  # the failed build is not counted
    assert 'class="slower"' in linux and "+100%" in linux
    assert ">1h30m<" in text  # ci_windows, unstable still counts


def test_pr_builds_get_no_matrix_and_no_alerts(tmp_path):
    from rhd.alerts import evaluate
    from rhd.models import Build
    store = SqliteStore(str(tmp_path / "t.db"))
    store.write(NOW, [Build("ci.ros2.org", "pr", "ci_linux", n, NOW - n * 3600, "FAILURE", 600,
                            f"https://ci.ros2.org/job/ci_linux/{n}/") for n in range(1, 8)]
                + [Build("ci.ros2.org", "pr", "ci_linux", 9, NOW - 10 * 3600, "SUCCESS", 3600,
                         "https://ci.ros2.org/job/ci_linux/9/")])
    text = render(store, str(tmp_path / "site")).read_text()
    assert "ci.ros2.org pr" not in text and 'class="matrix"' not in text
    assert "PR jobs on ci.ros2.org" in text and ">ci_linux<" in text
    assert not evaluate(store, NOW)
