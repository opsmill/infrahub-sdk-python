# Data model: Request count and run time per target

## `CountingRecorder` (SDK, `infrahub_sdk/recorder.py`)

A recorder that counts the responses a client and its clones record, and forwards each response to the recorder it wraps.

| Field | Type | Meaning |
|-------|------|---------|
| `inner` | `Recorder` | The recorder that received responses before counting was added. Defaults to `NoRecorder()`. |
| `http_requests` | `int` | Number of responses recorded since creation or the last `reset()`. |
| `graphql_requests` | `int` | Number of those responses whose request path ends in `/graphql` or `/graphql/<branch>`. |

Rules:

- `record(response)` adds 1 to `http_requests`, adds 1 to `graphql_requests` when the path matches, then calls `inner.record(response)`.
- The count is read before forwarding, because `JSONRecorder` can rewrite the request URL.
- `reset()` sets both counts to 0.
- Increments and `reset()` hold one `threading.Lock`.
- `graphql_requests <= http_requests` at all times.

## Target timing (CLI, `infrahub_sdk/ctl/generator.py`)

The values the command prints or writes for one target run. It exists only inside the command. It is not part of the SDK API.

| Field | Type | Meaning |
|-------|------|---------|
| `generator` | `str` | Name of the generator definition. JSON output only. |
| `target` | `str` | Member display label, else HFID, else ID. For a run with command-line variables, `key=value` pairs joined with commas. |
| `wall_time_seconds` | `float` | Time from the start of the target's run to its end, rounded to 3 decimals. |
| `http_requests` | `int` | `CountingRecorder.http_requests` at the end of the run. |
| `graphql_requests` | `int` | `CountingRecorder.graphql_requests` at the end of the run. |
| `succeeded` | `bool` | `True` when every step of the run finished without an exception. |

Lifecycle for each target:

1. Reset the counter and start the timer.
2. Run every step of the target: extract parameters, build the generator, query the data, load the schema, run the generator.
3. Stop the timer and read the counter in a `finally` block, so it runs on every exit, including `KeyboardInterrupt` and `asyncio.CancelledError`. A `succeeded` flag set as the last statement of the `try` block gives the status.
4. Print the line (`--timings`) and write the JSON line (`--timings-json`).
5. Do not catch the exception. It propagates unchanged after the `finally` block, so the command fails as it does today.
