"""Who is working on what: the pull requests of every repo in ros2.repos that changed recently.

Stores one snapshot (replaced each run) of the PRs updated in the last WINDOW_DAYS days, with their
author, state and who reviewed them when. The page ranks people from it and lists their open PRs.
Bots, and logins listed in `exclude`, are dropped as authors and as reviewers. Runs every few hours, not on every collection.
"""

import json
import time
from datetime import datetime, timedelta, timezone

from ..github import graphql
from ..models import Observation, QueueSnapshot
from .ros2_repos import _Daily, fetch

WINDOW_DAYS = 30
TITLE_CHARS = 120

SEARCH = """
query($q: String!, $after: String) {
  search(query: $q, type: ISSUE, first: 50, after: $after) {
    pageInfo { hasNextPage endCursor }
    nodes {
      ... on PullRequest {
        number title isDraft state createdAt mergedAt
        author { __typename login }
        reviews(first: 50) { nodes { author { __typename login } submittedAt } }
      }
    }
  }
}"""


def _ts(iso: str | None) -> int | None:
    return int(datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()) if iso else None


def _person(actor: dict | None) -> str | None:
    """A human's login; None for bots, ghosts (deleted accounts) and missing authors."""
    if not actor or actor.get("__typename") == "Bot" or actor["login"].endswith("[bot]"):
        return None
    return actor["login"]


def compact(repo: str, node: dict, since: int, exclude: frozenset = frozenset()) -> dict | None:
    """One PR as stored: repo, number, author, state, {reviewer: last review in the window}, when it
    merged, and for open PRs title, draft and created. Reviews by the author (thread replies) do not
    count; a closed, unmerged PR is kept only for its reviews."""
    if "number" not in node:  # the search matched something that is not a PR
        return None
    person = lambda actor: None if (who := _person(actor)) in exclude else who
    author = person(node.get("author"))
    reviewers: dict[str, int] = {}
    for review in (node.get("reviews") or {}).get("nodes") or []:
        who, at = person(review.get("author")), _ts(review.get("submittedAt"))
        if who and at and at >= since and who != author:
            reviewers[who] = max(at, reviewers.get(who, 0))
    state = "merged" if node["mergedAt"] else node["state"].lower()
    if not reviewers and (not author or state == "closed"):
        return None
    pr = {"r": repo, "n": node["number"], "a": author, "s": state, "v": reviewers}
    if state == "merged":
        pr["m"] = _ts(node["mergedAt"])
    elif state == "open":  # only open PRs are listed one by one, so only they keep their title
        pr.update(t=node["title"][:TITLE_CHARS], d=bool(node.get("isDraft")), c=_ts(node["createdAt"]))
    return pr


class ContributionsCollector(_Daily):
    source = "contributions"
    interval_s = 6 * 3600

    def __init__(self, ref: str = "rolling", exclude=(), page_fetch=fetch, clock=time.time):
        """exclude: logins to leave out, as authors and as reviewers (accounts that are not people)."""
        self.name, self.ref, self.page_fetch, self.clock = "contributions", ref, page_fetch, clock
        self.exclude = frozenset(exclude)

    def one(self, slug, branch):
        since = int(self.clock()) - WINDOW_DAYS * 86400
        day = (datetime.fromtimestamp(since, timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
        out, after = [], None
        while True:
            data = graphql(SEARCH, {"q": f"repo:{slug} is:pr updated:>={day}", "after": after})["search"]
            out += [pr for node in data["nodes"] if (pr := compact(slug, node, since, self.exclude))]
            if not data["pageInfo"]["hasNextPage"]:
                return out
            after = data["pageInfo"]["endCursor"]

    def collect(self):
        if self._recent():
            return []
        prs = self._each_repo()
        snapshot = {"since": int(self.clock()) - WINDOW_DAYS * 86400, "prs": prs}
        return [QueueSnapshot(self.source, json.dumps(snapshot, separators=(",", ":"))),
                Observation(self.source, "prs", len(prs)),
                Observation(self.source, "people", len({p["a"] for p in prs if p["a"]}
                                                       | {who for p in prs for who in p["v"]}))]
