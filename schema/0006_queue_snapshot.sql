-- The CI queue as of the last collection; one row per source, overwritten each run.
CREATE TABLE IF NOT EXISTS queue_snapshot (
  source  TEXT PRIMARY KEY,
  ts      INTEGER NOT NULL,
  data    TEXT    NOT NULL
);
