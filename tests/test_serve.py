import threading
import urllib.request
from http.server import ThreadingHTTPServer

from test_ci_queue import NOW, Client, github

from rhd.collectors.ci_queue import CiQueueCollector
from rhd.serve import LiveQueue, handler
from rhd.store import SqliteStore


def live_queue(tmp_path):
    collector = CiQueueCollector(client=Client(), github=github, clock=lambda: NOW)
    return LiveQueue(collector, SqliteStore(str(tmp_path / "shared.db")), SqliteStore(str(tmp_path / "local.db")))


def snapshot_times(store):
    return [r["ts"] for r in store.query("SELECT ts FROM queue_snapshot")]


def history(store):
    return [r["ts"] for r in store.query(
        "SELECT DISTINCT ts FROM observation WHERE source = 'ci_queue' ORDER BY ts")]


def test_every_poll_updates_the_page_but_only_some_reach_the_shared_store(tmp_path):
    live = live_queue(tmp_path)
    start = int(NOW)
    for minute in range(17):
        live.poll(start + minute * 60)
    assert "rviz#12" in live.html
    assert snapshot_times(live.local) == [start + 16 * 60]
    assert snapshot_times(live.shared) == [start + 15 * 60]
    assert history(live.shared) == history(live.local) == [start, start + 15 * 60]


def test_seed_copies_history(tmp_path):
    live = live_queue(tmp_path)
    live.poll(int(NOW))
    fresh = LiveQueue(live.collector, live.shared, SqliteStore(str(tmp_path / "new.db")))
    fresh.seed(NOW + 60)
    assert history(fresh.local) == [int(NOW)]


def test_http_serves_the_fragment_with_cors(tmp_path):
    live = live_queue(tmp_path)
    live.poll(int(NOW))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler(live))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/queue") as response:
            assert response.headers["Access-Control-Allow-Origin"] == "*"
            assert "rviz#12" in response.read().decode()
    finally:
        server.shutdown()
