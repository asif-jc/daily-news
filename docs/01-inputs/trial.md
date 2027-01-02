# Trial Candidate Sources

Use a separate, private registry and the same environment as [the collector](../01-inputs/collector.md).
Only enable public RSS, explicit X profiles and subreddit listings that you have checked.
Use a synthetic entry like this as the template for a private file.

```toml
[[sources]]
id = "example"
route = "rss"
url = "https://example.org/news.xml"
publisher_family = "example"
medium = "news"
beats = ["energy"]
cadence_hours = 24
limit = 30
```

Run the first command once. Allow enough time for new items while the previous
listing is likely to overlap, then run the second. Keep one process per trial.

```sh
python -m daily_news.trial --config .local/candidates.toml --trial first --pass 1
python -m daily_news.trial --config .local/candidates.toml --trial first --pass 2
```

Rerunning a pass reuses its completed samples, including errors. A challenge
stops further requests. Inspect the browser and restore access manually before
starting a fresh trial under a new name. Changing registry values also requires
a new name. No automatic retries, model calls, database writes, follows,
publication or schedule changes occur.

Read `.local/trials/first/comparison.json` privately. Each source includes the
two durations, row and duplicate counts, date quality, body and link presence,
and up to three examples per pass prioritising problem rows. Shared, new and
missing counts use unique IDs. A missing ID may simply have scrolled away.
Two shared IDs are stronger evidence than a single pinned post. Even a
successful browser capture is a bounded sample. The X adapter retains authored
status links and excludes other authors' reposts. It cannot count excluded
reposts or establish who originated a quoted claim.

## Promotion Checklist

- Inspect both checkpoints against the original listing. Confirm attribution,
  canonical URLs and publication dates. Check the oldest visible item, compare
  changed authors or destinations and investigate repeated or unstable IDs.
- Inspect the sampled titles. Body or link presence is only a preliminary signal.
  Verify that useful evidence is accessible, independently attributable and
  relevant. Record false positives, gaps, sponsorship and runtime privately.
- Treat errors and sparse samples as unresolved until checked. Keep specialist
  data feeds pending until access, release dates, units and corrections are
  verified independently.
- Both report outcomes require human review. The trial never adds a source to
  the live registry. Retain the previous configuration for rollback.
