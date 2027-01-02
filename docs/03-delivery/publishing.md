# Publish an edition and email it

[Back to the project](../../README.md) · [The stories](../02-editorial/stories.md)

Publishing is the sixth component of the pipeline. It renders the `public_snapshot` of one approved [edition](../02-editorial/stories.md#the-edition) for the web and for an email to the owner. Production can send the approved export through the existing GitHub Pages workflow.

## Run and resume

```sh
news-publish export EDITION_ID
# In a production-enabled runtime:
news-publish deploy EDITION_ID
news-publish verify EDITION_ID
news-publish send EDITION_ID
news-publish received EDITION_ID
```

`news-publish resume EDITION_ID` finishes an interrupted publication. It does `verify` and then `send`, and neither repeats what is recorded: an edition that is already public is not downloaded again, and an email that was accepted, or may have been sent, is not sent again. Export and deploy the edition first.

`EDITION_ID` is the writing ID. Each command prints the status of the edition, and `news-publish show EDITION_ID` prints only that. A command ends with code 2 when its step was not done, and can be run again.

| Setting | Holds |
|---|---|
| `NEWS_DEPLOY_PAGES` | Set to `1` only on the approved production publisher |
| `NEWS_PUBLISH_CHECKOUT` | Private path to a Git checkout of the repository with write access |
| `NEWS_PUBLIC_URL` | The https address of the Pages site, which can be a staged one |
| `NEWS_EMAIL_ADDRESS` | The owner's Gmail address. It is the sender and the only recipient |
| `NEWS_EMAIL_APP_PASSWORD` | A Gmail app password for it |

Set them in the ignored `.env`.

## The release

| File | Holds |
|---|---|
| `index.html` | The edition, and links to every edition that was published before |
| `archive/EDITION_ID.html` | The page of this edition, and of each published one. A story is at `#story-EVENT_ID` |
| `release.json` | The manifest: `edition_id`, `cutoff_at` (the end of the collection window), `generated_at` (when the writing finished), the number of `stories`, and the SHA-256 of each page |

`export` refuses an edition without stories, and a page with a private address or path. `deploy` verifies the exported files against the retained edition, preserves validated archive and asset paths from the previous release, scans for secrets, and pushes a site-only commit. For a push interrupted after it reached main, retrying the same edition records the existing commit.

`verify` downloads every file from the site and compares its SHA-256 with the export. Only when all are the same does the edition become `public_edition_id`, the recorded public state. Until then the previous one stays recorded, and `send` refuses. When another edition was published after the export, export again, so that its page is kept. An edition that was already verified at this address is not downloaded again. When `NEWS_PUBLIC_URL` has changed since, `verify` refuses and names the address where it was verified.

## The email

The email has the whole edition as HTML and as plain text, with absolute links to the verified page. There is one delivery for each edition and recipient, and every attempt sends the same Message-ID.

| Outcome | Meaning | `send` again |
|---|---|---|
| `accepted` | Gmail took the message. That is no proof that it arrived | Sends nothing |
| `rejected` | Gmail refused it, or could not be reached | Sends it |
| `uncertain` | The connection failed during the sending, or the command was interrupted | Refuses until it is reconciled |

For an uncertain one, search Sent mail for `rfc822msgid:` and the `message_id`, and record what you found. `rejected` means that it was not sent.

```sh
news-publish reconcile EDITION_ID accepted
news-publish reconcile EDITION_ID rejected
```

`received` records that you saw the email in the inbox, as `inbox_verified_at`.

The recipient is only in the table `deliveries`, in the collector's schema. The status and the messages never name it. Keep that table and `.local/` private.

## Test

```sh
python -m pytest tests/delivery/test_publish.py tests/curation/test_stories.py tests/operations/test_recovery.py
```

The tests use a fake site and a fake sender. They need the same database as the collector's tests.
