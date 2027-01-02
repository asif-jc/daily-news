![Daily News Engine. Feeds pass through a pixel printing press to a reader in an armchair.](docs/00-art/banner.svg)

# Daily News Engine

**Build a morning edition from the sources you trust.** Give the engine feeds, a reader profile and a model endpoint. Follow a story from its headline back to the evidence, or use the reviewed stories in your own application.

[Read the latest edition](https://asif-jc.github.io/daily-news/) · [Try the Codex skill](skills/daily-news/SKILL.md) · [See the architecture](ARCHITECTURE.md) · [Deploy your own](DEPLOY.md)

The hosted edition follows world affairs, markets and local politics, with a deeper look at AI, data and software. Change the mix in five small files. The example takes you from Irish news and business feeds to a private edition.

## A morning in the engine

```mermaid
flowchart LR
  A[Feeds and posts] --> B[Collect and date]
  B --> C[Retrieve evidence]
  C --> D[Group reports by event]
  D --> E[Select, write and review]
  E --> F[Web reader]
  E --> G[Email]
  E --> H[Your app]
```

Imagine a research paper appears on Hugging Face, a developer shares the implementation on GitHub and a subreddit debates the benchmark. Grouping can connect the reports. The writer can cite the paper for the result and identify the discussion as commentary. If the review cannot support the claim, the story can be withheld.

## Pick your inputs

![RSS, Reddit, X, GitHub and Hugging Face](docs/00-art/sources.svg)

| Source | What reaches the engine | Route |
|---|---|---|
| <img src="docs/00-art/01-rss.svg" width="18" alt=""> RSS and Atom | Newspapers, blogs, public newsletters, agency releases | `rss` |
| <img src="docs/00-art/02-reddit.svg" width="18" alt=""> Reddit | New posts and sampled replies from a community | `reddit` |
| <img src="docs/00-art/03-x.svg" width="18" alt=""> X | Public posts from a named account | `x` |
| <img src="docs/00-art/04-github.svg" width="18" alt=""> GitHub | Release notes for a package or trending repositories | `github_releases`, `github_trending` |
| <img src="docs/00-art/05-huggingface.svg" width="18" alt=""> Hugging Face | Daily papers | `hugging_face_papers` |
| Hacker News | Ranked links and discussions via Algolia | `hacker_news` |
| US Bureau of Labor Statistics | Inflation data | `bls_cpi` |
| Snowflake | Platform release notes | `snowflake_releases` |

[Source templates](deploy/01-config/collector.example.toml) · [Test a new feed](docs/01-inputs/trial.md) · [Diagnose missing coverage](docs/01-inputs/health.md)

Social routes sample visible listings. Access challenges, expired sessions and short listings can leave gaps. Start with feeds, then add [browser collection](docs/01-inputs/collector.md) where permitted. Collection works without an AI model.

## Try it locally

<img src="docs/00-art/07-python.svg" width="20" alt=""> Python 3.11+ · <img src="docs/00-art/06-postgresql.svg" width="20" alt=""> PostgreSQL · OpenAI-compatible chat endpoint for analysis and writing

Use a fresh checkout on macOS or Linux. These commands create a private workspace. The database and model stay offline during setup.

```sh
git clone https://github.com/asif-jc/daily-news.git
cd daily-news
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
python skills/daily-news/scripts/daily_news_local.py setup .
news-check .local
```

**With Codex** install the [daily-news skill](skills/daily-news/SKILL.md) from this checkout. The link keeps the skill alongside the engine version you installed.

```sh
mkdir -p ~/.agents/skills
ln -s "$PWD/skills/daily-news" ~/.agents/skills/daily-news
```

Start a new session and try this request.

> $daily-news Check my local edition. Show me which publishers I can retrieve, then help me add a science feed and prioritise applied research. Stop before downloading anything.

**With the CLI** create an empty PostgreSQL database named `news`. Set the database URL, model URL and model name in the ignored `.env`. Run the same checks and collect your first batch.

```sh
python skills/daily-news/scripts/daily_news_local.py validate .
news-collect --schema test_ireland run --config .local/collector.toml
```

Keep the returned `batch_id`. [Continue from evidence to a local HTML edition](DEPLOY.md#build-a-private-edition). No GitHub credentials, email account or scheduler are needed for a local export. Your model provider may charge for requests.

## Make it yours

Add a block to `.local/collector.toml`. Keep its ID stable so later runs can recognise repeats.

```toml
[[sources]]
id = "bbc-science"
route = "rss"
url = "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml"
publisher_family = "bbc"
beats = ["science"]
limit = 25
```

| In `.local/` | Decision |
|---|---|
| [collector.toml](skills/daily-news/assets/region-ireland/collector.toml) | Which listings to read and how far back to look |
| [evidence.toml](skills/daily-news/assets/region-ireland/evidence.toml) | Which publishers may be visited for full text |
| [region.json](skills/daily-news/assets/region-ireland/region.json) | Local section, country code and clock |
| [profile.json](skills/daily-news/assets/region-ireland/profile.json) | Audience, interests, exclusions and [time-limited watches](docs/02-editorial/events.md) |
| [history.json](skills/daily-news/assets/region-ireland/history.json) | What your reader has already seen |
| [selection.json](docs/02-editorial/selection.md) · optional | Target length, topic weights and soft limits on concentration |

To follow science more closely, raise its weight and describe what counts as a useful finding in the profile. Increase the profile version after edits. A weight gives qualified stories priority. It cannot make an unsupported story pass review.

## Build on the engine

Use [public_snapshot](docs/02-editorial/stories.md) to feed your own renderer. Keep raw passages and model responses private. PostgreSQL retains intermediate results so you can [resume interrupted work](docs/03-delivery/recovery.md) and compare how much each source contributes.

[Architecture](ARCHITECTURE.md) · [Deployment](DEPLOY.md) · [Model settings](docs/02-editorial/model.md) · [Publication](docs/03-delivery/publishing.md)

## Licence

The engine code is available under the [MIT License](LICENSE). Published articles, third-party content, logos and trademarks are excluded. Their respective owners retain their rights.

## Credits

Built by **Asif**, **Chino Labs** and **Indie Robot**.

Inspired by [Horizon](https://github.com/Thysrael/Horizon). Service icons from [Simple Icons](https://simpleicons.org/). Product names and marks belong to their respective owners. Linked reporting remains with its publishers.
