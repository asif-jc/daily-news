# Balanced Story Selection

After grouping, use `news-write run GROUPING_ID --balanced` to opt in.
Omit the flag for the original exhaustive writer. To tune the defaults, copy
the complete policy from a private writing report (`config.selection.policy`)
to a JSON file and use `--policy FILE` instead. New runs freeze the policy
and order. Use `news-write resume WRITING_ID` after an interruption.

Only selected events qualify. A watch match or importance of at least nine
protects an event even above the target. Each event counts once, using its
first independent update or otherwise its first independent report. NZ
geography or an NZ watch takes precedence over source beats and then analysis
topics. Other citations remain available to the writer.

For each position, compare events within one point of the highest remaining
importance in the protected or ordinary pool. Prefer fewer share exceptions,
then the largest beat shortfall, less represented publishers and media,
higher importance and finally stable event ID. The default weights for 50
approvals are 12 AI, 10 software, eight global, eight markets, six NZ,
three science and three discovery. Each prefix allows at least one entry
per publisher or social platform, then favours staying within 15% and 25%
respectively. These are preferences. Scarce supply, protected events and
withheld drafts can change the final mix.

The private report records rank changes, exceptions and elapsed selection
time. Withheld stories leave room for the next reserve under the same review
rules. The reserved count covers events never attempted. Completed decisions
survive retries. No extra model calls are made for ranking.

## Compare With a Saved Edition

Run `news-write replay WRITING_ID` with an optional `--policy FILE` and save
stdout privately. This read-only comparison requires a known review outcome
for every eligible event. It shows the original and proposed first 20 and full
mix, displaced approvals, remaining reserves and estimated calls avoided.
The estimate counts distinct recorded writing calls on skipped events.
Replay cannot predict how a fresh model response or a different feed would
change approvals. Compare actual timings separately on a private run.
