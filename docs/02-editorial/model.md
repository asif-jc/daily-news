# Ask the model for a JSON object

[Back to the project](../../README.md) · [The evidence](../01-inputs/evidence.md)

The model client is the shared way for the pipeline's stages to use a model. It sends one request to an OpenAI-compatible server, checks the form of the answer, and keeps a private record of every attempt. Each stage owns its prompt and its validation.

## Configure

Set `NEWS_LLM_BASE_URL` and `NEWS_LLM_MODEL` in the ignored `.env`. `NEWS_LLM_API_KEY`, `NEWS_LLM_TIMEOUT_SECONDS` (300 for each attempt), `NEWS_LLM_QUEUE_TIMEOUT_SECONDS` (1200 for the wait for a turn) and `NEWS_LLM_REASONING_EFFORT` are optional. Without a reasoning effort, the request asks the server's chat template to switch reasoning off.

## Use it from code

```python
from daily_news.curation.model import ModelError, complete_json

def needs_title(answer):
    if "title" not in answer:
        raise ValueError("there is no title")

answer = complete_json(
    dsn, "headline", messages, needs_title, run_id=evidence_id, item_id=part_id, prompt_version="v1"
)
```

`run_id` is a UUID. The result is the JSON object, once the validation accepts it. Validation refuses an answer with a `ValueError`. Any other outcome raises `ModelError` with one of these in `outcome`:

| Outcome | Meaning | Tried again |
|---|---|---|
| `queue_timeout` | Other calls kept the turn too long; no request was sent | No |
| `timeout` | No whole response in time | Yes |
| `transport` | A connection or HTTP problem, or a response that is not a chat completion | Connection problems, HTTP 429 and temporary server errors |
| `truncated` | The model did not finish normally; `finish_reason` says why | No |
| `invalid_json` | The text is not JSON, or is nested too deeply to read | No |
| `not_an_object` | The JSON is a list or a single value | No |
| `failed_validation` | The caller's validation refused the object, or it is nested too deeply to check | No |

A call makes at most three attempts. Calls take turns across every process that uses the same database, and a call keeps its turn while it waits to try again. So validation must not call the model itself.

`ask` takes the prompt and the request instead of `messages`, and makes a second call with what was wrong when an answer is `truncated`, `invalid_json`, `not_an_object` or `failed_validation`. The stages use it.

With the default limits, one call can keep its turn for 16 minutes: three attempts of 300 seconds and two waits of 30. The 20 minutes a call waits for its turn outlast one such call, but not several in a row. Raise `NEWS_LLM_QUEUE_TIMEOUT_SECONDS` with `NEWS_LLM_TIMEOUT_SECONDS`, or when many calls wait together.

## Inspect

Each attempt is a row in `model_attempts`, in the collector's schema:

```sql
SELECT * FROM collector.model_attempts WHERE run_id = 'RUN_ID' ORDER BY started_at;
```

It holds the task, run and item IDs, prompt version, model, `outcome`, `detail`, `finish_reason`, `elapsed_ms` and the token counts when the server gives them. `call_id` joins the attempts of one call. `retry` is `scheduled` when another attempt follows and `exhausted` when none is left. An empty `outcome` means the attempt was interrupted. `elapsed_ms` leaves out the wait for a turn, which has its own table. Prompts and answers are not saved, but `detail` can quote an answer when the validation's message does. Keep the table private.

Each call's wait for its turn is a row in `model_queue`, also when it was short:

```sql
SELECT * FROM collector.model_queue WHERE run_id = 'RUN_ID' ORDER BY started_at;
```

It holds the task, run and item IDs, `waited_ms`, and an `outcome` of `acquired` or `queue_timeout`. An empty `outcome` means the call is still waiting or was interrupted. `call_id` joins the call's attempts; after a `queue_timeout` there are none. Keep this table private too.

## Test

```sh
python -m pytest tests/curation/test_model.py
```

The tests use a fake HTTP transport, and the same database as the collector's tests.
