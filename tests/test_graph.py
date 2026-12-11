import json

from rhd import graph


def test_build_distro(monkeypatch):
    # msgs <- broken <- blocked; msgs has a test-only dependency back on blocked.
    def info(*maintainers):
        return {"url": "https://github.com/o/r.git", "version": "1.0.0-1", "release_url": "",
                "release_tag": "", "maintainers": list(maintainers)}

    ada = ("Ada", "ada@example.com")
    pkgs = {
        "msgs": ("common", {"blocked": graph.TEST}, "ROS core", info(ada)),
        "broken": ("drivers", {"msgs": graph.BUILD | graph.EXEC}, "Drivers", info(ada)),
        "blocked": ("app", {"broken": graph.EXEC, "unreleased": graph.BUILD}, "app-org", info()),
    }
    monkeypatch.setattr(graph, "release_dates", lambda repos: {"common": 1700000000})
    monkeypatch.setattr(graph, "load_packages", lambda distro: pkgs)
    monkeypatch.setattr(graph, "load_status", lambda distro: {"msgs": ["e", "e", "m"]})
    data = graph.build_distro("rolling")
    state = dict(zip(data["names"], data["state"]))
    assert state == {"msgs": graph.OK, "broken": graph.ROOT, "blocked": graph.BLOCKED}
    assert dict(zip(data["names"], data["blocks"]))["broken"] == 1
    assert len(data["edges"]) == 3 * 3  # the test edge is kept, the unreleased dependency is not
    assert len(data["group"]) == 3
    assert data["people"] == [ada]
    assert dict(zip(data["names"], data["maintainers"])) == {"msgs": [0], "broken": [0], "blocked": []}
    assert data["repoInfo"]["common"] == ["https://github.com/o/r.git", "1.0.0-1", 1700000000]
    assert data["repoInfo"]["app"][2] is None
    json.dumps(data)


def test_project_of():
    entry = {"source": {"url": "https://github.com/ros2/rclcpp.git"}}
    assert graph.project_of("rclcpp", entry) == "ROS core"
    assert graph.project_of("rviz", entry) == "RViz & rqt"
    assert graph.project_of("thing", {}) == "Other"
