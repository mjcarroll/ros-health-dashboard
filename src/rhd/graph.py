"""Build a self-contained WebGL page of the released-package dependency graph of ROS distros.

    python -m rhd.graph --out site/graph/index.html

Needs numpy and pyyaml (the `graph` extra); the rest of the dashboard does not.
"""
import argparse
import gzip
import html
import json
import os
import re
import time
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import datetime
from pathlib import Path

import numpy as np
import yaml

# Dependency type bits; one edge can carry several. <doc_depend> is ignored.
BUILD, TOOL, EXEC, TEST = 1, 2, 4, 8
DEP_TAGS = {"depend": BUILD | EXEC, "build_depend": BUILD, "build_export_depend": BUILD,
            "buildtool_depend": TOOL, "buildtool_export_depend": TOOL,
            "exec_depend": EXEC, "run_depend": EXEC, "test_depend": TEST}
OK, STALE, ROOT, BLOCKED = range(4)
# source organisation -> project name; unlisted organisations keep their own name
PROJECTS = {
    **dict.fromkeys(["ros2", "ros", "ament", "osrf", "eprosima", "eclipse-cyclonedds",
                     "eclipse-iceoryx"], "ROS core"),
    **dict.fromkeys(["mrpt", "mrpt-ros-pkg", "molaorg"], "MRPT / MOLA"),
    **dict.fromkeys(["autowarefoundation", "tier4"], "Autoware"),
    **dict.fromkeys(["gazebosim", "gazebo-release"], "Gazebo"),
    "ros-navigation": "Nav2", "ros-planning": "ros-planning", "picknikrobotics": "PickNik",
    "ros-controls": "ros2_control", "open-rmf": "Open-RMF", "ros-drivers": "Drivers",
    "ros-perception": "Perception", "ros-visualization": "RViz & rqt", "ros-tooling": "ROS tooling",
    "robotis-git": "ROBOTIS", "swri-robotics": "SwRI", "ros-sports": "ros-sports",
    "pal-robotics": "PAL Robotics", "ros-industrial": "ROS-Industrial",
    "easynavigation": "EasyNavigation", "jsk-ros-pkg": "JSK", "cyberbotics": "Webots",
}


def get(url):
    with urllib.request.urlopen(url, timeout=120) as r:
        return r.read()


def load_packages(distro):
    raw = gzip.decompress(get(f"http://repo.ros2.org/rosdistro_cache/{distro}-cache.yaml.gz"))
    cache = yaml.load(raw, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
    repo_of, project, info = {}, {}, {}
    for repo, v in cache["distribution_file"][0]["repositories"].items():
        rel = v.get("release") or {}
        if "version" in rel:
            source = v.get("source") or v.get("doc") or {}
            packages = rel.get("packages", [repo])
            tag = rel.get("tags", {}).get("release", "")
            info[repo] = {
                "url": source.get("url", ""),
                "version": rel["version"],
                "release_url": rel.get("url", ""),
                "release_tag": tag.replace("{package}", packages[0]).replace("{version}", rel["version"]),
            }
            for p in packages:
                repo_of[p] = repo
                project[p] = project_of(repo, v)
    deps, maintainers = {}, {}
    for name, xml in cache["release_package_xmls"].items():
        if name in repo_of:
            root = ET.fromstring(xml.encode())
            maintainers[name] = [((e.text or "").strip(), e.get("email", "").strip())
                                 for e in root.findall("maintainer")]
            found = deps[name] = {}
            for e in root:
                if e.tag in DEP_TAGS and e.text:
                    key = e.text.strip()
                    found[key] = found.get(key, 0) | DEP_TAGS[e.tag]
    return {n: (repo_of[n], d, project[n], {**info[repo_of[n]], "maintainers": maintainers[n]})
            for n, d in deps.items()}


def release_dates(repos, token=None, batch=50):
    """repo -> unix time its released version was first imported into the release repository.

    That is the date of bloom's `upstream/<version>` tag. The `release/...` tag is only a
    fallback: it moves on every rebloom, such as an OS migration. Needs GITHUB_TOKEN;
    without one (or for release repositories outside GitHub) there is no date."""
    token = token or os.environ.get("GITHUB_TOKEN")
    if not token:
        print("  no GITHUB_TOKEN: release dates omitted")
        return {}
    target = "target{... on Commit{committedDate} ... on Tag{tagger{date}}}"
    wanted = []
    for repo, info in sorted(repos.items()):
        m = re.match(r"https://github\.com/([^/]+)/([^/]+?)(?:\.git)?/?$", info["release_url"])
        if m:
            upstream = "refs/tags/upstream/" + info["version"].rsplit("-", 1)[0]
            wanted.append((repo, *m.groups(), upstream, "refs/tags/" + info["release_tag"]))
    dates = {}
    for start in range(0, len(wanted), batch):
        chunk = wanted[start:start + batch]
        query = "".join(
            f"r{i}: repository(owner:{json.dumps(owner)}, name:{json.dumps(name)}) {{"
            f"u: ref(qualifiedName:{json.dumps(up)}) {{{target}}} "
            f"r: ref(qualifiedName:{json.dumps(rel)}) {{{target}}} }} "
            for i, (_, owner, name, up, rel) in enumerate(chunk))
        request = urllib.request.Request(
            "https://api.github.com/graphql", json.dumps({"query": f"{{{query}}}"}).encode(),
            {"Authorization": f"bearer {token}", "User-Agent": "ros-health-dashboard"})
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                data = json.load(response).get("data") or {}
        except OSError as error:  # dates are optional; the graph is still useful without them
            print(f"  release dates: {error}")
            continue
        for i, (repo, *_) in enumerate(chunk):
            found = data.get(f"r{i}") or {}
            ref = found.get("u") or found.get("r")
            if ref:
                t = ref["target"]
                stamp = t.get("committedDate") or (t.get("tagger") or {}).get("date")
                if stamp:
                    dates[repo] = int(datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp())
    return dates


def load_status(distro):
    """package -> repo cell letters ([building, testing, main]) for the Ubuntu amd64 column."""
    page = get(f"https://repo.ros2.org/status_page/ros_{distro}_default.html").decode()
    heads = re.findall(r'<th><div title="([^"]*)">', page)
    col = next(i for i, t in enumerate(heads) if "amd64" in t)
    meta = page[:page.index("<tbody")].count('<th class="sortable">')
    out = {}
    for row in re.findall(r"<tr><td>.*?</tr>", page, re.S):
        tds = re.findall(r"<td\b.*?</td>", row, re.S)
        if len(tds) != meta + len(heads):
            continue
        name = html.unescape(re.search(r">([^<]+)</a>", tds[0]).group(1))
        out[name] = re.findall(r'<a class="([a-z]*)"', tds[meta + col])
    return out


def closure(adj):
    """Transitive reachability count per node (iterative DFS, tolerant of cycles)."""
    counts = []
    for start in range(len(adj)):
        seen, stack = {start}, [start]
        while stack:
            for j in adj[stack.pop()]:
                if j not in seen:
                    seen.add(j)
                    stack.append(j)
        counts.append(len(seen) - 1)
    return counts


def project_of(repo, entry):
    """Human-readable project name for a repository, from its source organisation."""
    url = (entry.get("source") or entry.get("doc") or {}).get("url", "")
    m = re.search(r"(?:github\.com|gitlab\.[^/]+|bitbucket\.org)[/:]([^/]+)/", url)
    org = m.group(1).lower() if m else ""
    if repo.startswith(("moveit", "geometric_shapes", "srdfdom")) or org == "moveit":
        return "MoveIt"
    if repo.startswith("navigation") and org in ("ros-planning", "ros-navigation"):
        return "Nav2"
    if repo == "rviz":
        return "RViz & rqt"
    return PROJECTS.get(org, org or "Other")


def group_layout(groups, down, edges, min_size=12):
    """One bubble per project, most depended-on packages in the middle. Bubbles that share
    many dependencies are pulled together. -> (positions, circles, group index per package)"""
    sizes = Counter(groups)
    groups = [g if sizes[g] >= min_size else "Other" for g in groups]
    sizes = Counter(groups)
    titles = sorted(sizes, key=lambda g: (g != "ROS core", g == "Other", -sizes[g], g))
    gid = [titles.index(g) for g in groups]
    k = len(titles)
    radius = np.array([np.sqrt(sizes[g]) + 1.2 for g in titles])

    weight = np.zeros((k, k))
    for i, j in edges:
        if gid[i] != gid[j]:
            weight[gid[i], gid[j]] += 1
            weight[gid[j], gid[i]] += 1
    n_in = np.array([sizes[g] for g in titles], float)
    weight /= np.sqrt(np.outer(n_in, n_in))
    weight /= weight.sum(1, keepdims=True) + 1e-9

    # Greedy packing: ROS core in the middle, then largest first, each at the free spot that is
    # closest to the middle and to the already placed bubbles it shares dependencies with.
    rr, aa = np.meshgrid(np.arange(0, radius.sum() * 1.2, 0.8), np.linspace(0, 2 * np.pi, 240, False))
    spots = np.c_[(rr * np.cos(aa)).ravel(), (rr * np.sin(aa) * 0.8).ravel()]  # wider than tall
    centre = np.zeros((k, 2))
    for g in range(1, k):
        dist = np.linalg.norm(spots[:, None, :] - centre[None, :g, :], axis=2)
        free = (dist >= radius[:g] + radius[g] + 3.0).all(axis=1)
        cost = np.linalg.norm(spots * (1, 1.25), axis=1) + 0.35 * (dist @ weight[g, :g])
        centre[g] = spots[np.where(free, cost, np.inf).argmin()]

    pos = np.zeros((len(groups), 2))
    for g in range(k):
        members = sorted((i for i in range(len(groups)) if gid[i] == g), key=lambda i: -down[i])
        for rank, i in enumerate(members):
            r, a = np.sqrt(rank + 0.5), rank * 2.39996
            pos[i] = centre[g] + (r * np.cos(a), r * np.sin(a))

    lo, hi = (centre - radius[:, None]).min(0), (centre + radius[:, None]).max(0)
    mid, scale = (lo + hi) / 2, 1000 / (np.abs(hi - lo).max() / 2)
    circles = [{"name": t, "count": sizes[t], "x": round(float(x), 1), "y": round(float(y), 1),
                "r": round(float(r), 1)}
               for t, (x, y), r in zip(titles, (centre - mid) * scale, radius * scale)]
    return np.round((pos - mid) * scale, 1), circles, gid


def layered_layout(n, out):
    """x = longest dependency chain below the package, y = ordered by neighbours' y."""
    depth = [None] * n

    def visit(i, stack):
        if depth[i] is None:
            stack.add(i)
            depth[i] = 1 + max((visit(j, stack) for j in out[i] if j not in stack), default=-1)
            stack.discard(i)
        return depth[i]

    for i in range(n):
        visit(i, set())
    layers = {}
    for i, d in enumerate(depth):
        layers.setdefault(d, []).append(i)
    y = np.zeros(n)
    pos = np.zeros((n, 2))
    for d in sorted(layers):
        members = sorted(layers[d], key=lambda i: np.mean([y[j] for j in out[i]]) if out[i] else 0)
        # wide layers are spread over several sub-columns
        cols = max(1, int(np.ceil(len(members) / 90)))
        rows = int(np.ceil(len(members) / cols))
        for k, i in enumerate(members):
            y[i] = (k // cols + 0.5) / rows - 0.5
            pos[i] = (d * 10 + (k % cols) * 1.1, y[i] * min(190, rows * 2.8))
    return pos


def normalise(pos):
    pos = pos - (pos.max(0) + pos.min(0)) / 2
    return np.round(pos / np.abs(pos).max() * 1000, 1)


def build_distro(distro):
    pkgs = load_packages(distro)
    status = load_status(distro)
    names = sorted(pkgs)
    idx = {p: i for i, p in enumerate(names)}
    typed = sorted((idx[p], idx[d], mask) for p in names for d, mask in pkgs[p][1].items()
                   if d in idx and d != p)
    # Test dependencies are shown on request but do not affect layout, size or build state.
    edges = [(i, j) for i, j, mask in typed if mask & ~TEST]
    out = [[] for _ in names]
    rin = [[] for _ in names]
    for i, j in edges:
        out[i].append(j)
        rin[j].append(i)

    def built(p):
        cells = status.get(p, [])
        if any(c in ("e", "h") for c in cells):
            return OK
        return STALE if "l" in cells else None

    state = [built(p) for p in names]
    unbuilt = {i for i, s in enumerate(state) if s is None}
    for i in unbuilt:
        state[i] = BLOCKED if any(j in unbuilt for j in out[i]) else ROOT
    blocks = [0] * len(names)
    for i in unbuilt:
        if state[i] == ROOT:
            seen, stack = {i}, [i]
            while stack:
                for j in rin[stack.pop()]:
                    if j in unbuilt and j not in seen:
                        seen.add(j)
                        stack.append(j)
            blocks[i] = len(seen) - 1

    down = closure(rin)
    grouped, circles, group = group_layout([pkgs[p][2] for p in names], down, edges)
    layers = normalise(layered_layout(len(names), out))
    print(f"{distro}: {len(names)} packages, {len(typed)} edges "
          f"(build/tool/exec/test={[sum(1 for e in typed if e[2] & b) for b in (1, 2, 4, 8)]}), "
          f"states ok/stale/root/blocked={[state.count(s) for s in range(4)]}")
    top = sorted(range(len(names)), key=lambda i: -blocks[i])[:5]
    print("  top blockers:", [(names[i], blocks[i]) for i in top])
    repos = {pkgs[p][0]: pkgs[p][3] for p in names}
    dates = release_dates(repos)
    print(f"  release dates for {len(dates)}/{len(repos)} repositories")
    people = sorted({m for p in names for m in pkgs[p][3]["maintainers"]})
    person = {m: i for i, m in enumerate(people)}
    return {
        "people": people,
        "maintainers": [[person[m] for m in pkgs[p][3]["maintainers"]] for p in names],
        # repository -> [source url, released version, unix time of that version or null]
        "repoInfo": {r: [i["url"], i["version"], dates.get(r)] for r, i in repos.items()},
        "generated": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime()),
        "names": names,
        "repos": [pkgs[p][0] for p in names],
        "state": state,
        "down": down,
        "groups": circles,
        "group": group,
        "blocks": blocks,
        "edges": [v for e in typed for v in e],
        "force": grouped.ravel().tolist(),
        "layers": layers.ravel().tolist(),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--distros", nargs="+", default=["rolling", "lyrical"])
    ap.add_argument("--out", default="site/graph/index.html")
    args = ap.parse_args()

    data = {d: build_distro(d) for d in args.distros}
    template = Path(__file__).with_name("graph.html").read_text()
    blob = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(template.replace("/*DATA*/null", blob))


if __name__ == "__main__":
    main()
