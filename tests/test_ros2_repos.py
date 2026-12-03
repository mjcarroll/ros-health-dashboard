from rhd.collectors import ros2_repos
from rhd.collectors.ros2_repos import ReleaseStatusCollector, parse_repos
from rhd.render import _release, _subtabs
from rhd.store import SqliteStore

REPOS = """repositories:
  ros2/rcl:
    type: git
    url: https://github.com/ros2/rcl.git
    version: jazzy
"""


def tag(name, status, ahead):
    return {"name": name, "target": {"committedDate": "2026-01-01T00:00:00Z"},
            "compare": {"status": status, "aheadBy": ahead}}


def test_release_status_picks_tag_on_branch_and_records_daily(monkeypatch, tmp_path):
    nodes = [tag("11.0.0", "DIVERGED", 9), tag("9.2.1", "AHEAD", 3)]
    monkeypatch.setattr(ros2_repos, "graphql", lambda q, v: {"repository": {"refs": {"nodes": nodes}}})
    assert parse_repos(REPOS) == [("ros2/rcl", "jazzy")]

    store = SqliteStore(str(tmp_path / "t.db"))
    c = ReleaseStatusCollector("jazzy", page_fetch=lambda url: REPOS)
    c.bind(store)
    obs = c.collect()
    assert obs[0].value == 3 and obs[0].labels["tag"] == "9.2.1"
    import time
    store.write(int(time.time()), obs)
    assert c.collect() == []
    assert "9.2.1" in _release(store, "jazzy", 0)


def test_package_and_release_status_are_peer_views():
    html = _subtabs("jazzy", "<p>pk</p>", "<p>rel</p>")
    assert 'href="#jazzy"' in html and 'href="#jazzy/release"' in html
    assert _subtabs("jazzy", "<p>pk</p>", "") == "<p>pk</p>"
