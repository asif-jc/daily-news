# Configure another region

A region is a folder of five files. Copy `assets/region-ireland/` to a folder outside the skill, edit the copy, then pass it to `setup --region FOLDER`. In an existing workspace, edit the same files in `.local/`.

| File | Change |
|---|---|
| `collector.toml` | The feeds. Give each a stable `id`, since its history is found by it, and one `publisher_family` per publisher. Mix local and world feeds |
| `evidence.toml` | The hosts that articles link to, which can differ from the feed's host. A host covers its subdomains. An unlisted one leaves only the feed's excerpt |
| `profile.json` | A new `id`, and the audience, inclusions and exclusions. Raise `version` on every later edit |
| `region.json` | Local section name, uppercase two-letter country code and IANA timezone |
| `history.json` | Leave it empty for a new region. Later, add published stories so that repeats are recognised |

Before adding a feed, open it and check that it answers over https and what hosts its items link to. Put no credentials in these files: they are saved with every run.

For routes other than `rss`, see the repository's `collector.example.toml` (`git ls-files '*collector.example.toml'` finds it).

The region controls the reader clock, local section, watch dates and morning schedule. The balanced policy keeps the historical key `nz` for the local allocation. Use `local` as a feed beat. Start a fresh workspace when changing regions.
