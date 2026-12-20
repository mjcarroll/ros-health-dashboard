-- One row per MCP tool call, so the tools can be tuned to how agents use them.
CREATE TABLE IF NOT EXISTS mcp_call (
  ts           INTEGER NOT NULL,   -- unix seconds
  tool         TEXT    NOT NULL,
  args         TEXT    NOT NULL,   -- canonical JSON (sorted keys)
  ok           INTEGER NOT NULL,   -- 1 = result, 0 = tool error
  error        TEXT,               -- first 300 characters of the error
  duration_ms  INTEGER NOT NULL,
  result_bytes INTEGER NOT NULL,
  client       TEXT                -- User-Agent of the caller
);
CREATE INDEX IF NOT EXISTS mcp_call_ts ON mcp_call (ts);
