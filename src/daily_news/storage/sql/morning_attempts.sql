-- One row for each time the morning workflow worked on a stage, written before the stage starts. A row without
-- finished_at was interrupted, or is still running. run_id is the stage's own ID, known once the stage has made its run.
CREATE TABLE morning_attempts (
    attempt_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    morning date NOT NULL, scheduled_at timestamptz NOT NULL, flow_run_id uuid NOT NULL, stage text NOT NULL,
    run_id uuid, started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz, error text,
    alerted_at timestamptz
);
CREATE INDEX morning_attempts_morning ON morning_attempts (morning);
