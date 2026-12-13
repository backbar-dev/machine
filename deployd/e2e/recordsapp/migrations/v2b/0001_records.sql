-- Numbered records, one row per (client, seq): a write the app acknowledged
-- is here exactly once.
CREATE TABLE records (
  client TEXT NOT NULL,
  seq INTEGER NOT NULL,
  release TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE (client, seq)
);
-- One row each time the one-shot job runs, with no unique key, so that a job
-- that ran twice shows as two rows.
CREATE TABLE job_runs (
  job_key TEXT NOT NULL,
  release TEXT NOT NULL,
  ran_at TEXT NOT NULL
);
