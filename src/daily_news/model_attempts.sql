-- One row per request to the model, written before it is sent. An outcome that stays empty was interrupted.
-- The attempts of one call share its call_id. run_id and item_id are the caller's own.
CREATE TABLE model_attempts (
    call_id uuid NOT NULL, attempt integer NOT NULL,
    task text NOT NULL, run_id uuid NOT NULL, item_id text NOT NULL, prompt_version text NOT NULL, model text NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(),
    outcome text CHECK (outcome IN
        ('ok', 'timeout', 'transport', 'truncated', 'invalid_json', 'not_an_object', 'failed_validation')),
    detail text, retry text CHECK (retry IN ('scheduled', 'exhausted')),
    elapsed_ms integer, finish_reason text, prompt_tokens integer, completion_tokens integer,
    PRIMARY KEY (call_id, attempt)
);
CREATE INDEX model_attempts_run ON model_attempts (run_id, item_id);
