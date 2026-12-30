-- A grouping reads one analysis with frozen settings, profile and history. It can be read once committed_at is set.
CREATE TABLE grouping_runs (
    grouping_id uuid PRIMARY KEY, analysis_id uuid NOT NULL REFERENCES analysis_runs, config jsonb NOT NULL,
    profile jsonb NOT NULL, history jsonb NOT NULL, committed_at timestamptz
);
CREATE TABLE grouping_invocations (
    grouping_id uuid NOT NULL REFERENCES grouping_runs, number integer NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz, PRIMARY KEY (grouping_id, number)
);
-- The checkpoint of one comparison. number is the report's record. other is the number of another record, or the
-- event_id of a published event when historical. same_event stays empty when the model gave no usable answer.
CREATE TABLE event_comparisons (
    grouping_id uuid NOT NULL REFERENCES grouping_runs, number integer NOT NULL,
    historical boolean NOT NULL, other text NOT NULL,
    same_event boolean, novelty text CHECK (novelty IN ('repeat', 'update')), change text, disagreement text,
    reason text NOT NULL,
    PRIMARY KEY (grouping_id, number, historical, other),
    CHECK ((novelty IS NOT NULL) = (historical AND same_event IS TRUE)),
    CHECK ((change IS NOT NULL) = (novelty IS NOT DISTINCT FROM 'update'))
);
-- outcome and reason stay empty until the event is decided, and rank until the grouping is finished.
CREATE TABLE events (
    grouping_id uuid NOT NULL REFERENCES grouping_runs, number integer NOT NULL, event_id text NOT NULL,
    novelty text NOT NULL CHECK (novelty IN ('new', 'repeat', 'update', 'unknown')), changes jsonb NOT NULL,
    previous_event_ids jsonb NOT NULL, uncertain_matches jsonb NOT NULL, disagreements jsonb NOT NULL,
    outcome text CHECK (outcome IN ('selected', 'not_relevant', 'repeat', 'unresolved')),
    importance integer CHECK (importance BETWEEN 0 AND 10), reason text, rank integer,
    PRIMARY KEY (grouping_id, number), UNIQUE (grouping_id, event_id),
    CHECK ((outcome IS NULL) = (reason IS NULL)),
    CHECK ((importance IS NOT NULL) = (outcome IS NOT NULL AND outcome IN ('selected', 'not_relevant')))
);
-- Every ready record is in exactly one event. number is that of the record.
CREATE TABLE event_members (
    grouping_id uuid NOT NULL, event_number integer NOT NULL, number integer NOT NULL,
    novelty text NOT NULL CHECK (novelty IN ('new', 'repeat', 'update', 'unknown')), copy_of integer,
    PRIMARY KEY (grouping_id, number), FOREIGN KEY (grouping_id, event_number) REFERENCES events
);
