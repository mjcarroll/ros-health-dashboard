import json

from rhd import graph


def test_build_distro(monkeypatch):
    # msgs <- broken <- blocked; msgs has a test-only dependency back on blocked.
    pkgs = {
        "msgs": ("common", {"blocked": graph.TEST}, "ROS core"),
        "broken": ("drivers", {"msgs": graph.BUILD | graph.EXEC}, "Drivers"),
        "blocked": ("app", {"broken": graph.EXEC, "unreleased": graph.BUILD}, "app-org"),
    }
    monkeypatch.setattr(graph, "load_packages", lambda distro: pkgs)
    monkeypatch.setattr(graph, "load_status", lambda distro: {"msgs": ["e", "e", "m"]})
    data = graph.build_distro("rolling")
    state = dict(zip(data["names"], data["state"]))
    assert state == {"msgs": graph.OK, "broken": graph.ROOT, "blocked": graph.BLOCKED}
    assert dict(zip(data["names"], data["blocks"]))["broken"] == 1
    assert len(data["edges"]) == 3 * 3  # the test edge is kept, the unreleased dependency is not
    assert len(data["group"]) == 3
    json.dumps(data)


def test_project_of():
    entry = {"source": {"url": "https://github.com/ros2/rclcpp.git"}}
    assert graph.project_of("rclcpp", entry) == "ROS core"
    assert graph.project_of("rviz", entry) == "RViz & rqt"
    assert graph.project_of("thing", {}) == "Other"
