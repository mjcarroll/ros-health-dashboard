-- What ccache did for one build. hits/misses are NULL when the console had no usable statistics
-- (the build failed before printing them, say); the row still records that the console was read.
CREATE TABLE IF NOT EXISTS ccache_stats (
  server    TEXT    NOT NULL,
  job       TEXT    NOT NULL,
  number    INTEGER NOT NULL,
  ts        INTEGER NOT NULL,   -- build start, unix seconds (for retention)
  agent     TEXT,               -- each agent has its own cache
  hits      INTEGER,
  misses    INTEGER,
  cleanups  INTEGER,            -- > 0 means the cache was full and entries were evicted
  size_gb   REAL,
  limit_gb  REAL,
  PRIMARY KEY (server, job, number)
);
