CREATE TABLE watch_matches (
    grouping_id uuid NOT NULL, number integer NOT NULL, topic text NOT NULL,
    PRIMARY KEY (grouping_id, number),
    FOREIGN KEY (grouping_id, number) REFERENCES events
);
