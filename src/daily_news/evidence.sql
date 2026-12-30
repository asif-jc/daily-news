-- A retrieval reads one collected batch. It can be read once its row in `evidence` exists, and never changes after.
CREATE TABLE evidence_runs (
    evidence_id uuid PRIMARY KEY, batch_id uuid NOT NULL REFERENCES batches, version integer NOT NULL,
    config jsonb NOT NULL, UNIQUE (batch_id, version)
);
CREATE TABLE evidence_invocations (
    evidence_id uuid NOT NULL REFERENCES evidence_runs, number integer NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz, PRIMARY KEY (evidence_id, number)
);
-- One row per HTTP request, redirects too, written before it is sent. An outcome that stays empty was interrupted.
CREATE TABLE evidence_requests (
    request_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    evidence_id uuid NOT NULL, invocation integer NOT NULL, page_url text NOT NULL, attempt integer NOT NULL,
    url text NOT NULL, started_at timestamptz NOT NULL DEFAULT now(), outcome text, network_ms integer,
    FOREIGN KEY (evidence_id, invocation) REFERENCES evidence_invocations
);
CREATE INDEX evidence_requests_run ON evidence_requests (evidence_id);
-- The checkpoint of one publisher page, shared by every observation with its canonical URL.
CREATE TABLE evidence_pages (
    evidence_id uuid NOT NULL REFERENCES evidence_runs, page_url text NOT NULL, final_url text NOT NULL,
    text text, error text, fetched_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((text IS NULL) <> (error IS NULL))
);
-- An index cannot hold an address of thousands of characters.
CREATE UNIQUE INDEX evidence_pages_url ON evidence_pages (evidence_id, md5(page_url));
-- One row per observation in the batch, with the text that was kept for it.
CREATE TABLE evidence_parts (
    evidence_id uuid NOT NULL REFERENCES evidence_runs, number integer NOT NULL, part_id text NOT NULL,
    source_id text NOT NULL, position integer NOT NULL, observation_id text NOT NULL, observation_sha256 text NOT NULL,
    outcome text NOT NULL CHECK (outcome IN ('article', 'direct', 'fallback', 'unavailable', 'skipped')),
    reason text, page_url text, shared boolean NOT NULL, citation_url text, text text,
    PRIMARY KEY (evidence_id, number), UNIQUE (evidence_id, source_id, position),
    CHECK ((text IS NULL) = (outcome IN ('unavailable', 'skipped')))
);
CREATE TABLE evidence (
    evidence_id uuid PRIMARY KEY REFERENCES evidence_runs, schema_version integer NOT NULL,
    committed_at timestamptz NOT NULL DEFAULT now()
);

CREATE FUNCTION keep_evidence_frozen() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP <> 'TRUNCATE' THEN
        IF NOT EXISTS (SELECT FROM evidence WHERE evidence_id IN (OLD.evidence_id, NEW.evidence_id)) THEN
            RETURN coalesce(NEW, OLD);
        END IF;
    END IF;
    RAISE EXCEPTION 'Retained % cannot change', TG_TABLE_NAME;
END $$;
DO $$
DECLARE name text;
BEGIN
    FOREACH name IN ARRAY
        ARRAY['evidence_runs', 'evidence_requests', 'evidence_pages', 'evidence_parts', 'evidence']
    LOOP
        EXECUTE format('CREATE TRIGGER frozen BEFORE INSERT OR UPDATE OR DELETE ON %I'
            ' FOR EACH ROW EXECUTE FUNCTION keep_evidence_frozen()', name);
        EXECUTE format('CREATE TRIGGER never_emptied BEFORE TRUNCATE ON %I'
            ' EXECUTE FUNCTION keep_evidence_frozen()', name);
    END LOOP;
END $$;
