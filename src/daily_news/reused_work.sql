-- How many checkpoints each start of a run found saved, and so did not do again. One table for every stage: run_id is
-- the stage's own ID, and invocation the number of the start.
CREATE TABLE reused_work (
    run_id uuid NOT NULL, invocation integer NOT NULL, reused integer NOT NULL, PRIMARY KEY (run_id, invocation)
);
