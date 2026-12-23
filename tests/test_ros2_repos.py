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
    packages, release = ("", "Packages", "<p>pk</p>"), ("release", "Release", "<p>rel</p>")
    html = _subtabs("jazzy", [packages, release])
    assert 'href="#jazzy"' in html and 'href="#jazzy/release"' in html
    assert _subtabs("jazzy", [packages, ("release", "Release", "")]) == "<p>pk</p>"


def test_version_branch_matches_tags_that_were_never_merged_back():
    def node(name, status):
        return {"name": name, "compare": {"status": status, "aheadBy": 0}}

    nodes = [node("v3.7.0", "DIVERGED"), node("v3.6.4-rc1", "DIVERGED"),
             node("v3.6.3", "DIVERGED"), node("v2.10.1-rc1", "AHEAD")]
    assert ros2_repos.pick_tag(nodes, "3.6.x")["name"] == "v3.6.3"
    # Distro branches still need the tag to be on the branch.
    assert ros2_repos.pick_tag(nodes, "rolling")["name"] == "v2.10.1-rc1"
    # A version branch with no tag of its own series falls back to the same rule.
    assert ros2_repos.pick_tag(nodes, "4.0.x")["name"] == "v2.10.1-rc1"


def test_force_ignores_a_recent_run(monkeypatch):
    class Store:
        def query(self, sql, params):
            return [{1: 1}]  # something was recorded recently

    collector = ros2_repos.ReleaseStatusCollector("rolling")
    collector.bind(Store())
    monkeypatch.delenv("RHD_FORCE", raising=False)
    assert collector._recent()
    monkeypatch.setenv("RHD_FORCE", "true")
    assert not collector._recent()


def test_ros2_repos_covers_extra_repos(monkeypatch):
    state = {"repository": {"openPrs": {"totalCount": 1}, "openIssues": {"totalCount": 2}},
             "prClosed": {"issueCount": 0}, "issueClosed": {"issueCount": 0}}
    monkeypatch.setattr(ros2_repos, "graphql", lambda q, v: state)
    c = ros2_repos.Ros2ReposCollector(extra=["ros2/ros2_documentation", "ros2/rcl"], page_fetch=lambda url: REPOS)
    assert sorted({o.labels["repo"] for o in c.collect()}) == ["ros2/rcl", "ros2/ros2_documentation"]
