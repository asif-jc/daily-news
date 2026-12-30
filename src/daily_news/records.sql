-- An analysis reads one version of evidence with frozen settings. It can be read once committed_at is set.
CREATE TABLE analysis_runs (
    analysis_id uuid PRIMARY KEY, evidence_id uuid NOT NULL REFERENCES evidence, config jsonb NOT NULL,
    committed_at timestamptz
);
CREATE TABLE analysis_invocations (
    analysis_id uuid NOT NULL REFERENCES analysis_runs, number integer NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz, PRIMARY KEY (analysis_id, number)
);
-- One row per review that could be read, with the draft it judged. An item that was interrupted is reviewed again.
CREATE TABLE analysis_reviews (
    review_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    analysis_id uuid NOT NULL REFERENCES analysis_runs, number integer NOT NULL,
    draft jsonb NOT NULL, review jsonb NOT NULL, approved boolean NOT NULL,
    reviewed_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX analysis_reviews_run ON analysis_reviews (analysis_id);
-- The checkpoint of one item. number and part_id are those of its evidence part.
CREATE TABLE records (
    analysis_id uuid NOT NULL REFERENCES analysis_runs, number integer NOT NULL, part_id text NOT NULL,
    outcome text NOT NULL CHECK (outcome IN ('ready', 'unavailable', 'needs_review', 'queue_timeout', 'failed')),
    reason text, summary text, topics jsonb, geography jsonb, passages jsonb,
    reused_from uuid REFERENCES analysis_runs,
    PRIMARY KEY (analysis_id, number),
    CHECK ((outcome = 'ready') = (reason IS NULL)),
    CHECK (num_nonnulls(summary, topics, geography, passages) = CASE outcome WHEN 'ready' THEN 4 ELSE 0 END)
);
CREATE INDEX records_part ON records (part_id);
