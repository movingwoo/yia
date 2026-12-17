ALTER TABLE jobs ADD COLUMN once_only INTEGER NOT NULL DEFAULT 0;
ALTER TABLE jobs ADD COLUMN keep_context INTEGER NOT NULL DEFAULT 0;
ALTER TABLE jobs ADD COLUMN removed INTEGER NOT NULL DEFAULT 0;
CREATE INDEX jobs_due ON jobs(enabled,next_run_at);
CREATE INDEX runs_at ON job_runs(started_at,job_id);
