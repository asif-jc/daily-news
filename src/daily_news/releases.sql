-- The web release of one edition: {path: SHA-256} of every file that Pages has to serve, its manifest too. The edition
-- is public once verified_at is set, and the last one to be verified is the recorded public state.
CREATE TABLE releases (
    edition_id uuid PRIMARY KEY REFERENCES writing_runs, files jsonb NOT NULL, public_url text, verified_at timestamptz,
    CHECK ((public_url IS NULL) = (verified_at IS NULL))
);
-- The email of one edition to one recipient, private. Every attempt sends the same message_id.
CREATE TABLE deliveries (
    delivery_id uuid PRIMARY KEY, edition_id uuid NOT NULL REFERENCES releases, recipient text NOT NULL,
    message_id text NOT NULL, inbox_verified_at timestamptz, UNIQUE (edition_id, recipient)
);
-- Written before the provider is asked. An outcome that stays empty was interrupted, and is as uncertain as that one.
-- reconciled_at is set when a person looked for the message and settled the outcome.
CREATE TABLE delivery_attempts (
    attempt_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, delivery_id uuid NOT NULL REFERENCES deliveries,
    started_at timestamptz NOT NULL DEFAULT now(), outcome text CHECK (outcome IN ('accepted', 'rejected', 'uncertain')),
    detail text, elapsed_ms integer, reconciled_at timestamptz
);
