# Implementation Plan: Request count and run time per target in `infrahubctl generator`

**Branch**: `iddocohen/feature-report-request-count-and-time-per-target` | **Date**: 2026-12-21 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `dev/specs/gh-1634-generator-timings/spec.md`

## Summary

Generator authors cannot view how many requests each target's run makes or how long it takes. The plan adds a `CountingRecorder` to `infrahub_sdk/recorder.py`. It counts every response that a client and its clones record, counts GraphQL requests by URL path, and forwards each response to the recorder it wraps. `infrahubctl generator` gets `--timings` (text line per target) and `--timings-json PATH` (JSON line per target). With either option, the command wraps the client's recorder in a `CountingRecorder`, passes it to the separate data-query client, and times and counts each target's run. Details: [research.md](research.md).

## Technical Context

**Language/Version**: Python, versions from `requires-python` in `pyproject.toml`

**Primary Dependencies**: httpx, pydantic v2, Typer (`AsyncTyper`), Rich. No new dependency.

**Storage**: One optional output file (JSON lines) at a path the user gives

**Testing**: pytest with `httpx_mock` for the recorder; the existing `CliHarness` in `tests/unit/ctl/test_generator.py` for the command

**Target Platform**: Any platform `infrahubctl` runs on

**Project Type**: Library with a CLI

**Performance Goals**: Counting adds one lock and two integer increments per response. No extra requests.

**Constraints**: Output and behavior unchanged without the options (FR-008). Existing recorder output unchanged (FR-010).

**Scale/Scope**: One new SDK class, two new CLI options, two optional keyword arguments on CLI helpers, tests, docs

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Principle | Result | How the plan meets it |
|-----------|--------|-----------------------|
| I. Async/sync parity | Pass | `CountingRecorder` is set on `Config`, which both clients use. Tests run it on both clients with `BothClients`. No client method is added. |
| II. Backward compatibility | Pass | Additions only: a new class and optional keyword arguments with defaults. No guaranteed surface changes. `infrahub_sdk.recorder` is a deep import, as for `JSONRecorder`, but the client guide documents `CountingRecorder`, so treat it as a surface to keep stable. |
| III. Layered architecture | Pass | Counting rules live in the SDK (`recorder.py`). The CLI only times, prints through Rich and writes the file. No `print()`, and the client still comes from `initialize_client()`. |
| IV. Type safety | Pass | All signatures typed. No new exception class: failures re-raise the original exception, and a file-open error is an `OSError` from the standard library, which `@catch_exception` reports. |
| V. Test-first | Pass | Tasks write failing tests before the code, assert exact counts, and cover both clients. |
| VI. Format and lint | Pass | `uv run invoke format lint-code` and `lint-docs` are phase checks. |
| VII. Documentation accuracy | Pass | `docs-generate` refreshes the CLI reference. The client guide gets a section with async and sync tabs that states the retry limit. |

Post-design re-check: Pass. No violations, so Complexity Tracking is empty.

## Project rules applied

| Source | Rule | How the plan honors it |
|--------|------|------------------------|
| `infrahub_sdk/ctl/AGENTS.md` | `@catch_exception`, `CONFIG_PARAM`, `initialize_client()`, Rich output, no `print()` | The `generator` command keeps its decorator and `CONFIG_PARAM`. Lines go through the module's Rich `Console`. |
| `dev/knowledge/cli-design-principles.md` | Output phrasing matches what happened | Status is `succeeded` or `failed` from whether the run raised. Counting adds no requests. |
| `dev/knowledge/cli-architecture.md` | Commands belong in the right group | The options extend the existing root `generator` command. No new command. |
| `dev/knowledge/doc-generation.md`, `docs/AGENTS.md` | Regenerate CLI docs, never edit them by hand; hand-written docs use async/sync tabs | `docs-generate` produces the CLI reference. The client guide section uses `Tabs`. |
| `.agents/rules/python-testing*.md`, `tests/AGENTS.md` | No `unittest.mock`; `httpx_mock` and `monkeypatch` only; `BothClients`; dataclass cases with `name`; `match=` on `pytest.raises`; exact assertions; no issue numbers in test names or docstrings; let `tests/conftest.py` own Rich settings | Test tasks follow these rules and extend the existing `CliHarness` stubs. |
| `.agents/rules/code-comments.md` | Few comments, no references to specs, tasks or issues | Stated in every implementation task. |
| `.agents/rules/infrahub-ci.md` | Suggest running Infrahub's CI for changes under `infrahub_sdk/` that Infrahub uses | Infrahub uses `infrahubctl` and `recorder.py`. The final report suggests the draft pull request in `opsmill/infrahub`. Opening it needs the user's approval. |
| `pyproject.toml` `[tool.towncrier]` | Release notes come from fragments in `changelog/` | Add `changelog/1634.added.md`. |
| User's minimalism ladder (memory) | Reuse before adding; add only what is needed | Reuses the `Recorder` protocol, `Config.clone()` sharing, `time.perf_counter`, `json`. Only the sync client factory gets a recorder argument. |

## Updates to project rules and knowledge

| File | Update needed | Reason |
|------|---------------|--------|
| `dev/knowledge/request-recording.md` (new) | Yes | Records facts this feature depends on that no file states: the client records only the final response of a retried request, `Config.clone()` shares the recorder, and `infrahubctl` commands query the data for generators, checks and transforms with a separate sync client (`execute_graphql_query`), and login and token refresh requests are recorded like any other request. Reuse when the options are added to `check` and `transform`. |
| `infrahub_sdk/ctl/AGENTS.md` | No | The feature follows its existing command pattern. |
| `tests/AGENTS.md`, `.agents/rules/*` | No | No new test pattern or rule. |
| `docs/AGENTS.md` | No | The feature follows its existing patterns. |
| `AGENTS.md` | No | No new command, dependency or boundary. |

## Project Structure

### Documentation (this feature)

```text
dev/specs/gh-1634-generator-timings/
├── spec.md
├── plan.md
├── research.md
├── data-model.md
├── quickstart.md
├── contracts/
│   ├── cli-generator-timings.md
│   └── counting-recorder.md
├── checklists/requirements.md
└── tasks.md                     # created by speckit-tasks
```

### Source Code (repository root)

```text
infrahub_sdk/
├── recorder.py                  # + CountingRecorder
└── ctl/
    ├── cli_commands.py          # generator command: + --timings, --timings-json
    ├── generator.py             # run(): counting, timing, output per target
    ├── client.py                # initialize_client_sync(): + recorder argument
    └── utils.py                 # execute_graphql_query(): + recorder argument

tests/unit/
├── sdk/test_recorder.py         # new: CountingRecorder on both clients
└── ctl/test_generator.py        # + timing tests; harness stubs accept the new arguments

tests/integration/test_infrahub_client.py  # + one counting test in the existing class

docs/docs/
├── infrahubctl/infrahubctl-generator.mdx   # regenerated
└── python-sdk/guides/client.mdx            # + section on counting requests

dev/knowledge/request-recording.md          # new
changelog/1634.added.md                     # new
```

**Structure Decision**: Single library project. The SDK change goes in the existing recorder module and the CLI change in the existing generator command, following `dev/knowledge/cli-architecture.md`.

## Test approach

**SDK counter** (`tests/unit/sdk/test_recorder.py`, new): `httpx_mock` and the `BothClients` fixture, parametrized over `standard` and `sync`. Cases as a dataclass with `name` first:

- one GraphQL query: 1 HTTP, 1 GraphQL
- one GraphQL query on a branch (`/graphql/<branch>`): 1 HTTP, 1 GraphQL
- one schema load: HTTP equals the number of schema requests, 0 GraphQL
- a request from `client.clone()`: counted by the same counter
- `reset()`: both counts back to 0
- a wrapped `JSONRecorder` with `INFRAHUB_RECORDER=json` settings: it still writes one file per response (FR-010)

**CLI** (`tests/unit/ctl/test_generator.py`): extend the existing `CliHarness` so responses reach the recorder.

- `StubClient` gets a real `Config(address="http://mock")`, so the command can wrap `client.config.custom_recorder`.
- The stub `_execute_graphql_query` accepts `recorder` and, when it is given, records one response for `POST http://mock/graphql/<branch>`.
- The stub `_initialize_client` keeps its signature.
- `RecordingGenerator.run` records a fixed number of responses through `client.config.custom_recorder` of the `client` passed to its constructor, for example one schema GET and two GraphQL POSTs, and can be told to raise for a chosen member.
- Responses are `httpx.Response(200, request=httpx.Request(method, url))`. No `unittest.mock`.
- Tests assert exact counts per target, the text line, the JSON lines, the failed line before the original error (`pytest.raises(..., match=...)`), and no lines without the options. Rich settings come from `tests/conftest.py`.

**Integration** (`tests/integration/test_infrahub_client.py`): add one test to the existing class that already holds the recorder test, so no new Infrahub instance starts. It runs one GraphQL query and one schema load against the real server and asserts the exact counts.

## Implementation phases

1. **SDK counting**: `CountingRecorder` and its tests.
2. **Data-query client**: `recorder` argument on `initialize_client_sync()` and `execute_graphql_query()`, with a test that the argument reaches the client config.
3. **Generator text output** (User Story 1): `--timings`, timing and counting per target, failed-target line.
4. **Generator JSON output** (User Story 2): `--timings-json`.
5. **Docs, knowledge and release note**: client guide section, `docs-generate`, knowledge file, changelog fragment.

Shared check after each phase: `uv run pytest tests/unit -q -x && uv run invoke lint-code`.

## Complexity Tracking

No violations.
