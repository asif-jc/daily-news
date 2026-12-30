-- One row per call's wait for its turn, written before it waits. An outcome that stays empty was interrupted.
-- call_id joins the call's rows in model_attempts. A call that got no turn has none there.
CREATE TABLE model_queue (
    call_id uuid PRIMARY KEY, task text NOT NULL, run_id uuid NOT NULL, item_id text NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(),
    outcome text CHECK (outcome IN ('acquired', 'queue_timeout')), waited_ms integer
);
CREATE INDEX model_queue_run ON model_queue (run_id, item_id);
