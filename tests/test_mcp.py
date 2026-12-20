import json
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from rhd import mcp
from rhd.models import Build, BuildClass, Observation, QueueSnapshot, TestFailures
from rhd.serve import handler
from rhd.store import SqliteStore

NOW = 1_800_000_000
CI = "https://ci.ros2.org/job"


def seeded(tmp_path):
    store = SqliteStore(str(tmp_path / "rhd.db"))
    day = 86400
    store.write(NOW, [
        Build("ci.ros2.org", "nightly", "nightly_linux_debug", 10, NOW - 3 * day, "SUCCESS", 1, f"{CI}/nightly_linux_debug/10/"),
        Build("ci.ros2.org", "nightly", "nightly_linux_debug", 11, NOW - 2 * day, "FAILURE", 1, f"{CI}/nightly_linux_debug/11/"),
        Build("ci.ros2.org", "nightly", "nightly_linux_debug", 12, NOW - day, "FAILURE", 1, f"{CI}/nightly_linux_debug/12/"),
        Build("ci.ros2.org", "nightly", "nightly_win_rep", 7, NOW - day, "UNSTABLE", 1, f"{CI}/nightly_win_rep/7/", 2, 0, 900),
        Build("ci.ros2.org", "pr", "ci_linux", 99, NOW - day, "FAILURE", 1, f"{CI}/ci_linux/99/"),
        BuildClass("ci.ros2.org", "nightly_linux_debug", 11, NOW - 2 * day, "infra", "disk full"),
        BuildClass("ci.ros2.org", "nightly_linux_debug", 12, NOW - day, "code", "rclcpp"),
        TestFailures("ci.ros2.org", "nightly_win_rep", 7, NOW - day,
                     [("rclcpp.TestSpin", "spin_some", 2, 6), ("demo_nodes_cpp", "test_tutorial", 1, 7)]),
        TestFailures("ci.ros2.org", "nightly_linux_debug", 12, NOW - day, [("rclcpp.TestSpin", "spin_some", 1, 12)]),
        Observation("rosdistro", "open_prs", 41),
        Observation("rosdistro", "days_since_last_merge", 0.4),
        Observation("release_status", "commits_since_release", 5,
                    {"distro": "jazzy", "repo": "ros2/rclcpp", "tag": "28.1.2", "branch": "jazzy"}),
        Observation("release_status", "commits_since_release", 0,
                    {"distro": "jazzy", "repo": "ros2/rcl", "tag": "9.2.1", "branch": "jazzy"}),
        Observation("release_status", "commits_since_release", 3,
                    {"distro": "rolling", "repo": "ros2/rcl", "tag": "10.0.0", "branch": "rolling"}),
        QueueSnapshot("ci_queue", json.dumps({"pools": []})),
    ])
    store.execute([(
        "INSERT INTO pkg_failure (distro, col, pkg, state, jenkins, version, url, first_seen) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [d, col, pkg, "missing", "FAILURE", "1.0.0", "u", NOW - 3600])
        for d, col, pkg in [("rolling", "R64", "nav2_core"), ("rolling", "Rv8", "nav2_core"),
                            ("rolling", "R64", "slam_toolbox"), ("jazzy", "J64", "other")]])
    return store


def call(store, name, args=None, client=None):
    out = mcp.call_tool(mcp.Context(store, now=NOW, jenkins_client=client), name, args or {})
    assert not out.get("isError"), out
    return json.loads(out["content"][0]["text"])


def test_nightly_status_history_and_streak(tmp_path):
    jobs = {j["job"]: j for j in call(seeded(tmp_path), "nightly_status", {"days": 5})["jobs"]}
    assert "ci_linux" not in jobs  # PR jobs are not nightlies
    debug = jobs["nightly_linux_debug"]
    assert debug["history"] == "FfS"
    # The infra failure ends the streak of real failures.
    assert debug["consecutive_real_failures"] == 1
    assert debug["last"]["failure_reason"] == "rclcpp"
    assert jobs["nightly_win_rep"]["last"]["failed_tests"] == 2


def test_nightly_status_failing_only(tmp_path):
    store = seeded(tmp_path)
    store.write(NOW, [Build("ci.ros2.org", "nightly", "nightly_ok", 1, NOW - 60, "SUCCESS", 1, "u")])
    names = [j["job"] for j in call(store, "nightly_status", {"failing_only": True})["jobs"]]
    assert "nightly_ok" not in names and "nightly_linux_debug" in names


def test_failing_tests_groups_by_test_across_jobs(tmp_path):
    store = seeded(tmp_path)
    out = call(store, "failing_tests", {"days": 3})
    first = out["tests"][0]
    assert first["test"] == "rclcpp.TestSpin.spin_some"
    assert set(first["jobs"]) == {"nightly_win_rep", "nightly_linux_debug"}
    assert first["max_age"] == 2
    assert call(store, "failing_tests", {"match": "demo"})["count"] == 1


def test_package_failures_by_distro(tmp_path):
    out = call(seeded(tmp_path), "package_failures", {"distro": "rolling"})
    assert out["count"] == 2
    assert out["packages"][0]["package"] == "nav2_core"
    assert set(out["packages"][0]["platforms"]) == {"R64", "Rv8"}


def test_release_status_filters_distro_and_released(tmp_path):
    store = seeded(tmp_path)
    out = call(store, "release_status", {"distro": "jazzy"})
    assert [r["repo"] for r in out["repos"]] == ["ros2/rclcpp"]
    assert out["repos"][0]["commits_since_release"] == 5
    assert call(store, "release_status", {"distro": "jazzy", "min_commits": 0})["count"] == 2


def test_rosdistro_and_queue(tmp_path):
    store = seeded(tmp_path)
    assert call(store, "rosdistro_queue")["metrics"]["open_prs"] == 41
    assert call(store, "ci_queue")["snapshot"] == {"pools": []}


def test_health_summary_runs(tmp_path):
    out = call(seeded(tmp_path), "health_summary")
    assert isinstance(out["alerts"], list)


class FakeJenkins:
    def __init__(self, text):
        self.text, self.asked = text, None

    def console_tail(self, job, number, nbytes):
        self.asked = (job, number, nbytes)
        return self.text


def test_build_log_tail_grep_and_infra(tmp_path):
    log = "\n".join(["setup"] * 5 + ["error: boom in rclcpp", "after", "x"] + ["E: Failed to fetch http://m/p.deb"])
    client = FakeJenkins(log)
    out = call(seeded(tmp_path), "build_log", {"url": f"{CI}/nightly_linux_debug/12/console", "grep": "boom",
                                               "context": 1}, client)
    assert client.asked == ("nightly_linux_debug", 12, 64 * 1024)
    assert out["log"] == "setup\nerror: boom in rclcpp\nafter"
    assert out["infra_signature"].startswith("apt package download failed")


def test_build_log_rejects_other_hosts(tmp_path):
    out = mcp.call_tool(mcp.Context(seeded(tmp_path), now=NOW), "build_log",
                        {"url": "https://build.ros2.org/job/Rci__nightly/1/"})
    assert out["isError"] and "bot challenge" in out["content"][0]["text"]


def test_bad_arguments_are_tool_errors(tmp_path):
    store = seeded(tmp_path)
    ctx = mcp.Context(store, now=NOW)
    assert mcp.call_tool(ctx, "package_failures", {})["isError"]
    assert mcp.call_tool(ctx, "failing_tests", {"days": "x"})["isError"]
    assert mcp.call_tool(ctx, "failing_tests", {"match": "("})["isError"]
    assert mcp.call_tool(ctx, "nope", {})["isError"]


def test_protocol(tmp_path):
    store = seeded(tmp_path)
    make = lambda: mcp.Context(store, now=NOW)
    init = mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                       "params": {"protocolVersion": "2025-03-26"}}, make)
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, make) is None
    tools = mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, make)["result"]["tools"]
    assert len(tools) == 12 and all(t["annotations"]["readOnlyHint"] for t in tools)
    assert mcp.handle({"jsonrpc": "2.0", "id": 3, "method": "bogus"}, make)["error"]["code"] == -32601
    assert mcp.handle_body(b"{", make)[0] == 400
    assert mcp.handle_body(b'{"jsonrpc":"2.0","method":"notifications/initialized"}', make) == (202, None)


def post(port, body, token=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/mcp", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.load(resp)
    except urllib.error.HTTPError as e:
        return e.code, None


def test_http_endpoint_requires_token(tmp_path):
    seeded(tmp_path)
    db = str(tmp_path / "rhd.db")
    make = lambda: mcp.Context(SqliteStore(db), now=NOW)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler(None, make, "s3cret"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        msg = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
               "params": {"name": "rosdistro_queue", "arguments": {}}}
        assert post(port, msg)[0] == 401
        assert post(port, msg, "wrong")[0] == 401
        status, body = post(port, msg, "s3cret")
        assert status == 200
        assert json.loads(body["result"]["content"][0]["text"])["metrics"]["open_prs"] == 41
    finally:
        server.shutdown()


def test_http_endpoint_off_without_token(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler(None))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        assert post(server.server_address[1], {"jsonrpc": "2.0", "id": 1, "method": "ping"}, "x")[0] == 404
    finally:
        server.shutdown()


class FakeGitHub:
    def __init__(self, comments, committed="2027-01-15T08:00:00Z"):
        self.pages = {
            "/repos/ros2/rclcpp/pulls/3504": {"head": {"sha": "abc123"}, "title": "Fix spin", "state": "open"},
            "/repos/ros2/rclcpp/commits/abc123": {"commit": {"committer": {"date": committed}}},
            "/repos/ros2/rclcpp/issues/3504/comments?per_page=100&page=1": comments,
        }

    def __call__(self, path):
        return self.pages[path]


class FakeBuilds:
    def __init__(self, builds):
        self.builds = builds  # {(job, number): (start unix s, result or "RUNNING")}

    def json(self, path):
        m = __import__("re").match(r"/job/([^/]+)/(\d+)/", path)
        start, result = self.builds[(m.group(1), int(m.group(2)))]
        return {"timestamp": start * 1000, "building": result == "RUNNING",
                "result": None if result == "RUNNING" else result, "duration": 1}


def badges(*builds):
    return "\n".join(f"[![Build Status](http://ci.ros2.org/buildStatus/icon?job={j}&build={n})]"
                     f"(http://ci.ros2.org/job/{j}/{n}/)" for j, n in builds)


HEAD_TS = 1_800_000_000  # 2027-01-15T08:00:00Z


def pr_status(comments, builds):
    ctx = mcp.Context(None, now=NOW, jenkins_client=FakeBuilds(builds), github_rest=FakeGitHub(comments))
    out = mcp.call_tool(ctx, "pr_ci_status", {"pr": "https://github.com/ros2/rclcpp/pull/3504"})
    assert not out.get("isError"), out
    return json.loads(out["content"][0]["text"])


def test_pr_ci_status_green_on_head():
    plats = ["ci_linux", "ci_linux-aarch64", "ci_linux-rhel", "ci_windows"]
    old = [{"body": badges(*[(p, 10) for p in plats]), "user": {"login": "mjcarroll"}}]
    new = [{"body": "Pulls: ros2/rclcpp#3504\n" + badges(*[(p, 20) for p in plats]), "user": {"login": "mjcarroll"}}]
    builds = {**{(p, 10): (HEAD_TS - 3600, "FAILURE") for p in plats},
              **{(p, 20): (HEAD_TS + 600, "SUCCESS") for p in plats}}
    out = pr_status(old + new, builds)
    assert out["verdict"] == "green"
    assert out["platforms_not_run_on_head"] == []
    assert {b["number"] for b in out["on_head"]} == {20}


def test_pr_ci_status_stale_and_not_run():
    out = pr_status([{"body": badges(("ci_linux", 5)), "user": {}}], {("ci_linux", 5): (HEAD_TS - 60, "SUCCESS")})
    assert out["verdict"].startswith("stale")
    assert pr_status([{"body": "lgtm", "user": {}}], {})["verdict"].startswith("not run")


def test_pr_ci_status_running_unstable_and_missing_platform():
    out = pr_status([{"body": badges(("ci_linux", 7), ("ci_windows", 8)), "user": {}}],
                    {("ci_linux", 7): (HEAD_TS + 1, "UNSTABLE"), ("ci_windows", 8): (HEAD_TS + 1, "RUNNING")})
    assert out["verdict"] == "running"
    assert out["platforms_not_run_on_head"] == ["ci_linux-aarch64", "ci_linux-rhel"]
    out = pr_status([{"body": badges(("ci_linux", 7)), "user": {}}], {("ci_linux", 7): (HEAD_TS + 1, "UNSTABLE")})
    assert out["verdict"].startswith("unstable")


def test_pr_ci_status_rejects_bad_ref():
    out = mcp.call_tool(mcp.Context(None, now=NOW), "pr_ci_status", {"pr": "rclcpp 3504"})
    assert out["isError"]


def test_buildfarm_queue_and_snapshot(tmp_path):
    store = seeded(tmp_path)
    store.write(NOW - 60, [Observation("build_queue", "queue_total", 12, {"distro": "rolling"}),
                           Observation("build_queue", "queue_oldest_s", 900, {"distro": "rolling"})])
    assert call(store, "buildfarm_queue")["distros"]["rolling"] == {"queue_total": 12, "queue_oldest_s": 900}
    snap = call(store, "snapshot")
    assert [j["job"] for j in snap["nightlies_not_green"]] == ["nightly_linux_debug", "nightly_win_rep"]
    assert snap["failing_tests"][0]["test"] == "rclcpp.TestSpin.spin_some"
    assert snap["packages_not_built"] == {"jazzy": 1, "rolling": 2}
    assert snap["needs_release"]["jazzy"] == [{"repo": "ros2/rclcpp", "commits": 5, "days": None}]
    assert snap["rosdistro"]["open_prs"] == 41
    assert snap["buildfarm_queue"]["rolling"]["queue_total"] == 12


def test_pr_ci_status_issue_not_pr():
    def gh(path):
        raise urllib.error.HTTPError(path, 404, "Not Found", {}, None)
    out = mcp.call_tool(mcp.Context(None, now=NOW, github_rest=gh), "pr_ci_status", {"pr": "ros2/ros2cli#1352"})
    assert out["isError"] and "not a pull request" in out["content"][0]["text"]


def test_calls_are_recorded_and_summarised(tmp_path):
    store = seeded(tmp_path)
    calls = []
    make = lambda: mcp.Context(store, now=NOW)
    msg = lambda i, name, args: {"jsonrpc": "2.0", "id": i, "method": "tools/call",
                                 "params": {"name": name, "arguments": args}}
    mcp.handle(msg(1, "failing_tests", {"match": "rclcpp", "days": 3}), make, calls.append, "claude-code/2.1")
    mcp.handle(msg(2, "failing_tests", {"days": 3, "match": "rclcpp"}), make, calls.append, "claude-code/2.1")
    mcp.handle(msg(3, "package_failures", {}), make, calls.append, None)
    mcp.handle({"jsonrpc": "2.0", "id": 4, "method": "tools/list"}, make, calls.append)
    assert [c["tool"] for c in calls] == ["failing_tests", "failing_tests", "package_failures"]
    assert calls[0]["args"] == calls[1]["args"] == '{"days":3,"match":"rclcpp"}'  # canonical
    assert calls[2]["ok"] == 0 and "distro is required" in calls[2]["error"]
    assert calls[0]["result_bytes"] > 0 and calls[0]["client"] == "claude-code/2.1"
    for c in calls:
        c["ts"] = NOW - 60
    from rhd.serve import INSERT_MCP_CALL, MCP_CALL_FIELDS
    store.execute([(INSERT_MCP_CALL, [c[f] for f in MCP_CALL_FIELDS]) for c in calls])
    usage = call(store, "mcp_usage", {"days": 1})
    assert usage["calls"] == 3
    top = usage["tools"][0]
    assert top["tool"] == "failing_tests" and top["calls"] == 2
    assert top["top_args"] == [{"args": {"days": 3, "match": "rclcpp"}, "calls": 2}]
    assert usage["tools"][1]["errors"] == 1
    assert "snapshot" in usage["unused_tools"]
    assert usage["clients"] == {"claude-code/2.1": 2, "unknown": 1}


def test_call_log_writes_in_background(tmp_path):
    import time as _time
    from rhd.serve import CallLog
    db = str(tmp_path / "log.db")
    log = CallLog(lambda: SqliteStore(db)).start()
    log.record({"ts": NOW, "tool": "snapshot", "args": "{}", "ok": 1, "error": None,
                "duration_ms": 5, "result_bytes": 10, "client": "x"})
    for _ in range(50):
        rows = SqliteStore(db).query("SELECT tool FROM mcp_call")
        if rows:
            break
        _time.sleep(0.05)
    assert rows == [{"tool": "snapshot"}]


def test_http_records_user_agent(tmp_path):
    seeded(tmp_path)
    db = str(tmp_path / "rhd.db")
    calls = []

    class Log:
        record = staticmethod(calls.append)

    server = ThreadingHTTPServer(("127.0.0.1", 0),
                                 handler(None, lambda: mcp.Context(SqliteStore(db), now=NOW), "t", Log()))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        post(server.server_address[1], {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                        "params": {"name": "ci_queue", "arguments": {}}}, "t")
    finally:
        server.shutdown()
    assert calls[0]["tool"] == "ci_queue" and calls[0]["client"].startswith("Python-urllib")
