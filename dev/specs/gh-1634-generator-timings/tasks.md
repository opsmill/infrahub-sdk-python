---
description: "Task list for request count and run time per target in infrahubctl generator"
---

# Tasks: Request count and run time per target in `infrahubctl generator`

**Input**: Design documents from `dev/specs/gh-1634-generator-timings/`

**Prerequisites**: [plan.md](plan.md), [spec.md](spec.md), [research.md](research.md), [data-model.md](data-model.md), [contracts/](contracts/), [quickstart.md](quickstart.md)

**Tests**: Required by constitution Principle V. Each implementation task writes its tests in the same task, test first.

**Execution**: A worker runs one task at a time with a budget of about 12k tokens of context growth and 16 tool calls, and a supervisor reviews each attempt. The indented lines under each task are part of it: they list the files, the rules and the evidence the supervisor accepts.

**Rules for every task** (from `AGENTS.md`, `.agents/rules/`, `dev/knowledge/`, `tests/AGENTS.md`):

- Type hints on every signature. No `# ty: ignore`; use `# type: ignore[<code>]` only with a reason.
- Comments only for a reason the code cannot show. Never mention specs, tasks, plans, tickets or issue numbers in code, comments, docstrings or test names.
- Tests: no `unittest.mock`; use `httpx_mock` and `monkeypatch` only. No `@pytest.mark.asyncio`. Parametrized cases are dataclasses with `name` first and keyword construction. `pytest.raises` always has `match=`. Assert exact values.
- CLI: Rich console output only, no `print()`. Keep `@catch_exception` and `CONFIG_PARAM`.
- Run `uv run invoke format` on changed Python files before reporting.
- Do not commit. Leave changes in the worktree.

## Format: `[ID] [P?] [Story] Description`

- **[P]**: Can run in parallel (different files, no dependencies)
- **[Story]**: Which user story this task belongs to (US1, US2, US3)

---

## Phase 1: Foundational — SDK counting and the data-query client

**Purpose**: The counter and the way it reaches every client. Blocks all user stories.

- [X] T001 Add `CountingRecorder` to `infrahub_sdk/recorder.py` with tests in new `tests/unit/sdk/test_recorder.py`
    Contract: `dev/specs/gh-1634-generator-timings/contracts/counting-recorder.md`. Data model: `data-model.md`, section `CountingRecorder`.
    Behavior: `__init__(self, inner: Recorder | None = None)`, default inner `NoRecorder()`; attributes `http_requests: int` and `graphql_requests: int` start at 0; `record(response)` adds 1 to `http_requests`, adds 1 to `graphql_requests` when `response.request.url.path` ends in `/graphql` or `/graphql/<one segment>`, then calls `inner.record(response)`; count before forwarding, because `JSONRecorder` can rewrite the URL; `reset()` sets both to 0; one `threading.Lock` guards increments and reset. Short class docstring: retried requests count once, because the client records only the final response.
    Tests first, run them red, then implement. Use `httpx_mock` and the `clients` fixture (`BothClients`, `tests/unit/sdk/conftest.py`) parametrized over `standard` and `sync`. Cases: one GraphQL query on `/graphql` (1, 1); one on `/graphql/branch1` (1, 1); one non-GraphQL GET such as a schema request (1, 0); a request from `client.clone()` is counted by the same counter; `reset()` gives (0, 0); a wrapped `JSONRecorder(directory=str(tmp_path))` still writes one file per response.
    Evidence: the red run, then `uv run pytest tests/unit/sdk/test_recorder.py -q` passing, with verbatim result lines.

- [X] T002 Add an optional `recorder` argument to `initialize_client_sync()` in `infrahub_sdk/ctl/client.py` and `execute_graphql_query()` in `infrahub_sdk/ctl/utils.py`, with tests in `tests/unit/ctl/test_client.py` and `tests/unit/ctl/test_utils.py`
    Research: `research.md` R5. Signatures: `initialize_client_sync(..., recorder: Recorder | None = None)` and `execute_graphql_query(..., recorder: Recorder | None = None)`, keyword arguments with default `None`. When `recorder` is given, `_define_config` sets `custom_recorder` to it; `execute_graphql_query` passes it to `initialize_client_sync`. When it is `None`, behavior is unchanged. Do not change `initialize_client()`.
    Tests: `initialize_client_sync(recorder=counter).config.custom_recorder is counter`; without the argument the recorder is the default; `execute_graphql_query(..., recorder=counter)` with `httpx_mock` serving the GraphQL response leaves `counter.graphql_requests == 1`. Read the existing tests in those files first and follow their setup (settings, `render_query`, monkeypatch).
    Evidence: `uv run pytest tests/unit/ctl/test_client.py tests/unit/ctl/test_utils.py -q` passing.

**Checkpoint**: The counter works on both clients and reaches the data-query client.

---

## Phase 2: User Story 1 — View run time and request counts for each target (Priority: P1) 🎯 MVP

**Goal**: `infrahubctl generator <name> --timings` prints one line per target.

**Independent Test**: The CLI tests in `tests/unit/ctl/test_generator.py` show one line per member with exact counts, a failed line before the original error, and no lines without the option.

- [X] T003 [US1] Extend the test harness in `tests/unit/ctl/test_generator.py` so stubbed runs produce recorded responses
    Plan: `plan.md`, section "Test approach", CLI part. Changes: `StubClient.__init__` sets `self.config = Config(address="http://mock")`; `CliHarness._execute_graphql_query` accepts `recorder: Recorder | None = None` and, when given, calls `recorder.record(...)` once with `httpx.Response(200, request=httpx.Request("POST", "http://mock/graphql/main"))`; `RecordingGenerator.__init__` keeps the `client` it receives, and `run` records one GET to `http://mock/api/schema` and two POSTs to `http://mock/graphql/main` through `client.config.custom_recorder`; add a harness field, for example `fail_for: set[str]`, that makes `run` raise `ValueError("generator failed")` for a member whose params match.
    Do not change the command code in this task. Existing tests must keep passing with their assertions unchanged (spec SC-005).
    Evidence: `uv run pytest tests/unit/ctl/test_generator.py -q` passing with the same number of tests as before.

- [X] T004 [US1] Write failing tests for `--timings` in `tests/unit/ctl/test_generator.py`
    Contract: `contracts/cli-generator-timings.md`. Extend `run_cli` to pass `timings` and capture the module console output (patch `generator_module` console or pass a `Console(file=StringIO(), width=1000, no_color=True, force_terminal=False)` as `tests/AGENTS.md` describes).
    Tests: two members give two lines, each `Timing  target=<label>  time=<n.nnn>s  http_requests=4  graphql_requests=3  status=succeeded` (1 data query + 1 schema GET + 2 GraphQL POSTs; check the `time=` part with a regex); a run with command-line variables gives one line with `target=key=value` labels joined by commas; with `fail_for` on the second member, the output has a `succeeded` line, then a `failed` line, and the run raises `ValueError` (`match="generator failed"`); without `--timings` no line contains `Timing`. If the stubs do not record the schema load `generator._init_client.schema.all`, adjust expected counts to what the harness records and say so.
    Evidence: the new tests fail for the expected reason (option or output missing); the existing tests still pass.

- [X] T005 [US1] Implement `--timings` in `infrahub_sdk/ctl/cli_commands.py` and `infrahub_sdk/ctl/generator.py` so the T004 tests pass
    Contract: `contracts/cli-generator-timings.md`. Data model: `data-model.md`, "Target timing" lifecycle. Research: R7, R8, R9.
    `cli_commands.generator` gets `timings: bool = typer.Option(False, "--timings", help=...)` with the help text from the contract, and passes it to `run_generator`. In `generator.run`: when timings is on, after `client = initialize_client(branch=branch)`, set `counter = CountingRecorder(inner=client.config.custom_recorder)` and `client.config.custom_recorder = counter`, and pass `recorder=counter` to every `execute_graphql_query` call. Per target: `counter.reset()`, `start = time.perf_counter()`, then in `try` run every step of that target (extract params, build generator, query data, load schema, run generator) with `succeeded = True` as the last statement, and in `finally` print the line with `console.print(..., markup=False, highlight=False, soft_wrap=True)`. Do not catch the exception. Label: member display label, else `hfid_str`, else `id`; for variables, `key=value` joined with commas. Wall time rounded to 3 decimals. When timings is off, the code path and output are unchanged.
    Evidence: `uv run pytest tests/unit/ctl/test_generator.py -q` all passing; `uv run invoke lint-code` passing.

**Checkpoint**: User Story 1 works on its own.

---

## Phase 3: User Story 2 — Write one JSON line per target for scripts (Priority: P2)

**Goal**: `--timings-json PATH` writes one JSON object per target.

**Independent Test**: Parse the file written in the CLI tests and compare each object with the expected values.

- [X] T006 [US2] Write failing tests for `--timings-json` in `tests/unit/ctl/test_generator.py`
    Contract: `contracts/cli-generator-timings.md`, "JSON line". Use `tmp_path`. Tests: two members give two lines, each parsed with `json.loads` to exactly the keys `generator`, `target`, `wall_time_seconds`, `http_requests`, `graphql_requests`, `succeeded`, in that order, with the same counts as T004; with `fail_for` on the second member, the file has two lines and the second has `"succeeded": false`, and the run raises `ValueError` (`match="generator failed"`); an empty target group leaves the file existing and empty; an existing file at the path is replaced; `--timings-json` without `--timings` prints no `Timing` line.
    Evidence: new tests fail for the expected reason; all other tests pass.

- [X] T007 [US2] Implement `--timings-json` in `infrahub_sdk/ctl/cli_commands.py` and `infrahub_sdk/ctl/generator.py` so the T006 tests pass
    `timings_json: Path | None = typer.Option(None, "--timings-json", help=...)` with the contract's help text. Either option turns on counting. Open the file for writing with `encoding="utf-8"` once, at the start of the command before any target runs, inside a `with` block; write `json.dumps(record) + "\n"` and `flush()` in the same `finally` that prints the text line. Reuse one helper that builds the record for both outputs; do not duplicate the counting code.
    Evidence: `uv run pytest tests/unit/ctl/test_generator.py -q` all passing; `uv run invoke lint-code` passing.

**Checkpoint**: User Stories 1 and 2 both work.

---

## Phase 4: User Story 3 — Count requests in a custom script with the same rules (Priority: P3)

**Goal**: SDK users can use `CountingRecorder` and its numbers match a real server.

**Independent Test**: The integration test passes against a real Infrahub; the guide shows async and sync usage.

- [X] T008 [P] [US3] Add one counting test to `TestInfrahubNode` in `tests/integration/test_infrahub_client.py`
    Rules: `.agents/rules/python-testing-integration.md`. Do not construct a client by hand: use `cloned = client.clone()`, then `counter = CountingRecorder()` and `cloned.config.custom_recorder = counter`. Run one `cloned.execute_graphql(query="query { BuiltinTag { edges { node { id } } } }")` and assert `counter.graphql_requests == 1`; then `counter.reset()`, run `await cloned.schema.all(refresh=True)` (check the signature) and assert `counter.graphql_requests == 0` and `counter.http_requests` equals the exact number observed. If a login or refresh request is counted, assert the exact total and explain it in one short comment.
    Evidence: `uv run pytest tests/integration/test_infrahub_client.py -k <new test name> -q` passing against the testcontainer (Docker is available), verbatim result lines.

- [X] T009 [P] [US3] Add a section "Count the requests a client makes" to `docs/docs/python-sdk/guides/client.mdx`
    Rules: `docs/AGENTS.md`. Async and sync examples in `<Tabs>`/`<TabItem>` as the page already does. Content from `contracts/counting-recorder.md`: create the counter, pass it as `custom_recorder` or wrap an existing recorder with `inner=`, read `http_requests` and `graphql_requests`, `reset()`. State that clones share the counter, a retried request counts once, login and token refresh requests are counted, and a request with no response is not counted. Mention `infrahubctl generator --timings` in one sentence. Plain, neutral language; describe only behavior that exists.
    Evidence: `uv run invoke lint-docs` passing.

**Checkpoint**: All user stories work.

---

## Phase 5: Polish & Cross-Cutting Concerns

- [X] T010 Regenerate the CLI reference and add the release note and knowledge note
    Run `uv run invoke docs-generate` and keep the changed `docs/docs/infrahubctl/infrahubctl-generator.mdx` (never edit it by hand). Create `changelog/1634.added.md` with one sentence for users: `infrahubctl generator` accepts `--timings` and `--timings-json` to report run time and HTTP and GraphQL request counts per target, and `CountingRecorder` counts the requests a client makes. Create `dev/knowledge/request-recording.md` with the facts listed in `plan.md`, section "Updates to project rules and knowledge", each with its file and line reference, in plain short sentences.
    Evidence: `uv run invoke docs-validate` and `uv run invoke lint-docs` passing; the generated page lists `--timings` and `--timings-json`.

- [X] T011 Run the full local checks from `dev/specs/gh-1634-generator-timings/quickstart.md`, section 2
    Run `uv run pytest tests/unit -q`, `uv run invoke format lint-code`, `uv run invoke docs-validate`, `uv run invoke lint-docs`. Fix only failures caused by this feature's changes and list any you fix.
    Evidence: verbatim final result line of each command.

---

## Dependencies & Execution Order

- **Phase 1** (T001, T002): no dependencies. T002 uses the `Recorder` type from `infrahub_sdk/recorder.py` but not `CountingRecorder` itself, except in its tests, so run T001 first.
- **Phase 2** (US1): needs Phase 1. T003 → T004 → T005 in order (same file).
- **Phase 3** (US2): needs T005 (same files, shared per-target block).
- **Phase 4** (US3): T008 and T009 need only T001 and can run in parallel with each other.
- **Phase 5**: needs all earlier phases.

## Parallel Opportunities

- T008 and T009 touch different files and need only T001.
- All other tasks touch shared files (`test_generator.py`, `generator.py`, `cli_commands.py`), so they run one after another.

## Implementation Strategy

1. Phase 1, then Phase 2: the MVP. An author can run `--timings`.
2. Phase 3: scripts can compare runs.
3. Phase 4: SDK users and a real-server check.
4. Phase 5: generated docs, release note, knowledge note, full checks.

Shared phase check after each phase: `uv run pytest tests/unit -q -x -p no:cacheprovider && uv run invoke lint-code`.
