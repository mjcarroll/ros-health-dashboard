import time

from rhd import ccache
from rhd.collectors.jenkins import JenkinsCollector
from rhd.models import Build, CcacheStats
from rhd.render import render
from rhd.store import SqliteStore

END = "# END SUBSECTION\n"


def report(title, hits, misses, cleanups=None, size="GiB):   5.0 /   5.0"):
    total = hits + misses
    evicted = f"  Cleanups:           {cleanups}\n" if cleanups else ""
    return (f"# BEGIN SUBSECTION: ccache stats ({title})\n\x1b[34m==>\x1b[0m [1mccache -s\n"
            f"Cacheable calls:    {total} / 99999 (69.94%)\n  Hits:              {hits} / {total} (51.28%)\n"
            f"    Direct:          1 /  1 (99.11%)\n  Misses:            {misses} / {total} (48.72%)\n"
            f"Local storage:\n  Cache size ({size} (99.93%)\n{evicted}"
            f"  Hits:              7 / 9 (53.47%)\n  Misses:            2 / 9 (46.53%)\n")


HEAD = "Building remotely on linux-ba6528f8 (linux) in workspace /home\n"


def test_parse_subtracts_the_first_report():
    out = ccache.parse(HEAD + report("before", 1000, 500, 7) + END, report("after", 1215, 3482, 42) + END)
    assert (out["hits"], out["misses"], out["cleanups"]) == (215, 2982, 35)
    assert (out["size_gb"], out["limit_gb"]) == (5.4, 5.4)  # GiB -> GB


def test_parse_uses_the_last_report_alone_when_counters_were_reset():
    before = report("before", 57930, 55044, 1007) + "ccache -z\nStatistics zeroed\n" + END
    out = ccache.parse(before, report("after", 215, 2982, size="GB):  4.3 /  20.0") + END)
    assert (out["hits"], out["misses"], out["cleanups"], out["size_gb"], out["limit_gb"]) == (215, 2982, 0, 4.3, 20)


def test_parse_rejects_incomplete_or_inconsistent_consoles():
    before, after = report("before", 10, 10) + END, report("after", 20, 20) + END
    assert ccache.parse(before, "colcon build failed") is None
    assert ccache.parse("no ccache here", after) is None
    assert ccache.parse(report("before", 10, 10), after) is None  # cut off
    assert ccache.parse(report("before", 99, 10) + END, after) is None  # counters went backwards


def test_agent():
    assert ccache.agent("Building remotely on \x1b[8mha:////4Ij7N5==\x1b[0mlinux-1 (linux)") == "linux-1"
    assert ccache.agent("no agent line") is None
    assert ccache.agent(HEAD) == "linux-ba6528f8"


class Consoles:
    """A Jenkins with one job; counts console reads."""

    def __init__(self, consoles):
        self.consoles, self.reads = consoles, []

    def json(self, path):
        if path.startswith("/api/json"):
            return {"jobs": [{"name": "nightly_linux_debug"}, {"name": "nightly_win_deb"}]}
        ms = int((time.time() - 3600) * 1000)
        job = path.split("/")[2]
        return {"builds": [{"number": n, "result": r, "timestamp": ms, "duration": 7_200_000,
                            "url": f"https://ci/job/{job}/{n}/", "actions": []}
                           for n, r in ((3, None), (2, "FAILURE"), (1, "SUCCESS"))]}

    def console_head(self, job, number, nbytes):
        self.reads.append((job, number))
        return self._get(number)[0]

    def console_tail(self, job, number, nbytes):
        return self._get(number)[1]

    def _get(self, number):
        if isinstance(self.consoles[number], Exception):
            raise self.consoles[number]
        return self.consoles[number]


GOOD = (HEAD + report("before", 0, 0) + END, report("after", 90, 10) + END)


def jenkins(client):
    return JenkinsCollector(label="ci.ros2.org", base_url="x", user_env="U", token_env="T", match="^nightly_",
                            client=client, ccache_match="^nightly_linux")


def test_collects_each_finished_matching_build_once(tmp_path):
    client = Consoles({1: GOOD, 2: (HEAD, "colcon build failed")})
    c, store = jenkins(client), SqliteStore(str(tmp_path / "db"))
    c.bind(store)
    records = c.collect()
    stats = {r.number: r for r in records if isinstance(r, CcacheStats)}
    assert client.reads == [("nightly_linux_debug", 2), ("nightly_linux_debug", 1)]  # not running, not Windows
    assert (stats[1].hits, stats[1].misses, stats[1].agent) == (90, 10, "linux-ba6528f8")
    assert stats[2].hits is None  # recorded as read
    store.write(0, records)
    c.bind(store)
    c.collect()
    assert len(client.reads) == 2


def test_unreadable_console_is_retried_and_does_not_lose_the_rest(tmp_path, capsys):
    c = jenkins(Consoles({1: GOOD, 2: OSError("boom")}))
    assert [r.number for r in c.collect() if isinstance(r, CcacheStats)] == [1]
    assert "nightly_linux_debug #2: boom" in capsys.readouterr().out


def test_page_shows_hit_rate_duration_and_evictions(tmp_path):
    store, ts = SqliteStore(str(tmp_path / "db")), int(time.time()) - 3600
    store.write(0, [
        Build("ci.ros2.org", "nightly", "nightly_linux_debug", 1, ts, "SUCCESS", 7200, "https://ci/job/d/1/"),
        CcacheStats("ci.ros2.org", "nightly_linux_debug", 1, ts, "linux-1", 7, 93, 35, 5.4, 5.4),
        Build("ci.ros2.org", "nightly", "nightly_linux_release", 1, ts, "FAILURE", 60, "https://ci/job/r/1/"),
        CcacheStats("ci.ros2.org", "nightly_linux_release", 1, ts, "linux-1"),
    ])
    page = render(store, str(tmp_path)).read_text()
    section = page[page.index("Share of compilations"):]
    section = section[:section.index("</table>")]
    assert "7%*<small>2h00m</small>" in section and "full: 35 cleanups" in section and "linux-1" in section
    assert "nightly_linux_release" not in section


def test_mcp_nightly_status_lists_ccache(tmp_path):
    from test_mcp import NOW, call, seeded
    store = seeded(tmp_path)
    b = store.query("SELECT * FROM build WHERE job = 'nightly_linux_debug' ORDER BY number DESC")[0]
    store.write(NOW, [CcacheStats(b["server"], b["job"], b["number"], b["ts"], "linux-1", 90, 10, 0, 4.0, 20.0)])
    jobs = {j["job"]: j for j in call(store, "nightly_status", {"days": 5})["jobs"]}
    assert jobs["nightly_linux_debug"]["ccache"][0]["hit_rate_pct"] == 90
    assert "ccache" not in jobs["nightly_win_rep"]
