# Research: Request count and run time per target in `infrahubctl generator`

All findings refer to the `stable` branch at commit `39ba67c3`.

## R1. Where the counts come from

**Decision**: Count responses in a recorder, attached as `Config.custom_recorder`.

**Rationale**:

- Both clients pass every response to `self.config.custom_recorder.record(response)` (`infrahub_sdk/client.py:383-384`). The calls cover plain requests (`_request`, async and sync) and multipart uploads (`_request_multipart`).
- `Config.clone()` passes the same `custom_recorder` object to the clone (`infrahub_sdk/config.py:333-341`). `InfrahubOperation.__init__` clones the client (`infrahub_sdk/operation.py:28`), so requests from the generator's own client reach the same recorder.
- A check on this branch confirmed that assigning a new recorder to an existing `Config` passes validation and that `clone()` returns a config with the same recorder object.

**Alternatives considered**:

- An httpx event hook or transport: it would see every attempt, including retries, but needs a custom `requester` and does not reach the data-query client the CLI creates separately.
- Counting in `execute_graphql` only: it misses schema loading and other REST calls, which the issue asks to include.

## R2. How retries and failed connections show up

**Decision**: A retried request counts once. A request with no response is not counted. The documentation states both.

**Rationale**: `_request` calls `self._record(response)` once, after `self._retry_handler.asend(...)` returns (`infrahub_sdk/client.py:2013-2030`). The recorder therefore receives only the final response. Counting every attempt would need a change to the retry handler, which the issue does not ask for.

**Alternatives considered**: Recording inside the retry loop. Rejected because it changes what the existing JSON recorder writes (FR-010).

## R3. How to tell a GraphQL request from other requests

**Decision**: A request is a GraphQL request when its URL path ends in `/graphql` or `/graphql/<branch>`.

**Rationale**: `_graphql_url` builds `"{address}/graphql"` and adds `/{quote(branch_name, safe='')}` (`infrahub_sdk/client.py:489-500`). Quoting with `safe=''` encodes `/` in branch names, so the branch is always one path segment. Matching the end of the path also works when the server address has a path prefix. Query parameters such as `at` are in the query string, not the path.

**Counting rule**: Each recorded response adds one HTTP request. It also adds one GraphQL request when its path matches. One GraphQL query is never counted as two HTTP requests (FR-005).

**Alternatives considered**: Inspecting the request body for a `query` key. Rejected because it reads and parses every body.

## R4. Keeping an existing recorder working

**Decision**: The counting recorder wraps the recorder that was configured before it and forwards each response to it, after counting.

**Rationale**: With `INFRAHUB_RECORDER=json`, `Config` sets a `JSONRecorder` (`infrahub_sdk/config.py:324-331`). Replacing it would stop the JSON files (FR-010). The counter reads the URL before forwarding, because `JSONRecorder._set_url_host` can rewrite `response.request.url`.

## R5. Covering the data-query client

**Decision**: Add an optional `recorder` keyword argument to `execute_graphql_query()` and to `initialize_client_sync()`. The generator command passes its counting recorder to the data query. The async `initialize_client()` does not change: the command assigns the recorder to the async client's config after creating it.

**Rationale**: `execute_graphql_query` builds its own sync client with `initialize_client_sync()` (`infrahub_sdk/ctl/utils.py:149-168`). That client has its own `Config`, so it does not share the generator client's recorder. Without this change, the data query, which is one GraphQL request per target, would be missing from every count (FR-004). The new arguments are optional keyword arguments, so existing callers do not change. Constitution Principle I (async/sync parity) covers the public client classes, not these CLI helpers, so the async factory gets no argument it does not need.

**Alternatives considered**:

- Running the data query on the generator's async client. Rejected because it changes behavior for users who do not enable timings (FR-008).
- Adding the argument to `initialize_client()` as well. Rejected because nothing calls it with a recorder.

## R6. Thread safety

**Decision**: Protect the two counters with a `threading.Lock`.

**Rationale**: `InfrahubBatchSync` runs requests in a `ThreadPoolExecutor` (`infrahub_sdk/batch.py:108`), so several threads can call `record()` at once. Incrementing an integer is not atomic in Python, and the lock costs little compared with an HTTP request.

## R7. Attributing requests to a target

**Decision**: Reset the counter at the start of each target and read it at the end. Measure wall time with `time.perf_counter()` and round to milliseconds.

**Rationale**: The command runs targets one after another (`infrahub_sdk/ctl/generator.py:80-99`), so every response between reset and read belongs to the current target. The group lookup before the loop is outside every target (spec edge case).

## R8. Target label

**Decision**: For group members, use the member's display label, then its human-friendly ID, then its ID, whichever is present first. For a run with command-line variables, use the variables as `key=value` pairs joined with commas.

**Rationale**: `RelatedNode` exposes `display_label`, `hfid_str` and `id` (`infrahub_sdk/node/related_node.py`). A label from the member's data lets two runs be matched per target (SC-004).

## R9. Output format

**Decision**:

- `--timings` prints one line per target through the command's Rich console after the target finishes, for example `Timing  target=leaf1  time=1.234s  http_requests=12  graphql_requests=7  status=succeeded`.
- `--timings-json PATH` creates or truncates the file at the start and writes one JSON object per target, followed by a newline, and flushes it after each target. Keys: `generator`, `target`, `wall_time_seconds`, `http_requests`, `graphql_requests`, `succeeded`.
- The two options are independent. Either one turns on counting.

**Rationale**: Printing after each target keeps the line of a failed target visible before the command stops (FR-006). Writing to a file keeps generator output out of the JSON (spec assumption). The `generator` key lets one file hold runs of several generators if a script appends files.

## R10. Where the code lives

**Decision**:

- The counting recorder is a public class in `infrahub_sdk/recorder.py`, next to `NoRecorder` and `JSONRecorder`.
- Measuring a target and writing its line are CLI concerns in `infrahub_sdk/ctl/generator.py`.

**Rationale**: Constitution Principle III puts reusable logic in the SDK. The counting rules are the part other consumers would otherwise rebuild (spec User Story 3). Timing a block of code is two lines of standard library code and printing is presentation, so both stay in the CLI.
