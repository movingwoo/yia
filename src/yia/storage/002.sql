CREATE INDEX IF NOT EXISTS metrics_at ON turn_metrics(at,provider);
CREATE INDEX IF NOT EXISTS archive_lookup ON archived_sessions(provider_id,channel,external_id,archive_id);
CREATE TABLE IF NOT EXISTS state (name TEXT PRIMARY KEY, value TEXT NOT NULL);
