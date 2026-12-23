"""Per-repository state of everything listed in ros2/ros2's ros2.repos, plus extra repos.

`ros2_repos`: open and recently closed issues and PRs of each repo.
`release_status`: per distro, the latest tag on the release branch and the commits since it.

Both record once a day (the first run that finds nothing recent), to keep D1 small.
Set RHD_FORCE=true to record now anyway.
"""

import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

from ..github import graphql
from ..models import Observation

REPOS_URL = "https://raw.githubusercontent.com/ros2/ros2/{}/ros2.repos"
MIN_INTERVAL_S = 20 * 3600

STATE_QUERY = """
query($owner: String!, $name: String!, $prClosed: String!, $issueClosed: String!) {
  repository(owner: $owner, name: $name) {
    openPrs: pullRequests(states: OPEN) { totalCount }
    openIssues: issues(states: OPEN) { totalCount }
  }
  prClosed: search(query: $prClosed, type: ISSUE) { issueCount }
  issueClosed: search(query: $issueClosed, type: ISSUE) { issueCount }
}"""

TAG_QUERY = """
query($owner: String!, $name: String!, $branch: String!, $count: Int!) {
  repository(owner: $owner, name: $name) {
    refs(refPrefix: "refs/tags/", first: $count, orderBy: {field: TAG_COMMIT_DATE, direction: DESC}) {
      nodes {
        name
        target { ... on Commit { committedDate } ... on Tag { target { ... on Commit { committedDate } } } }
        compare(headRef: $branch) { status aheadBy }
      }
    }
  }
}"""


def fetch(url: str) -> str:
    with urllib.request.urlopen(url, timeout=60) as resp:
        return resp.read().decode()


def parse_repos(text: str) -> list[tuple[str, str]]:
    """-> [("owner/name", branch)] for the GitHub entries of a .repos file."""
    return re.findall(r"url: https://github\.com/([\w.\-]+/[\w.\-]+?)(?:\.git)?\s*\n\s*version: (\S+)", text)


def pick_tag(nodes: list[dict], branch: str) -> dict | None:
    """The newest of `nodes` (newest first) that is the latest release of `branch`, or None."""
    series = re.fullmatch(r"(\d+\.\d+)\.x", branch)
    if series:
        # eProsima tags a release commit that is never merged back (Fast-DDS v3.6.3 is one
        # commit off 3.6.x), so match these by version. aheadBy then counts from the fork point.
        release = re.compile(rf"v?{re.escape(series[1])}(\.\d+)+")
        tag = next((t for t in nodes if t["compare"] and release.fullmatch(t["name"])), None)
        if tag:
            return tag
    # Otherwise a tag belongs to this branch when the branch is at or ahead of it.
    return next((t for t in nodes
                 if t["compare"] and t["compare"]["status"] in ("AHEAD", "IDENTICAL")), None)


class _Daily:
    source: str
    labels: dict = {}
    extra: tuple = ()
    store = None
    interval_s = MIN_INTERVAL_S

    def bind(self, store):
        self.store = store

    def _recent(self) -> bool:
        if self.store is None or os.environ.get("RHD_FORCE") == "true":
            return False
        sql = "SELECT 1 FROM observation WHERE source = ? AND ts >= ?"
        params = [self.source, int(time.time()) - self.interval_s]
        for key, value in self.labels.items():
            sql += f" AND json_extract(labels, '$.{key}') = ?"
            params.append(value)
        return bool(self.store.query(sql + " LIMIT 1", params))

    def collect(self) -> list[Observation]:
        if self._recent():
            return []
        return self._each_repo()

    def _each_repo(self) -> list:
        repos = parse_repos(self.page_fetch(REPOS_URL.format(self.ref)))
        if not repos:
            raise RuntimeError(f"no repositories found in ros2.repos at {self.ref}")
        repos += [(slug, self.ref) for slug in self.extra if slug not in dict(repos)]
        out, errors = [], []
        for slug, branch in repos:
            try:
                out += self.one(slug, branch)
            except Exception as e:  # one renamed or private repo must not lose the rest
                errors.append(f"{slug}: {e}")
        for err in errors:
            print(f"{self.name}: skipped {err}", file=sys.stderr)
        if len(errors) == len(repos):
            raise RuntimeError(f"every repository failed, first: {errors[0]}")
        return out


class Ros2ReposCollector(_Daily):
    source = "ros2_repos"

    def __init__(self, ref: str = "rolling", extra: tuple = (), page_fetch=fetch):
        # extra: repos that are not in ros2.repos but are ROS 2 work, e.g. ros2/ros2 and ros2/ros2_documentation
        self.name, self.ref, self.page_fetch, self.extra = "ros2_repos", ref, page_fetch, tuple(extra)

    def one(self, slug, branch):
        owner, name = slug.split("/")
        since = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
        data = graphql(STATE_QUERY, {
            "owner": owner, "name": name,
            "prClosed": f"repo:{slug} is:pr is:closed closed:>={since}",  # merged or not
            "issueClosed": f"repo:{slug} is:issue is:closed closed:>={since}",
        })
        values = {
            "open_prs": data["repository"]["openPrs"]["totalCount"],
            "open_issues": data["repository"]["openIssues"]["totalCount"],
            "prs_closed_7d": data["prClosed"]["issueCount"],
            "issues_closed_7d": data["issueClosed"]["issueCount"],
        }
        return [Observation(self.source, m, v, {"repo": slug}) for m, v in values.items()]


class ReleaseStatusCollector(_Daily):
    source = "release_status"

    def __init__(self, distro: str, page_fetch=fetch):
        self.name, self.ref, self.page_fetch = f"release_status:{distro}", distro, page_fetch
        self.labels = {"distro": distro}

    def one(self, slug, branch):
        owner, name = slug.split("/")
        # Newest first. Comparing is slow, so look further back only when the newest tags are
        # all elsewhere.
        for count in (20, 100):
            data = graphql(TAG_QUERY, {"owner": owner, "name": name, "branch": branch, "count": count})
            tag = pick_tag(data["repository"]["refs"]["nodes"], branch)
            if tag:
                break
        if tag:
            target = tag["target"]
            date = target.get("committedDate") or target["target"]["committedDate"]
            age = datetime.now(timezone.utc) - datetime.fromisoformat(date.replace("Z", "+00:00"))
            labels = {**self.labels, "repo": slug, "tag": tag["name"], "branch": branch}
            return [Observation(self.source, "commits_since_release", tag["compare"]["aheadBy"], labels),
                    Observation(self.source, "days_since_release", age.days, labels)]
        return [Observation(self.source, "commits_since_release", -1,  # no tag found on the branch
                            {**self.labels, "repo": slug, "tag": "", "branch": branch})]
