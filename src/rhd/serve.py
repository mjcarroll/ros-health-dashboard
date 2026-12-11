"""Long-running collector service (the Fly.io app).

- Polls the CI queue every minute and serves it at /queue, which the published page fetches.
- Writes the queue to the shared store only every 15 minutes, to keep D1 reads and writes small.
  A local SQLite file holds what the live page needs in between.
- Runs every other collector hourly, each time in a fresh process so that nothing cached or marked
  as down outlives the run.

GitHub Actions still renders and publishes the page from the shared store.
"""

import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import jenkins
from .collectors import build_collectors
from .models import Observation
from .render import WINDOW_DAYS, _ci_queue
from .store import SqliteStore, open_store

QUEUE_EVERY_S = 60
STORE_EVERY_S = 15 * 60
OTHERS_EVERY_S = 60 * 60
# PR titles and states are cached between polls, then looked up again.
CACHE_FOR_S = 10 * 60

INSERT_HISTORY = ("INSERT OR REPLACE INTO observation (ts, source, metric, labels, value) "
                  "VALUES (?, 'ci_queue', 'waiting', ?, ?)")


class LiveQueue:
    def __init__(self, collector, shared, local):
        self.collector, self.shared, self.local = collector, shared, local
        self.html = ""
        self._stored = self._cleared = 0.0

    def seed(self, now: float) -> None:
        """Copy the trend history from the shared store, so a restart does not lose the sparklines."""
        rows = self.shared.query(
            "SELECT ts, labels, value FROM observation WHERE source = 'ci_queue' AND metric = 'waiting' "
            "AND ts >= ?", [int(now) - WINDOW_DAYS * 86400])
        self.local.execute([(INSERT_HISTORY, [r["ts"], r["labels"], r["value"]]) for r in rows])

    def poll(self, now: float) -> None:
        jenkins._down.clear()
        if now - self._cleared >= CACHE_FOR_S:
            self.collector._cache.clear()
            self._cleared = now
        store_now = now - self._stored >= STORE_EVERY_S
        ok = {"collector": self.collector.name}
        try:
            records = self.collector.collect()
        except Exception:
            if store_now:
                self.shared.write(int(now), [Observation("collector", "ok", 0, ok)])
                self._stored = now
            raise
        self.local.write(int(now), records)
        since = int(now) - WINDOW_DAYS * 86400
        # Only the 15-minute points are kept as history, locally as in the shared store.
        self.html = _ci_queue(self.local, since)
        if store_now:
            self.shared.write(int(now), [*records, Observation("collector", "ok", 1, ok)])
            self._stored = now
        else:
            self.local.execute([("DELETE FROM observation WHERE ts = ?", [int(now)])])


def handler(live):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/health":
                self.reply(200, "ok")
            elif path == "/queue" and live.html:
                self.reply(200, live.html)
            elif path == "/queue":
                self.reply(503, "no snapshot yet")
            else:
                self.reply(404, "not found")

        def reply(self, status, body):
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Cache-Control", "max-age=30")
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    return Handler


def every(seconds, function, name):
    while True:
        started = time.monotonic()
        try:
            function()
        except Exception as e:  # keep the schedule going whatever one run does
            print(f"{name}: FAILED: {e}", file=sys.stderr, flush=True)
        time.sleep(max(1, seconds - (time.monotonic() - started)))


def serve(config: dict, config_path: str, db: str, port: int) -> None:
    entries = config.get("collectors", [])
    queue_entry = [e for e in entries if e["type"] == "ci_queue"] or [{"type": "ci_queue"}]
    others = sorted({e["type"] for e in entries} - {"ci_queue"})
    state: dict = {}
    live = LiveQueue(build_collectors(queue_entry)[0], None, None)

    def queue():
        # SQLite connections belong to the thread that opened them.
        if "ready" not in state:
            live.shared, live.local = open_store(db), SqliteStore("/tmp/rhd-live.db")
            live.seed(time.time())
            state["ready"] = True
        live.poll(time.time())

    def collect_others():
        subprocess.run([sys.executable, "-u", "-m", "rhd.cli", "--db", db, "collect",
                        "--config", config_path, "--only", ",".join(others)], check=True)

    threading.Thread(target=every, args=(QUEUE_EVERY_S, queue, "ci_queue"), daemon=True).start()
    if others:
        threading.Thread(target=every, args=(OTHERS_EVERY_S, collect_others, "collect"), daemon=True).start()
    print(f"serving on :{port}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), handler(live)).serve_forever()
