"""Read-only MCP endpoint over the dashboard store (the Fly.io service serves it at POST /mcp).

Streamable HTTP transport with plain JSON responses: no SSE stream and no sessions, since every tool
is a stateless read. Tools answer from the store the collectors fill, except build_log, which reads
a ci.ros2.org console live. build.ros2.org consoles sit behind a bot challenge and are not fetched.
"""

import json
import re
import time
import traceback
from collections import defaultdict

from . import jenkins
from .alerts import Thresholds, evaluate
from .collectors.jenkins import INFRA_PATTERNS, breadcrumb

PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "ros-health", "version": "0.1.0"}
INSTRUCTIONS = (
    "Read-only ROS 2 project health: ci.ros2.org and build.ros2.org nightlies, failing tests, package "
    "build status, release status, the rosdistro queue and the CI queue, as collected hourly (the CI "
    "queue every 15 minutes) by the ROS health dashboard. Start with health_summary. Results carry the "
    "collection time; check Jenkins directly only to confirm something newer than that."
)
RESULT_LETTER = {"SUCCESS": "S", "UNSTABLE": "U", "FAILURE": "F", "ABORTED": "A", "NOT_BUILT": "N",
                 "RUNNING": "R"}
CI_ROS2 = "https://ci.ros2.org"
BUILD_URL = re.compile(r"^https://ci\.ros2\.org/job/([^/]+)/(\d+)(?:/.*)?$")
MAX_LOG_KB = 512
MAX_LOG_LINES = 400


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(ts)) if ts else None


def _int(args, key, default, lo, hi):
    value = args.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"{key} must be an integer")
    return max(lo, min(hi, value))


def _latest_observations(store, source, since):
    """Newest value per (metric, labels) for a source, from rows newer than since."""
    out = {}
    for r in store.query(
            "SELECT ts, metric, labels, value FROM observation WHERE source = ? AND ts >= ? ORDER BY ts",
            [source, since]):
        out[(r["metric"], r["labels"])] = r
    return out


# Tools. Each takes (ctx, args) and returns something JSON-serialisable.

def health_summary(ctx, args):
    alerts = evaluate(ctx.store, ctx.now, ctx.thresholds)
    return {
        "as_of": _iso(ctx.now),
        "alerts": [{"severity": a.severity, "tab": a.tab, "title": a.title, "detail": a.detail,
                    "url": a.url} for a in alerts],
        "dashboard": "https://mjcarroll.io/ros-health-dashboard/",
    }


def nightly_status(ctx, args):
    days = _int(args, "days", 3, 1, 14)
    since = int(ctx.now) - days * 86400
    sql = ("SELECT b.server, b.grp, b.job, b.number, b.ts, b.result, b.fail, b.total, b.url, "
           "c.kind, c.reason FROM build b LEFT JOIN build_class c "
           "ON c.server = b.server AND c.job = b.job AND c.number = b.number "
           "WHERE b.ts >= ? AND b.grp != 'pr'")
    params: list = [since]
    if args.get("server"):
        sql += " AND b.server = ?"
        params.append(args["server"])
    if args.get("group"):
        sql += " AND b.grp = ?"
        params.append(args["group"])
    jobs = defaultdict(list)
    for r in ctx.store.query(sql + " ORDER BY b.number DESC", params):
        jobs[(r["server"], r["grp"], r["job"])].append(r)
    out = []
    for (server, grp, job), builds in sorted(jobs.items()):
        last = builds[0]
        streak = 0
        for b in builds:
            if b["result"] != "FAILURE" or b["kind"] == "infra":
                break
            streak += 1
        if args.get("failing_only") and last["result"] in ("SUCCESS", "RUNNING"):
            continue
        out.append({
            "server": server, "group": grp, "job": job,
            # Newest first; lowercase f = a failure classified as infrastructure.
            "history": "".join("f" if b["kind"] == "infra" else RESULT_LETTER.get(b["result"], "?")
                               for b in builds),
            "last": {"number": last["number"], "started": _iso(last["ts"]), "result": last["result"],
                     "failed_tests": last["fail"], "total_tests": last["total"], "url": last["url"],
                     "failure_class": last["kind"], "failure_reason": last["reason"]},
            "consecutive_real_failures": streak,
        })
    return {"days": days, "legend": "S success, U unstable (test failures), F failure, f infra failure, "
                                    "A aborted, R running; newest first", "jobs": out}


def failing_tests(ctx, args):
    days = _int(args, "days", 2, 1, 14)
    limit = _int(args, "limit", 100, 1, 500)
    since = int(ctx.now) - days * 86400
    sql = ("SELECT t.server, t.job, t.number, t.ts, t.class, t.name, t.age, t.since, b.url "
           "FROM test_failure t LEFT JOIN build b "
           "ON b.server = t.server AND b.job = t.job AND b.number = t.number WHERE t.ts >= ?")
    params: list = [since]
    if args.get("job"):
        sql += " AND t.job = ?"
        params.append(args["job"])
    match = re.compile(args["match"], re.I) if args.get("match") else None
    tests: dict = {}
    for r in ctx.store.query(sql + " ORDER BY t.ts DESC", params):
        name = f"{r['class']}.{r['name']}" if r["class"] else r["name"]
        if match and not match.search(name):
            continue
        t = tests.setdefault(name, {"test": name, "jobs": {}, "max_age": 0})
        if r["job"] not in t["jobs"]:  # newest build per job only
            t["jobs"][r["job"]] = {"build": r["number"], "age": r["age"], "failing_since": r["since"],
                                   "url": r["url"]}
            t["max_age"] = max(t["max_age"], r["age"] or 0)
    ranked = sorted(tests.values(), key=lambda t: (-len(t["jobs"]), -t["max_age"], t["test"]))
    return {"days": days, "server": "ci.ros2.org (build.ros2.org test reports are not collected)",
            "count": len(ranked), "tests": ranked[:limit]}


def package_failures(ctx, args):
    distro = args.get("distro")
    if not distro:
        raise ValueError("distro is required, e.g. rolling")
    limit = _int(args, "limit", 200, 1, 1000)
    pkgs: dict = {}
    for r in ctx.store.query(
            "SELECT col, pkg, state, jenkins, version, url, first_seen FROM pkg_failure "
            "WHERE distro = ? AND resolved IS NULL ORDER BY first_seen", [distro]):
        p = pkgs.setdefault(r["pkg"], {"package": r["pkg"], "version": r["version"], "platforms": {},
                                       "first_seen": _iso(r["first_seen"])})
        p["platforms"][r["col"]] = {"state": r["state"], "jenkins": r["jenkins"], "url": r["url"]}
    ranked = sorted(pkgs.values(), key=lambda p: (-len(p["platforms"]), p["first_seen"] or ""))
    return {"distro": distro, "count": len(ranked),
            "legend": "missing = no deb for any version, stale = only an older version is built",
            "packages": ranked[:limit]}


def ci_queue(ctx, args):
    rows = ctx.store.query("SELECT ts, data FROM queue_snapshot WHERE source = 'ci_queue'")
    if not rows:
        return {"error": "no CI queue snapshot collected yet"}
    return {"as_of": _iso(rows[0]["ts"]), "snapshot": json.loads(rows[0]["data"]),
            "live_page": "https://ros-health-collectors.fly.dev/queue"}


def rosdistro_queue(ctx, args):
    latest = _latest_observations(ctx.store, "rosdistro", int(ctx.now) - 3 * 86400)
    if not latest:
        return {"error": "no rosdistro observations in the last 3 days"}
    return {"as_of": _iso(max(r["ts"] for r in latest.values())),
            "metrics": {metric: round(r["value"], 2) for (metric, _), r in sorted(latest.items())},
            "prs": "https://github.com/ros/rosdistro/pulls"}


def release_status(ctx, args):
    distro = args.get("distro")
    if not distro:
        raise ValueError("distro is required, e.g. jazzy")
    min_commits = _int(args, "min_commits", 1, 0, 10000)
    latest = _latest_observations(ctx.store, "release_status", int(ctx.now) - 3 * 86400)
    repos: dict = {}
    for (metric, labels), r in latest.items():
        lab = json.loads(labels)
        if lab.get("distro") != distro:
            continue
        repo = repos.setdefault(lab["repo"], {"repo": lab["repo"], "branch": lab.get("branch"),
                                              "tag": lab.get("tag") or None, "as_of": _iso(r["ts"])})
        repo[metric] = int(r["value"])
    out = [r for r in repos.values()
           if r.get("commits_since_release", 0) >= min_commits or r.get("commits_since_release") == -1]
    out.sort(key=lambda r: (-(r.get("commits_since_release") or 0), r["repo"]))
    return {"distro": distro, "legend": "commits_since_release -1 = no release tag found on the branch",
            "count": len(out), "repos": out}


def build_log(ctx, args):
    url = (args.get("url") or "").strip()
    m = BUILD_URL.match(url)
    if not m:
        raise ValueError("url must be a ci.ros2.org build, e.g. https://ci.ros2.org/job/nightly_linux_debug/4100/ "
                         "(build.ros2.org consoles are behind a bot challenge and are not fetched)")
    job, number = m.group(1), int(m.group(2))
    kb = _int(args, "tail_kb", 64, 1, MAX_LOG_KB)
    text = ctx.jenkins().console_tail(job, number, kb * 1024)
    if text is None:
        return {"error": f"no console for {job} #{number} (missing, or its size is unavailable)"}
    infra = next((reason for pattern, reason in INFRA_PATTERNS if re.search(pattern, text)), None)
    lines = text.splitlines()
    if args.get("grep"):
        pattern = re.compile(args["grep"], re.I)
        ctx_n = _int(args, "context", 2, 0, 20)
        keep = sorted({j for i, line in enumerate(lines) if pattern.search(line)
                       for j in range(max(0, i - ctx_n), min(len(lines), i + ctx_n + 1))})
        picked, prev = [], None
        for j in keep:
            if prev is not None and j != prev + 1:
                picked.append("--")
            picked.append(lines[j])
            prev = j
        body, note = picked[:MAX_LOG_LINES], f"lines matching {args['grep']!r} in the last {kb} KB"
    else:
        body, note = lines[-MAX_LOG_LINES:], f"last {min(len(lines), MAX_LOG_LINES)} lines"
    return {"job": job, "number": number, "url": f"{CI_ROS2}/job/{job}/{number}/",
            "infra_signature": infra, "failed_packages": breadcrumb(text) or None,
            "showing": note, "truncated": len(body) == MAX_LOG_LINES, "log": "\n".join(body)}


def _schema(props=None, required=()):
    return {"type": "object", "properties": props or {}, "required": list(required),
            "additionalProperties": False}


DAYS = {"type": "integer", "description": "How many days back to look"}
TOOLS = {
    "health_summary": (health_summary, "Current alerts across ci.ros2.org, build.ros2.org, packages, "
                       "rosdistro and the collectors themselves. The place to start.", _schema()),
    "nightly_status": (nightly_status, "Nightly build results per job (ci.ros2.org nightlies and the "
                       "build.ros2.org Rci/Lci/Jci/Hci views) with recent history, failing test counts "
                       "and whether a failure was infrastructure.", _schema({
                           "server": {"type": "string", "enum": ["ci.ros2.org", "build.ros2.org"]},
                           "group": {"type": "string", "description": "nightly, Rci, Lci, Jci or Hci"},
                           "days": DAYS,
                           "failing_only": {"type": "boolean", "description": "Only jobs whose last build "
                                            "did not succeed"}})),
    "failing_tests": (failing_tests, "Tests failing in recent ci.ros2.org nightlies, grouped by test, with "
                      "the jobs each fails in and how many builds in a row.", _schema({
                          "days": DAYS, "job": {"type": "string"},
                          "match": {"type": "string", "description": "Regex on class.name, e.g. rclcpp"},
                          "limit": {"type": "integer"}})),
    "package_failures": (package_failures, "Packages not built on build.ros2.org for a distro, per "
                         "platform, with their Jenkins jobs.", _schema({
                             "distro": {"type": "string", "description": "rolling, lyrical, jazzy, humble"},
                             "limit": {"type": "integer"}}, ["distro"])),
    "ci_queue": (ci_queue, "What is queued and running on ci.ros2.org, by PR (15-minute snapshot).",
                 _schema()),
    "rosdistro_queue": (rosdistro_queue, "ros/rosdistro PR queue metrics: open, unreviewed, merges per "
                        "week, ages, days since the last merge.", _schema()),
    "release_status": (release_status, "Repos in ros2.repos with commits since their last release tag on "
                       "a distro branch.", _schema({
                           "distro": {"type": "string"},
                           "min_commits": {"type": "integer", "description": "Default 1"}}, ["distro"])),
    "build_log": (build_log, "Read the end of a ci.ros2.org build console, or grep it, and say whether it "
                  "matches a known infrastructure failure and which packages failed.", _schema({
                      "url": {"type": "string", "description": "A ci.ros2.org build URL"},
                      "tail_kb": {"type": "integer", "description": f"KB from the end to read, max {MAX_LOG_KB}"},
                      "grep": {"type": "string", "description": "Regex; returns matching lines with context"},
                      "context": {"type": "integer"}}, ["url"])),
}


class Context:
    def __init__(self, store, thresholds=None, now=None, jenkins_client=None):
        self.store, self.thresholds = store, thresholds or Thresholds()
        self.now = now if now is not None else time.time()
        self._jenkins = jenkins_client

    def jenkins(self):
        if self._jenkins is None:
            self._jenkins = jenkins.Jenkins(CI_ROS2, "JENKINS_CI_USER", "JENKINS_CI_TOKEN")
        return self._jenkins


def _error(id_, code, message):
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def call_tool(ctx, name, args):
    if name not in TOOLS:
        return {"content": [{"type": "text", "text": f"unknown tool {name}"}], "isError": True}
    try:
        result = TOOLS[name][0](ctx, args or {})
    except (ValueError, re.error) as e:
        return {"content": [{"type": "text", "text": str(e)}], "isError": True}
    except Exception as e:  # report, don't drop the connection
        traceback.print_exc()
        return {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}
    return {"content": [{"type": "text", "text": json.dumps(result, separators=(",", ":"))}]}


def handle(message, make_context):
    """One JSON-RPC message in, one response out (None for notifications)."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or "method" not in message:
        return _error(message.get("id") if isinstance(message, dict) else None, -32600, "invalid request")
    id_, method, params = message.get("id"), message["method"], message.get("params") or {}
    if "id" not in message:
        return None
    if method == "initialize":
        asked = params.get("protocolVersion")
        return {"jsonrpc": "2.0", "id": id_, "result": {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO, "instructions": INSTRUCTIONS}}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": id_, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": id_, "result": {"tools": [
            {"name": n, "description": d, "inputSchema": s,
             "annotations": {"readOnlyHint": True, "openWorldHint": n == "build_log"}}
            for n, (_, d, s) in TOOLS.items()]}}
    if method == "tools/call":
        return {"jsonrpc": "2.0", "id": id_,
                "result": call_tool(make_context(), params.get("name"), params.get("arguments"))}
    return _error(id_, -32601, f"method not found: {method}")


def handle_body(body: bytes, make_context):
    """(status, response body or None) for a POSTed JSON-RPC message or batch."""
    try:
        payload = json.loads(body)
    except ValueError:
        return 400, json.dumps(_error(None, -32700, "parse error"))
    if isinstance(payload, list):
        out = [r for r in (handle(m, make_context) for m in payload) if r is not None]
        return (200, json.dumps(out)) if out else (202, None)
    response = handle(payload, make_context)
    return (200, json.dumps(response)) if response is not None else (202, None)
