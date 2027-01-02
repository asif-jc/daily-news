-- A writing reads one grouping with frozen settings and prompts. Its edition can be read once committed_at is set.
CREATE TABLE writing_runs (
    writing_id uuid PRIMARY KEY, grouping_id uuid NOT NULL REFERENCES grouping_runs, config jsonb NOT NULL,
    committed_at timestamptz
);
CREATE TABLE writing_invocations (
    writing_id uuid NOT NULL REFERENCES writing_runs, number integer NOT NULL,
    started_at timestamptz NOT NULL DEFAULT now(), finished_at timestamptz, PRIMARY KEY (writing_id, number)
);
-- What the writer or the reviewer got and gave, private. number is that of the event, and revision 0 the first draft.
-- answer is empty when the model gave no usable one. A story that was interrupted is written again, with new rows.
CREATE TABLE story_answers (
    answer_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    writing_id uuid NOT NULL REFERENCES writing_runs, number integer NOT NULL, revision integer NOT NULL,
    task text NOT NULL, section text, prompt_version text NOT NULL, request jsonb NOT NULL, answer jsonb,
    approved boolean, elapsed_ms integer NOT NULL, answered_at timestamptz NOT NULL DEFAULT now(),
    CHECK ((task = 'review_section') = (approved IS NOT NULL AND section IS NOT NULL))
);
CREATE INDEX story_answers_run ON story_answers (writing_id);
-- The checkpoint of one selected event. content holds only what the review approved. omitted has the reason for each
-- section that was left out. place and featured stay empty until the writing is finished.
CREATE TABLE stories (
    writing_id uuid NOT NULL REFERENCES writing_runs, number integer NOT NULL,
    outcome text NOT NULL CHECK (outcome IN ('approved', 'withheld')), reason text, content jsonb,
    omitted jsonb NOT NULL, revisions integer NOT NULL, elapsed_ms integer NOT NULL,
    reference_evidence_id uuid REFERENCES evidence_runs, place integer, featured boolean,
    PRIMARY KEY (writing_id, number),
    CHECK ((outcome = 'approved') = (content IS NOT NULL)), CHECK ((outcome = 'withheld') = (reason IS NOT NULL))
);
