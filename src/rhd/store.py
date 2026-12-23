import json
import os
import sqlite3
import urllib.request
from pathlib import Path
from typing import Protocol

from .models import Build, BuildClass, CcacheStats, Observation, QueueSnapshot, TestFailures

SCHEMA_DIR = Path(__file__).resolve().parents[2] / "schema"

INSERT_OBSERVATION = (
    "INSERT OR REPLACE INTO observation (ts, source, metric, labels, value) "
    "VALUES (?, ?, ?, ?, ?)"
)
INSERT_BUILD = (
    "INSERT OR REPLACE INTO build (server, grp, job, number, ts, result, duration_s, "
    "fail, skip, total, url) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
INSERT_TEST_FETCH = "INSERT OR REPLACE INTO test_fetch (server, job, number, ts) VALUES (?, ?, ?, ?)"
INSERT_TEST_FAILURE = (
    "INSERT OR REPLACE INTO test_failure (server, job, number, ts, class, name, age, since) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
)
INSERT_QUEUE_SNAPSHOT = "INSERT OR REPLACE INTO queue_snapshot (source, ts, data) VALUES (?, ?, ?)"
INSERT_BUILD_CLASS = (
    "INSERT OR REPLACE INTO build_class (server, job, number, ts, kind, reason) VALUES (?, ?, ?, ?, ?, ?)"
)
INSERT_CCACHE_STATS = (
    "INSERT OR REPLACE INTO ccache_stats (server, job, number, ts, agent, hits, misses, cleanups, "
    "size_gb, limit_gb) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


class Store(Protocol):
    def execute(self, stmts: list[tuple[str, list]]) -> None: ...
    def write(self, ts: int, records: list) -> None: ...
    def query(self, sql: str, params: list | None = None) -> list[dict]: ...


def _migrations() -> list[str]:
    return [p.read_text() for p in sorted(SCHEMA_DIR.glob("*.sql"))]


def statements(ts: int, records: list) -> list[tuple[str, list]]:
    out = []
    for r in records:
        if isinstance(r, TestFailures):
            out.append((INSERT_TEST_FETCH, [r.server, r.job, r.number, r.ts]))
            out += [(INSERT_TEST_FAILURE, [r.server, r.job, r.number, r.ts, cls, name, age, since])
                    for cls, name, age, since in r.cases]
        elif isinstance(r, QueueSnapshot):
            out.append((INSERT_QUEUE_SNAPSHOT, [r.source, ts, r.data]))
        elif isinstance(r, BuildClass):
            out.append((INSERT_BUILD_CLASS, [r.server, r.job, r.number, r.ts, r.kind, r.reason]))
        elif isinstance(r, CcacheStats):
            out.append((INSERT_CCACHE_STATS, [r.server, r.job, r.number, r.ts, r.agent, r.hits, r.misses,
                                              r.cleanups, r.size_gb, r.limit_gb]))
        elif isinstance(r, Build):
            out.append((INSERT_BUILD, [r.server, r.grp, r.job, r.number, r.ts, r.result,
                                       r.duration_s, r.fail, r.skip, r.total, r.url]))
        else:
            out.append((INSERT_OBSERVATION, [ts, r.source, r.metric, r.labels_json, r.value]))
    return out


class SqliteStore:
    def __init__(self, path: str):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        for sql in _migrations():
            self.db.executescript(sql)

    def execute(self, stmts):
        for sql, params in stmts:
            self.db.execute(sql, params)
        self.db.commit()

    def write(self, ts, records):
        self.execute(statements(ts, records))

    def query(self, sql, params=None):
        return [dict(r) for r in self.db.execute(sql, params or [])]


class D1Store:
    """Cloudflare D1 over the REST API. Only top-line rollups belong here."""

    def __init__(self, account_id: str, database_id: str, token: str):
        self.url = (
            f"https://api.cloudflare.com/client/v4/accounts/{account_id}"
            f"/d1/database/{database_id}/query"
        )
        self.token = token
        for sql in _migrations():
            self._post(sql, [])

    def _post(self, sql: str, params: list) -> list[dict]:
        req = urllib.request.Request(
            self.url,
            data=json.dumps({"sql": sql, "params": params}).encode(),
            headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            body = json.load(resp)
        if not body.get("success"):
            raise RuntimeError(f"D1 error: {body.get('errors')}")
        return body["result"][0].get("results", [])

    def execute(self, stmts):
        for sql, params in stmts:
            self._post(sql, params)

    def write(self, ts, records):
        self.execute(statements(ts, records))

    def query(self, sql, params=None):
        return self._post(sql, params or [])


def open_store(db_path: str = "rhd.db") -> Store:
    """D1 when its env vars are set (CI), otherwise a local SQLite file."""
    if os.environ.get("D1_DATABASE_ID"):
        return D1Store(
            os.environ["CLOUDFLARE_ACCOUNT_ID"],
            os.environ["D1_DATABASE_ID"],
            os.environ["CLOUDFLARE_API_TOKEN"],
        )
    return SqliteStore(db_path)
