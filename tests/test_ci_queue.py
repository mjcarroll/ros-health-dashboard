import json
import time

from rhd.collectors.ci_queue import CiQueueCollector, estimate, parse_repos
from rhd.models import QueueSnapshot
from rhd.render import render
from rhd.store import SqliteStore

NOW = 1_800_000_000.0
GIST = "https://gist.githubusercontent.com/someone/abc123/raw/def/ros2.repos"


def actions(launcher, **params):
    params = {"CI_BUILD_ARGS": "--packages-up-to rviz_common --cmake-args -DX=1", "CI_ROS_DISTRO": "rolling",
              "CI_ROS2_REPOS_URL": GIST, **params}
    return [{"causes": [{"upstreamProject": "ci_launcher", "upstreamBuild": launcher}]},
            {"parameters": [{"name": k, "value": v} for k, v in params.items()]}]


class Client:
    def json(self, path):
        ms = lambda age_s: int((NOW - age_s) * 1000)
        if path.startswith("/queue/"):
            return {"items": [{"why": "Waiting for next available executor on ‘linux’", "inQueueSince": ms(600),
                               "task": {"name": "ci_linux"}, "actions": actions(7)}]}
        if path.startswith("/computer/"):
            return {"computer": [
                {"assignedLabels": [{"name": "linux"}], "offline": False, "executors": [{"currentExecutable": {
                    "url": "https://ci.ros2.org/job/ci_linux-rhel/5/", "timestamp": ms(1000),
                    "estimatedDuration": 3_000_000, "actions": actions(7)}}]},
                {"assignedLabels": [{"name": "linux_aarch64"}], "offline": True, "executors": [{}]},
            ]}
        if path.startswith("/job/ci_launcher/7/"):
            return {"actions": [{"causes": [{"userId": "launcher-user"}]}]}
        if "tree=builds" in path:
            if not path.startswith("/job/ci_windows/"):
                return {"builds": []}
            return {"builds": [
                {"number": 9, "result": "SUCCESS", "duration": 60_000, "actions": actions(7)},
                {"number": 8, "result": "FAILURE", "duration": 60_000, "actions": actions(7)},
                {"number": 6, "result": "FAILURE", "duration": 60_000, "actions": actions(999)}]}
        assert path.startswith("/job/ci_linux/")
        return {"lastBuild": {"estimatedDuration": 1_000_000}}


def github(path):
    if path == "/gists/abc123":
        return {"description": "CI input for PR ros2/rviz#12"}
    assert path == "/repos/ros2/rviz/issues/12"
    return {"title": "Fix <b>crash</b>", "user": {"login": "octocat"}, "state": "closed",
            "pull_request": {"merged_at": "2026-01-01T00:00:00Z"}}


def collect():
    return CiQueueCollector(client=Client(), github=github, clock=lambda: NOW).collect()


def snapshot():
    return json.loads(next(r for r in collect() if isinstance(r, QueueSnapshot)).data)


def test_jobs_of_one_launch_form_a_request_with_its_pr():
    [request] = snapshot()["requests"]
    assert request["prs"] == [{"repo": "ros2/rviz", "number": 12, "title": "Fix <b>crash</b>",
                               "author": "octocat", "state": "merged"}]
    assert request["packages"] == "up-to rviz_common"
    assert sorted((j["job"], j["state"]) for j in request["jobs"]) == [
        ("ci_linux", "waiting"), ("ci_linux-rhel", "running"), ("ci_windows", "done")]
    assert request["started_by"] == "launcher-user"


def test_finished_platform_links_its_newest_build():
    done = next(j for j in snapshot()["requests"][0]["jobs"] if j["state"] == "done")
    assert (done["result"], done["url"]) == ("SUCCESS", "https://ci.ros2.org/job/ci_windows/9/")


def test_waiting_job_finishes_after_the_running_one_plus_its_own_duration():
    jobs = {j["job"]: j for j in snapshot()["requests"][0]["jobs"]}
    assert jobs["ci_linux-rhel"]["eta_s"] == 2000
    assert jobs["ci_linux"]["eta_s"] == 3000


def test_pool_counts():
    pools = {p["name"]: p for p in snapshot()["pools"]}
    assert (pools["linux"]["busy"], pools["linux"]["agents"], pools["linux"]["waiting"],
            pools["linux"]["oldest_s"]) == (1, 1, 1, 600)
    assert (pools["linux_aarch64"]["agents"], pools["linux_aarch64"]["offline"]) == (0, 1)


def test_estimate_is_unknown_without_a_duration():
    jobs = [{"pool": "linux", "seconds": 20, "duration_s": None}, {"pool": "linux", "seconds": 10, "duration_s": 5}]
    estimate({"linux": [0]}, jobs)
    assert [j["eta_s"] for j in jobs] == [None, None]


def test_parse_repos():
    text = "repositories:\n  ros2/rviz:\n    type: git\n    url: https://github.com/ros2/rviz.git\n    version: x\n"
    assert parse_repos(text) == {"ros2/rviz": ("https://github.com/ros2/rviz.git", "x")}


def test_render_queue_tab(tmp_path):
    store = SqliteStore(str(tmp_path / "t.db"))
    now = int(time.time())
    for ts in (now - 900, now):
        store.write(ts, collect())
    text = render(store, str(tmp_path / "site")).read_text()
    assert 'id="queue"' in text and "github.com/ros2/rviz/pull/12" in text and "rviz#12" in text and "octocat" in text
    assert "PR already merged" in text
    assert "started by <b>launcher-user</b>" in text
    assert 'class="chip passed" href="https://ci.ros2.org/job/ci_windows/9/"' in text
    assert "<b>crash" not in text  # PR titles are escaped
    assert 'href="#ci_queue"' not in text  # not duplicated as a generic tab
    assert len(store.query("SELECT * FROM queue_snapshot")) == 1
