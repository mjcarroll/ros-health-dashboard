"""What is queued and running on ci.ros2.org right now: which PRs, on which platforms, and when
each is likely to finish, plus the results of the platforms that have already finished.

Builds started by the same ci_launcher run form one request. Its PRs come from the description of
the .repos gist (written by ros-ci-for-pr), or else from a search for the branch under test, or else
from the gist entries that differ from the distro's ros2.repos. Who started it is the user recorded
on the ci_launcher build (or on the build itself, if it was started directly).
"""

import heapq
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from ..github import rest
from ..jenkins import Jenkins
from ..models import Observation, QueueSnapshot

ACTIONS = "actions[causes[userId,upstreamProject,upstreamBuild],parameters[name,value]]"
QUEUE_PATH = f"/queue/api/json?tree=items[id,why,inQueueSince,task[name],{ACTIONS}]"
COMPUTER_PATH = ("/computer/api/json?tree=computer[displayName,offline,assignedLabels[name],"
                 f"executors[currentExecutable[url,timestamp,estimatedDuration,{ACTIONS}]]]")
# "owner/repo#12" or "https://github.com/owner/repo/pull/12"
PR_REF = re.compile(r"(?:github\.com/)?\b([\w.-]+/[\w.-]+?)(?:#|/pull/)(\d+)")
GIST = re.compile(r"gist(?:\.githubusercontent|\.github)\.com/[^/]+/([0-9a-f]+)")
PACKAGES = re.compile(r"--packages-(select|up-to|above-and-dependencies|above)\s+((?:(?!-)[\w-]+\s*)+)")
SHARED_BRANCHES = {"", "master", "main", "rolling", "lyrical", "kilted", "jazzy", "humble"}
# The jobs ci_launcher starts; searched for the finished builds of requests still in progress.
PLATFORM_JOBS = ("ci_linux", "ci_linux-aarch64", "ci_linux-rhel", "ci_windows")
RECENT_BUILDS = 60
# A gist that differs from ros2.repos in more places than this is stale, not a statement of intent.
MAX_CHANGED = 6
# A build running past its estimate is assumed to need at least this much longer.
MIN_REMAINING_S = 300


def fetch_text(url: str) -> str:
    with urllib.request.urlopen(url, timeout=30) as response:
        return response.read().decode()


def parse_repos(text: str) -> dict[str, tuple[str, str]]:
    """{name: (url, version)} from a .repos file."""
    entries: dict[str, dict] = {}
    name = None
    for line in text.splitlines():
        if re.match(r"  \S.*:\s*$", line):
            name = line.strip()[:-1]
            entries[name] = {}
        elif name and (m := re.match(r"    (url|version):\s*(\S+)", line)):
            entries[name][m[1]] = m[2].strip("'\"")
    return {n: (e.get("url", ""), e.get("version", "")) for n, e in entries.items()}


def packages(params: dict) -> str:
    for key in ("CI_TEST_ARGS", "CI_BUILD_ARGS"):
        if m := PACKAGES.search(params.get(key) or ""):
            names = m[2].split()
            more = f" +{len(names) - 4}" if len(names) > 4 else ""
            return f"{m[1]} {' '.join(names[:4])}{more}"
    return "all packages"


def parameters(actions) -> dict[str, str]:
    return {p["name"]: str(p.get("value") or "") for a in actions or [] for p in a.get("parameters") or []}


def launcher_of(actions) -> int | None:
    for a in actions or []:
        for c in a.get("causes") or []:
            if str(c.get("upstreamProject", "")).endswith("ci_launcher"):
                return c["upstreamBuild"]
    return None


def user_of(actions) -> str | None:
    return next((c["userId"] for a in actions or [] for c in a.get("causes") or [] if c.get("userId")), None)


def estimate(pools: dict[str, list[float]], waiting: list[dict]) -> None:
    """Set eta_s on each waiting job by handing them out, oldest first, to whichever executor in
    their pool frees up next. `pools` maps a pool to seconds until each of its executors is free."""
    free = {name: sorted(times) for name, times in pools.items()}
    for job in sorted(waiting, key=lambda j: -j["seconds"]):
        slots = free.get(job["pool"])
        duration = job.pop("duration_s", None)
        if not slots or not duration:
            job["eta_s"] = None
            # Later jobs in this pool cannot be placed without knowing how long this one takes.
            free.pop(job["pool"], None)
            continue
        done = heapq.heappop(slots) + duration
        heapq.heappush(slots, done)
        job["eta_s"] = round(done)


class CiQueueCollector:
    def __init__(self, base_url="https://ci.ros2.org", user_env="JENKINS_CI_USER",
                 token_env="JENKINS_CI_TOKEN", client=None, github=rest, fetch=fetch_text,
                 clock=time.time):
        self.name = "ci_queue"
        self.base_url = base_url.rstrip("/")
        self.user_env, self.token_env = user_env, token_env
        self._client = client
        self.github, self.fetch, self.clock = github, fetch, clock
        self._cache: dict = {}

    @property
    def client(self):
        if self._client is None:
            self._client = Jenkins(self.base_url, self.user_env, self.token_env)
        return self._client

    def _cached(self, key, function, default):
        """A failed lookup leaves a build unattributed; it must not fail the whole snapshot."""
        if key not in self._cache:
            try:
                self._cache[key] = function()
            except (urllib.error.URLError, TimeoutError, ValueError, KeyError) as e:
                print(f"ci_queue: lookup {key} failed: {e}")
                self._cache[key] = default
        return self._cache[key]

    def _search(self, query):
        items = self.github(f"/search/issues?q={urllib.parse.quote(query)}&per_page=10")["items"]
        return [(i["repository_url"].split("/repos/")[1], int(i["number"])) for i in items]

    def _gist_prs(self, url):
        if not (m := GIST.search(url or "")):
            return []
        return self._cached(("gist", m[1]), lambda: [
            (repo, int(n)) for repo, n in PR_REF.findall(self.github(f"/gists/{m[1]}").get("description") or "")
        ], [])

    def _changed_entries(self, url, distro):
        """(prs, ["owner/repo@branch"]) for gist entries that differ from the distro's ros2.repos."""
        if not GIST.search(url or ""):
            return [], []
        base_url = f"https://raw.githubusercontent.com/ros2/ros2/{distro or 'rolling'}/ros2.repos"
        theirs = self._cached(("repos", url), lambda: parse_repos(self.fetch(url)), {})
        base = self._cached(("repos", base_url), lambda: parse_repos(self.fetch(base_url)), {})
        if not base:
            return [], []
        changed = [(n, v) for n, v in theirs.items() if base.get(n) != v]
        if len(changed) > MAX_CHANGED:
            return [], []
        prs, branches = [], []
        for name, (_, version) in changed:
            found = [] if version in SHARED_BRANCHES else self._cached(
                ("head", name, version), lambda: self._search(f"is:pr is:open repo:{name} head:{version}"), [])
            prs += found
            if not found:
                branches.append(f"{name}@{version}")
        return prs, branches

    def _pr(self, repo, number):
        def lookup():
            issue = self.github(f"/repos/{repo}/issues/{number}")
            merged = (issue.get("pull_request") or {}).get("merged_at")
            return {"title": issue["title"][:200], "author": issue["user"]["login"],
                    "state": "merged" if merged else issue["state"]}
        info = self._cached(("pr", repo, number), lookup, {"title": "", "author": "", "state": "unknown"})
        return {"repo": repo, "number": number, **info}

    def _request(self, params):
        branch, distro = params.get("CI_BRANCH_TO_TEST", ""), params.get("CI_ROS_DISTRO", "")
        prs = (self._gist_prs(params.get("CI_ROS2_REPOS_URL"))
               + self._gist_prs(params.get("CI_ROS2_SUPPLEMENTAL_REPOS_URL")))
        branches = []
        if not prs and branch not in SHARED_BRANCHES:
            prs = self._cached(("branch", branch), lambda: self._search(f"is:pr is:open head:{branch}"), [])
        if not prs:
            prs, branches = self._changed_entries(params.get("CI_ROS2_REPOS_URL"), distro)
        if not prs and not branches and branch:
            branches = [branch]
        return {"distro": distro, "packages": packages(params),
                "prs": [self._pr(r, n) for r, n in dict.fromkeys(prs)], "branches": branches, "jobs": []}

    def _started_by(self, launcher, actions):
        if user := user_of(actions):
            return user
        if not launcher:
            return ""

        def lookup():
            data = self.client.json(f"/job/ci_launcher/{launcher}/api/json?tree=actions[causes[userId]]") or {}
            return user_of(data.get("actions")) or ""
        return self._cached(("launcher", launcher), lookup, "")

    def _add_finished(self, requests):
        """Fill in the platforms of each request that are no longer queued or running."""
        by_launcher = {r["launcher"]: r for r in requests if r["launcher"]}
        if not by_launcher:
            return
        for name in PLATFORM_JOBS:
            data = self.client.json(
                f"/job/{name}/api/json?tree=builds[number,result,duration,"
                f"actions[causes[upstreamProject,upstreamBuild]]]{{0,{RECENT_BUILDS}}}") or {}
            # Newest first, so a rebuild wins over the run it replaced.
            for build in data.get("builds", []):
                request = by_launcher.get(launcher_of(build.get("actions")))
                if not request or not build.get("result") or any(j["job"] == name for j in request["jobs"]):
                    continue
                request["jobs"].append({
                    "job": name, "state": "done", "result": build["result"],
                    "seconds": round(build.get("duration", 0) / 1000), "eta_s": 0,
                    "url": f"{self.base_url}/job/{name}/{build['number']}/"})

    def _duration(self, job):
        def lookup():
            data = self.client.json(f"/job/{job}/api/json?tree=lastBuild[estimatedDuration]") or {}
            ms = (data.get("lastBuild") or {}).get("estimatedDuration") or 0
            return ms / 1000 if ms > 0 else None
        return self._cached(("duration", job), lookup, None)

    def collect(self):
        queue = self.client.json(QUEUE_PATH)
        computers = self.client.json(COMPUTER_PATH)
        if queue is None or computers is None:
            raise RuntimeError(f"no queue at {self.base_url}")
        now = self.clock()
        items = queue.get("items", [])

        # Pools are the labels that queued jobs say they are waiting for.
        wanted = {}
        for item in items:
            if m := re.search(r"‘(.+?)’", item.get("why") or ""):
                wanted[item["task"]["name"]] = m[1]
        names = set(wanted.values()) | {"linux", "linux_aarch64", "windows-container"}
        pools = {n: {"name": n, "agents": 0, "offline": 0, "busy": 0, "waiting": 0, "oldest_s": 0} for n in names}
        free: dict[str, list[float]] = {n: [] for n in names}

        requests: dict[str, dict] = {}

        def add(job_name, actions, job):
            params = parameters(actions)
            if "CI_BUILD_ARGS" not in params:
                return  # ci_launcher itself and other housekeeping
            launcher = launcher_of(actions)
            key = str(launcher) if launcher else job_name
            if key not in requests:
                requests[key] = {"launcher": launcher, "started_by": self._started_by(launcher, actions),
                                 **self._request(params)}
            requests[key]["jobs"].append({"job": job_name, **job})

        for computer in computers.get("computer", []):
            labels = {label["name"] for label in computer.get("assignedLabels") or []}
            mine = sorted(labels & names)
            offline = computer.get("offline")
            for name in mine:
                pools[name]["offline" if offline else "agents"] += 1
            for executor in computer.get("executors") or []:
                build = executor.get("currentExecutable") or {}
                m = re.search(r"/job/([^/]+)/(\d+)/", build.get("url") or "")
                remaining = 0.0
                if m:
                    elapsed = max(0.0, now - build["timestamp"] / 1000)
                    total = (build.get("estimatedDuration") or 0) / 1000
                    remaining = max(MIN_REMAINING_S, total - elapsed)
                    add(m[1], build.get("actions"), {
                        "state": "running", "seconds": round(elapsed), "eta_s": round(remaining),
                        "url": f"{self.base_url}/job/{m[1]}/{m[2]}/"})
                if not offline:
                    for name in mine:
                        free[name].append(remaining)
                        pools[name]["busy"] += bool(m)

        for item in items:
            name = item["task"]["name"]
            wait = max(0, round(now - item["inQueueSince"] / 1000))
            pool = wanted.get(name)
            if pool:
                pools[pool]["waiting"] += 1
                pools[pool]["oldest_s"] = max(pools[pool]["oldest_s"], wait)
            add(name, item.get("actions"), {
                "state": "waiting", "seconds": wait, "pool": pool, "duration_s": self._duration(name),
                "url": f"{self.base_url}/job/{name}/"})
        waiting = [j for r in requests.values() for j in r["jobs"] if j["state"] == "waiting"]
        estimate(free, waiting)
        for job in waiting:
            job.pop("pool", None)
        self._add_finished(requests.values())

        rows = sorted(pools.values(), key=lambda p: p["name"])
        data = {"pools": rows, "requests": list(requests.values())}
        records: list = [QueueSnapshot(self.name, json.dumps(data, separators=(",", ":")))]
        for p in rows:
            records += [Observation(self.name, metric, p[metric], {"pool": p["name"]})
                        for metric in ("waiting", "busy", "oldest_s")]
        return records
