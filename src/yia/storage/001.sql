CREATE TABLE IF NOT EXISTS sessions (
  provider_id  TEXT NOT NULL,
  channel      TEXT NOT NULL,
  external_id  TEXT NOT NULL,
  identity_id  TEXT NOT NULL,
  thread_id    TEXT NOT NULL,
  lane         TEXT NOT NULL,             -- chat | work | scheduled
  cwd          TEXT,                      -- Claude resume에 필요
  persona_hash TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL,
  PRIMARY KEY (provider_id, channel, external_id)
);

CREATE TABLE IF NOT EXISTS archived_sessions (          -- 위 필드 + 아카이브 정보. 자동 삭제 없음. /clean으로만 정리
  archive_id   INTEGER PRIMARY KEY,
  provider_id  TEXT NOT NULL, channel TEXT NOT NULL, external_id TEXT NOT NULL,
  identity_id  TEXT NOT NULL, thread_id TEXT NOT NULL,
  lane         TEXT NOT NULL, cwd TEXT, persona_hash TEXT NOT NULL,
  created_at   TEXT NOT NULL, updated_at TEXT NOT NULL,
  archived_at  TEXT NOT NULL,
  reason       TEXT NOT NULL              -- reset | replaced
);

CREATE TABLE IF NOT EXISTS facts (
  fact_id      INTEGER PRIMARY KEY,
  identity_id  TEXT NOT NULL,
  content      TEXT NOT NULL,
  source       TEXT NOT NULL,             -- operator
  created_at   TEXT NOT NULL,
  UNIQUE (identity_id, content)
);

CREATE TABLE IF NOT EXISTS topic_bindings (
  chat_id    INTEGER NOT NULL,
  topic_id   INTEGER NOT NULL,
  lane       TEXT    NOT NULL,
  project    TEXT,                        -- work일 때 projects.toml의 이름
  provider   TEXT    NOT NULL,            -- codex | claude
  PRIMARY KEY (chat_id, topic_id)
);

CREATE TABLE IF NOT EXISTS jobs (
  job_id      INTEGER PRIMARY KEY,
  name        TEXT NOT NULL UNIQUE,
  kind        TEXT NOT NULL,              -- reminder | prompt
  schedule    TEXT NOT NULL,              -- cron 식
  timezone    TEXT NOT NULL DEFAULT 'Asia/Seoul',
  payload     TEXT NOT NULL,              -- 리마인더 문구 또는 프롬프트
  provider    TEXT,                       -- prompt일 때. 비우면 기본값
  target      TEXT NOT NULL,              -- "chat_id[:topic_id]"
  enabled     INTEGER NOT NULL DEFAULT 1,
  last_run_at TEXT,
  next_run_at TEXT
);

CREATE TABLE IF NOT EXISTS job_runs (                   -- 내용 없이 결과만
  run_id      INTEGER PRIMARY KEY,
  job_id      INTEGER NOT NULL REFERENCES jobs(job_id),
  started_at  TEXT NOT NULL,
  outcome     TEXT NOT NULL,              -- ok | error | skipped
  duration_ms INTEGER
);

CREATE TABLE IF NOT EXISTS turn_metrics (               -- /usage와 이상 감지용, 메시지 내용 없음
  at TEXT NOT NULL, provider TEXT NOT NULL, lane TEXT NOT NULL,
  outcome TEXT NOT NULL, duration_ms INTEGER,
  input_tokens INTEGER, cached_input_tokens INTEGER, output_tokens INTEGER
);
