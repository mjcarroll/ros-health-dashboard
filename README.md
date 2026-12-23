# ros-health-dashboard

Top-line health dashboard for the ROS 2 project. It answers "is the project healthy right now?", not "why did this test fail?". Deep dives stay in the local Grafana/Loki stack (`mjcarroll/ros2`, branch `ci-observability`).

## Goals

1. **rosdistro PR queue**: PRs in `ros/rosdistro` should merge at a regular cadence. Track open count, age distribution, merges per day/week, time-to-first-review, time-to-merge, days since last merge.
2. **Nightly build status**: ci.ros2.org and build.ros2.org (Rci, Lci, ...). Per-job pass/fail and test-failure counts over time.
3. **Later**: PRs/issues across all ros2 repos. The design must make this a config + new collector, not a rewrite.

## Architecture

- **Collectors** run in a small Fly.io service (`rhd serve`, `fly.toml`): the CI queue every minute, served live at `/queue`, and everything else hourly. GitHub Actions renders and publishes the page. First-time setup: `deploy/fly-setup.sh <env-file>`; after that, `fly deploy --ha=false`. Each implements `collect() -> list[Observation]` and is enabled in a config file. Adding a data source means adding a collector.
- **MCP endpoint**: `rhd serve` also answers read-only MCP tool calls at `POST /mcp` (streamable HTTP, JSON responses) when the `MCP_TOKEN` secret is set; clients send it as a bearer token. Tools: `snapshot` (one-call triage view), `health_summary`, `nightly_status`, `failing_tests`, `package_failures`, `ci_queue`, `buildfarm_queue`, `rosdistro_queue`, `release_status` (all from the store), `build_log` (a live ci.ros2.org console tail or grep; build.ros2.org consoles are not fetched) and `pr_ci_status` (ci_launcher badges in a PR's comments, checked against Jenkins and the PR head). Every tool call is logged to the `mcp_call` table (tool, canonical arguments, ok/error, latency, result size, User-Agent; kept 120 days) from a background thread, and `mcp_usage` summarises it per tool so the tools can be tuned to how agents use them. Connect with `claude mcp add --transport http ros-health https://ros-health-collectors.fly.dev/mcp --header "Authorization: Bearer $MCP_TOKEN"`.
- **Storage**: Cloudflare D1 (SQLite). Only top-line rollups go here, never raw logs or per-test history. Schema is a generic `observation(ts, source, metric, labels_json, value)` table plus a small number of current-state tables.
- **Dashboard**: static site rendered from D1 by the workflow and published to Pages/Cloudflare. No Grafana.
- **Secrets** (Actions): `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`, optionally a GitHub PAT (the built-in `GITHUB_TOKEN` is enough for public reads of `ros/rosdistro`).
- Nightly matrix: the `jenkins` collector stores one `build` row per recent build (not per-test data) so the page can draw job × day cells that link back to Jenkins. Needs read-only Jenkins API tokens for both servers (`JENKINS_CI_*`, `JENKINS_BUILD_*`).
- Compiler cache: with `ccache_match` set, the `jenkins` collector reads the `ccache -s` reports that ros2/ci prints near the start and end of a console (about 1.3 MB per build, once each) and stores hits, misses, evictions, cache size and agent in `ccache_stats`. The CI tab shows hit rate and duration per nightly, and the `nightly_status` MCP tool returns them.
- Package status: the `repo_status` collector (one config entry per distro) parses the repo.ros2.org status pages and joins each platform's Jenkins view colours in one request. A package is *unbuilt* when no repo has its current version; *failing* when its Jenkins job is also red. Counts go in as observations; each unbuilt package is a `pkg_failure` row (written on transitions only) that links to its Jenkins job.
- The page is tabbed: ci.ros2.org, then Rolling (Rci), then the other distros, then rosdistro. Sections whose jobs do not run daily show only days that had builds.
- Alerts (`[alerts]` in `config.toml`, evaluated at render time): rosdistro merge cadence, consecutive nightly failures, nightlies that stopped running, and bursts of newly failing packages. `rhd alerts` prints them and exits 2 on a `bad` one. No notification channel yet.
- Failing tests: only *failing* tests are stored, from builds of the last day that have test failures, capped per run, so history builds up run over run. ci.ros2.org reports come from the XML API filtered server-side; build.ros2.org's bot challenge blocks that API, so its reports come from the JSON API with authenticated (read-only) credentials and are filtered here. build.ros2.org consoles stay unread.
- Credentials are read-only by construction: the Jenkins client only sends GET/HEAD and the GitHub client refuses GraphQL mutations. Use tokens that cannot write anyway (see `deploy/fly-setup.sh`).
- Infrastructure vs. real failures: on ci.ros2.org the end of the console of new `FAILURE` builds is matched against known Jenkins infra signatures (`infra_patterns` in config adds more); on build.ros2.org a failed build with no executor time is recognised from the build JSON. Infra failures show as ↯ and do not count toward streaks or badges. Unmatched failures count as real.
- Build queue: the `build_queue` collector reads build.ros2.org's `/queue` once per run and records, per distro (by job-name prefix), how many jobs are queued, how many are waiting for an executor or blocked on an upstream job, and the oldest wait. Each distro tab shows it above package status.
- Build times: a second `jenkins` entry collects the ci.ros2.org PR jobs (`ci_linux`, `ci_linux-aarch64`, `ci_linux-rhel`, `ci_windows`) as section `pr`, which is timing-only (`layout.TIMING_ONLY`: no matrix, no failure alerts). The CI tab's Build times view gives median, mean and 90th percentile of completed builds over 30 days for every collected job, and flags a 7-day median 20% away from the 30-day one.
- People: the `contributions` collector (every 6 hours) stores one snapshot of the PRs to the ros2.repos repositories updated in the last 30 days: author, state, merge time and who reviewed them when. The People tab ranks people by PRs merged plus PRs reviewed, and lists each person's open PRs. Bots are dropped; `exclude` in its config entry drops other accounts.
- Be gentle with Jenkins: the collectors look back 2 days / 6 builds per job and cap per-run report and console fetches.
- Jenkins collection logic is reused from the `ci-observability` branch of `mjcarroll/ros2` (`export.py`, `buildfarm.py`, `github.py`), copied rather than depended on.

## Dependency graph

`python -m rhd.graph` writes a WebGL map of the released packages of Rolling and Lyrical to `site/graph/`: grouped by project or layered by depth, colored by amd64 build status, with build, build tool, runtime and test dependencies shown separately. It is rebuilt from the rosdistro cache and status pages on every deploy and stores nothing.

## Status

Live: rosdistro queue, nightly matrices (ci.ros2.org and the Rci/Lci/Jci/Hci views), per-distro package status. Tracking: https://github.com/mjcarroll/ros-project-management/issues/42

## Development

```
pip install -e '.[dev]' && pytest
GITHUB_TOKEN=$(gh auth token) rhd collect   # writes ./rhd.db (SQLite) unless D1 env vars are set
rhd render --out site
```

Adding a collector: write a class with `name` and `collect() -> list[Observation]`, register it in `src/rhd/collectors/base.py`, enable it in `config.toml`. No schema change is needed.

## Deploy

D1 database `ros-health` exists and Actions secrets are set (`CLOUDFLARE_API_TOKEN` D1-edit, `CLOUDFLARE_ACCOUNT_ID`, `D1_DATABASE_ID`) plus `JENKINS_CI_USER/TOKEN` and `JENKINS_BUILD_USER/TOKEN`; schema applied with `wrangler d1 execute ros-health --remote --file schema/0001_init.sql`. the site is deployed to GitHub Pages by the `deploy` job. `D1Store` verified end to end (first CI run wrote 9 rosdistro rows).
