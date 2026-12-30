-- A run collects one batch. The batch can be read once its row in `batches` exists, and never changes after that.
CREATE TABLE runs (
    run_id uuid PRIMARY KEY, batch_id uuid NOT NULL UNIQUE,
    window_start timestamptz NOT NULL, window_end timestamptz NOT NULL, config jsonb NOT NULL
);
CREATE TABLE invocations (
    run_id uuid NOT NULL REFERENCES runs, number integer NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz, PRIMARY KEY (run_id, number)
);
-- One row per request, written before it is sent. An outcome that stays empty was interrupted.
CREATE TABLE attempts (
    attempt_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id uuid NOT NULL, invocation integer NOT NULL, source_id text NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(), outcome text, network_ms integer,
    FOREIGN KEY (run_id, invocation) REFERENCES invocations
);
CREATE INDEX attempts_run ON attempts (run_id);
CREATE TABLE source_results (
    batch_id uuid NOT NULL REFERENCES runs (batch_id), source_id text NOT NULL, invocation integer NOT NULL,
    status text NOT NULL CHECK (status IN ('ok', 'empty', 'partial', 'failed')), error text,
    listed integer NOT NULL, coverage text NOT NULL CHECK (coverage IN ('complete', 'gap', 'unknown')),
    coverage_reason text NOT NULL, parse_ms integer NOT NULL, finished_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (batch_id, source_id)
);
CREATE TABLE observations (
    batch_id uuid NOT NULL, source_id text NOT NULL, position integer NOT NULL, observation_id text NOT NULL,
    eligibility text NOT NULL CHECK (eligibility IN ('eligible', 'outside_window', 'undated', 'invalid')),
    change text NOT NULL CHECK (change IN ('new', 'unchanged', 'revised')),
    content_sha256 text NOT NULL, previous_sha256 text, record jsonb NOT NULL,
    PRIMARY KEY (batch_id, source_id, position), FOREIGN KEY (batch_id, source_id) REFERENCES source_results
);
CREATE INDEX observations_identity ON observations (source_id, observation_id);
CREATE TABLE batches (
    batch_id uuid PRIMARY KEY REFERENCES runs (batch_id), schema_version integer NOT NULL,
    status text NOT NULL CHECK (status IN ('complete', 'empty', 'partial', 'failed')),
    committed_at timestamptz NOT NULL DEFAULT now()
);

CREATE FUNCTION keep_frozen() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NOT EXISTS (SELECT FROM batches WHERE batch_id = NEW.batch_id) THEN
            RETURN NEW;
        END IF;
    END IF;
    RAISE EXCEPTION 'Collected % cannot change', TG_TABLE_NAME;
END $$;
-- An attempt is still finished after it is started, so it freezes only when its run's batch is committed.
CREATE FUNCTION keep_attempts_frozen() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT FROM runs JOIN batches USING (batch_id) WHERE run_id IN (OLD.run_id, NEW.run_id)) THEN
        RAISE EXCEPTION 'Collected % cannot change', TG_TABLE_NAME;
    END IF;
    RETURN coalesce(NEW, OLD);
END $$;
CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON runs FOR EACH ROW EXECUTE FUNCTION keep_frozen();
CREATE TRIGGER frozen BEFORE UPDATE OR DELETE ON batches FOR EACH ROW EXECUTE FUNCTION keep_frozen();
CREATE TRIGGER frozen BEFORE INSERT OR UPDATE OR DELETE ON source_results
    FOR EACH ROW EXECUTE FUNCTION keep_frozen();
CREATE TRIGGER frozen BEFORE INSERT OR UPDATE OR DELETE ON observations
    FOR EACH ROW EXECUTE FUNCTION keep_frozen();
CREATE TRIGGER frozen BEFORE INSERT OR UPDATE OR DELETE ON attempts
    FOR EACH ROW EXECUTE FUNCTION keep_attempts_frozen();
CREATE TRIGGER never_emptied BEFORE TRUNCATE ON runs EXECUTE FUNCTION keep_frozen();
CREATE TRIGGER never_emptied BEFORE TRUNCATE ON batches EXECUTE FUNCTION keep_frozen();
CREATE TRIGGER never_emptied BEFORE TRUNCATE ON source_results EXECUTE FUNCTION keep_frozen();
CREATE TRIGGER never_emptied BEFORE TRUNCATE ON observations EXECUTE FUNCTION keep_frozen();
CREATE TRIGGER never_emptied BEFORE TRUNCATE ON attempts EXECUTE FUNCTION keep_frozen();
