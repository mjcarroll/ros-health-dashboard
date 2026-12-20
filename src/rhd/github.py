import json
import os
import re
import urllib.error
import urllib.request

API = "https://api.github.com/graphql"


def rest(path: str) -> dict:
    """GET a REST API path. Falls back to an anonymous request if the token is refused, since the
    Actions token cannot read some public resources (gists)."""
    token = os.environ.get("GITHUB_TOKEN")
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    url = "https://api.github.com" + path
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as resp:
            return json.load(resp)
    except urllib.error.HTTPError as e:
        if not token or e.code not in (401, 403, 404):
            raise
    del headers["Authorization"]
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as resp:
        return json.load(resp)


def graphql(query: str, variables: dict, token: str | None = None) -> dict:
    # Read-only by construction: never send a mutation, whatever the token allows.
    if re.match(r"\s*mutation\b", query):
        raise ValueError("refusing a GraphQL mutation: this client only reads")
    token = token or os.environ.get("GITHUB_TOKEN")
    if not token:
        raise RuntimeError("GITHUB_TOKEN is required for the GitHub GraphQL API")
    req = urllib.request.Request(
        API,
        data=json.dumps({"query": query, "variables": variables}).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        body = json.load(resp)
    if "errors" in body:
        raise RuntimeError(f"GraphQL errors: {body['errors']}")
    return body["data"]
