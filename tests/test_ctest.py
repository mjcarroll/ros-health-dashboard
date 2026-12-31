import json
import time

from rhd import ctest, mcp
from rhd.collectors.jenkins import JenkinsCollector
from rhd.models import Build, TestFailures
from rhd.render import _test_url, render
from rhd.store import SqliteStore

LINUX = "-- run_test.py: invoking following command in '/tmp/ws/build_isolated/tf2_ros':\n - /tmp/ws/x\n"
WINDOWS = "-- run_test.py: invoking following command in 'C:\\ci\\ws\\build\\rclpy':\n - python\n"
SPACES = "-- run_test.py: invoking following command in '/j/work space/build space/rcl':\n"


def test_package_comes_from_the_run_test_header():
    assert ctest.qualify("projectroot", LINUX) == "tf2_ros/projectroot"
    assert ctest.qualify("projectroot", WINDOWS) == "rclpy/projectroot"
    assert ctest.qualify("projectroot.test.rclcpp", SPACES) == "rcl/projectroot.test.rclcpp"
    # Without the header, the result file path names it.
    assert ctest.qualify("projectroot", "--gtest_output=xml:/ws/test_results/rcutils/t.gtest.xml") == "rcutils/projectroot"


def test_other_classes_and_unknown_packages_are_unchanged():
    assert ctest.qualify("rclpy.TestExecutor", LINUX) == "rclpy.TestExecutor"
    assert ctest.qualify("projectroots", LINUX) == "projectroots"
    assert ctest.qualify("projectroot", "no path here") == "projectroot"
    assert ctest.split("rclpy.a/b") == (None, "rclpy.a/b")
    assert ctest.split("projectroot") == (None, "projectroot")


def test_links_use_the_class_jenkins_knows():
    assert _test_url("https://j/1/", "rclpy/projectroot", "test_x") == "https://j/1/testReport/(root)/projectroot/test_x/"
    assert _test_url("https://j/1/", "rclcpp/projectroot.test.rclcpp", "t") == \
        "https://j/1/testReport/projectroot.test/rclcpp/t/"


class Client:
    def __init__(self, report):
        self.report = report

    def text(self, path):
        return self.report


def failing(report, fmt):
    c = JenkinsCollector(label="s", base_url="x", user_env="U", token_env="T", client=Client(report),
                         tests=True, test_report=fmt)
    return c._failing_tests(Build("s", "g", "j", 1, 0, "UNSTABLE", 1, "u")).cases


def test_both_report_formats_name_the_package():
    case = {"className": "projectroot", "name": "t", "status": "FAILED", "age": 1, "failedSince": 2}
    js = json.dumps({"suites": [{"cases": [{**case, "errorStackTrace": LINUX}, {**case, "errorStackTrace": None}]}]})
    assert failing(js, "json") == [("tf2_ros/projectroot", "t", 1, 2), ("projectroot", "t", 1, 2)]
    xml = ("<cases><case><age>1</age><className>projectroot</className><errorStackTrace>" + LINUX +
           "</errorStackTrace><failedSince>2</failedSince><name>t</name></case></cases>")
    assert failing(xml, "xml") == [("tf2_ros/projectroot", "t", 1, 2)]


def test_same_test_name_in_two_packages_stays_apart(tmp_path):
    now = int(time.time())
    store = SqliteStore(str(tmp_path / "t.db"))
    store.write(now, [
        Build("ci.ros2.org", "nightly", "nightly_a", 1, now - 60, "UNSTABLE", 1, "https://j/a/1/", 2, 0, 9),
        TestFailures("ci.ros2.org", "nightly_a", 1, now - 60,
                     [("rclpy/projectroot", "test_executor", 1, 1),
                      ("rclcpp/projectroot.test.rclcpp", "test_executor", 1, 1)])])
    out = mcp.call_tool(mcp.Context(store, now=now), "failing_tests", {})
    names = [t["test"] for t in json.loads(out["content"][0]["text"])["tests"]]
    assert sorted(names) == ["rclcpp.test_executor", "rclpy.test_executor"]
    text = render(store, str(tmp_path / "site")).read_text()
    for pkg in ("rclpy", "rclcpp"):
        assert f'{pkg} <span class="muted">(CTest)</span><br><b>test_executor</b>' in text
    assert "https://j/a/1/testReport/(root)/projectroot/test_executor/" in text
