# Implementation report: run time and request counts per target in `infrahubctl generator`

- Feature: [opsmill/infrahub-sdk-python#1634](https://github.com/opsmill/infrahub-sdk-python/issues/1634)
- Spec directory: `dev/specs/gh-1634-generator-timings`
- Base commit: `88eb89b43330711acbaf837c3aef3029d37e1527`
- Head commit: `4792100d` (before this report)
- Status: DONE. All 11 tasks are ticked, every new or modified test has a local pass, and a full review took place.

## Chunk-by-chunk ledger

The chunk phase ran the budgeted-implement v0.2.0 runner. A Codex worker made each attempt and Claude reviewed it. Each task had at most 5 attempts. After each phase, the runner ran `uv run pytest tests/unit -q -x -p no:cacheprovider && uv run invoke lint-code`, then a phase gate. All 5 phase gates were accepted.

| Chunk | Tasks | Accepted | Partial | Failed | Attempts | Commit | Lint and format |
|-------|-------|----------|---------|--------|----------|--------|-----------------|
| T001 `CountingRecorder` and its tests | 1 | 1 | 0 | 0 | 4 | `db9515c0` | `format lint-code` passed |
| T002 `recorder` argument on the CLI client helpers | 1 | 1 | 0 | 0 | 1 | `db9515c0` | format and ruff passed |
| T003 test harness for `infrahubctl generator` | 1 | 1 | 0 | 0 | 1 | `e247c4cb` | format and ruff passed |
| T004 failing tests for `--timings` | 1 | 1 | 0 | 0 | 1 | `e247c4cb` | format and ruff passed |
| T005 `--timings` | 1 | 1 | 0 | 0 | 1 | `e247c4cb` | `lint-code` passed |
| T006 failing tests for `--timings-json` | 1 | 1 | 0 | 0 | 1 | `467cdd8b` | format and ruff passed |
| T007 `--timings-json` | 1 | 1 | 0 | 0 | 1 | `467cdd8b` | `lint-code` passed |
| T008 integration test against a real Infrahub | 1 | 1 | 0 | 0 | 1 | `616fd2e2` | format and ruff passed |
| T009 guide section in `client.mdx` | 1 | 1 | 0 | 0 | 1 | `616fd2e2` | rumdl and Vale passed on the guide; `lint-docs` failed on the critique file |
| T010 CLI reference, release note, knowledge note | 1 | 1 | 0 | 0 | 1 | `e0cb7f0a` | `docs-validate` passed; `lint-docs` failed on the critique file |
| T011 full local checks | 1 | 1 | 0 | 0 | 2 | `e0cb7f0a` | see below |

Decisions the chunks flagged:

- T001: attempts 1 and 2 ran out of the 12,000-token budget before they finished. Attempt 3 was interrupted when the runner was restarted with a larger budget. Attempt 4 ran with 100,000 tokens and used 7,181. From T002 on, the budget was 40,000 tokens and 30 tool calls.
- T011: attempt 1 reported before its checks finished, so it was retried. Attempt 2 reported `docs-validate` failing on the uncommitted generated page, which passed once committed. It also reported `lint-docs` failing on the critique file. The supervisor accepted these as not caused by the feature.

The other commits of the run are `04269b8e` (ledger base commit), `95fb13f4` (ledger run setup), `bd190b20` (review fix) and `4792100d` (critique formatting).

## Tasks not completed and missing evidence

None. All tasks in `tasks.md` are ticked, and no test is missing local-pass evidence.

## Local-pass evidence

| Test id | Type (unit/integration/e2e) | Run command | Passed at (ISO 8601) | Environment context | Verbatim pass line |
|---------|-----------------------------|-------------|----------------------|---------------------|--------------------|
| tests/unit/sdk/test_recorder.py (all cases) | unit | `uv run pytest tests/unit/sdk/test_recorder.py` | 2026-12-21T14:25:25Z | macOS, Codex worker sandbox, uv | `12 passed in 0.14s` |
| tests/unit/sdk/test_recorder.py::test_count_graphql_requests[standard-branch-with-slash] | unit | `uv run pytest "tests/unit/sdk/test_recorder.py::test_count_graphql_requests" -q -p no:cacheprovider` | 2026-12-21T14:42:39Z | macOS, Python 3.13.12 via uv | `6 passed in 0.08s` |
| tests/unit/sdk/test_recorder.py::test_count_graphql_requests[sync-branch-with-slash] | unit | `uv run pytest "tests/unit/sdk/test_recorder.py::test_count_graphql_requests" -q -p no:cacheprovider` | 2026-12-21T14:42:39Z | macOS, Python 3.13.12 via uv | `6 passed in 0.08s` |
| tests/unit/ctl/test_client.py, tests/unit/ctl/test_utils.py (new cases) | unit | `uv run pytest tests/unit/ctl/test_client.py tests/unit/ctl/test_utils.py -q` | 2026-12-21T14:07:18Z | macOS, Codex worker sandbox, uv | `31 passed in 0.10s` |
| tests/unit/ctl/test_generator.py (`--timings` and `--timings-json` cases) | unit | `uv run pytest tests/unit/ctl/test_generator.py -q` | 2026-12-21T14:20:51Z | macOS, Codex worker sandbox, uv | `16 passed, 4 warnings in 0.15s` |
| tests/integration/test_infrahub_client.py::TestInfrahubNode::test_count_graphql_and_schema_requests | integration | `uv run pytest tests/integration/test_infrahub_client.py -k test_count_graphql_and_schema_requests -q` | 2026-12-21T14:24:13Z | macOS, Infrahub Docker testcontainer | `1 passed, 33 deselected in 83.95s (0:01:23)` |
| tests/unit (full suite, after the review fix and the critique formatting) | unit | `uv run pytest tests/unit -q -p no:cacheprovider` | 2026-12-21T14:46:11Z | macOS, Python 3.13.12 via uv | `3205 passed, 2 skipped, 1 xfailed, 17 warnings in 33.57s` |

## Review findings

Review mode: plugin (pr-review-toolkit)
Simplification pass: ran, 3 findings

The review covered `88eb89b4..95fb13f4`. It found 1 high finding, which was fixed. It also found 9 medium and 17 low findings, which were deferred.

| Severity | File | Line | Summary | Fixed or deferred |
|----------|------|------|---------|-------------------|
| high | infrahub_sdk/recorder.py | 55 | A GraphQL request to a branch whose name contains `/` (sent as `%2F`) was not counted as GraphQL | Fixed in `bd190b20`: match `url.raw_path`, with a new test case |
| medium | infrahub_sdk/ctl/generator.py | 165-176 | An error while writing a failed target's timing line replaces the generator's own error | Deferred |
| medium | infrahub_sdk/ctl/generator.py | 174-176 | A failed write to the `--timings-json` file stops the run after a target that succeeded | Deferred |
| medium | infrahub_sdk/recorder.py, docs/docs/python-sdk/guides/client.mdx | 44, 525 | A request sent again after a token refresh counts twice, which "a retried request counts once" does not say | Deferred |
| medium | docs/docs/python-sdk/guides/client.mdx | 483, 523 | Streamed file downloads are not counted, and the guide does not say so | Deferred |
| medium | tests/unit/ctl/test_generator.py | n/a | No test for a target that fails before it makes any request | Deferred |
| medium | tests/unit/ctl/test_generator.py | n/a | No command-level test that a recorder already on the client keeps receiving responses | Deferred |
| medium | tests/unit/ctl/test_generator.py | n/a | No `CliRunner` test of a failing target with `--timings` | Deferred |
| medium | tests/integration/test_infrahub_client.py | 78-89 | After the GraphQL query, `http_requests` is not asserted | Deferred |
| medium | tests/unit/ctl/test_generator.py | n/a | No test that requests made before the target loop are left out of the first target | Deferred |
| low | infrahub_sdk/ctl/generator.py, infrahub_sdk/recorder.py, infrahub_sdk/ctl/client.py, infrahub_sdk/ctl/cli_commands.py | various | 9 findings on file handling, interrupt status, the lock on reads, types, async/sync helper parity and help text | Deferred |
| low | dev/knowledge/request-recording.md, docs/docs/python-sdk/guides/client.mdx | various | 2 findings on line-number references and guide wording | Deferred |
| low | tests/unit | various | 3 findings on weak or missing assertions | Deferred |
| low | infrahub_sdk/ctl/generator.py, tests/unit/ctl/test_generator.py | 63-170, 257-258 | 3 simplifications from code-simplifier, discarded | Deferred |

The ledger at commit `bd190b20` lists each low finding on its own row.

## Autonomous decisions

- The budgeted-implement runner did the chunk phase instead of the opsmill-implement workflow, because the user asked for it. The workflow's preflight needs a clean tree, and the local opsmill-speckit tooling is not committed. So the review and report phases were run by hand, following their skills.
- Three reviewers reported the branch-name bug. Two rated it high and one medium. It was treated as high and fixed, because branch names with `/` are common.
- After code-simplifier ran, only the two files it changed were restored, not the whole tree. A repository-wide `git restore` and `git clean` would have removed the uncommitted local opsmill-speckit tooling.
- The critique file failed `lint-docs` (28 rumdl issues). The T011 supervisor judged these to predate the feature. The file was added on this branch, so it was fixed with `rumdl fmt` in `4792100d`.
- `lint-docs` still reports 19 Vale spelling errors in `docs/docs/python-sdk/sdk_ref/infrahub_sdk/node/node.mdx` and `related_node.mdx`. This branch does not change those generated pages, and they are the same on `stable`.
- `CountingRecorder` stores the inner recorder as `_inner`. `data-model.md` lists a public `inner` field. The public contract in `contracts/counting-recorder.md` and the guide do not use it.
- The medium findings were deferred, as the review phase requires for all but high findings. The first two, on write errors in the timing block, go against FR-006 when a disk is full or a pipe is closed.

## Suggested next steps

1. Open a draft pull request against `stable`.
2. Address the medium findings, starting with the two on write errors in the timing block and the guide's statements about retries and streamed downloads.
3. Before merge, run Infrahub's CI against this branch through a draft pull request in `opsmill/infrahub`, as described in `dev/guides/testing-against-infrahub-ci.md`.
4. Run `speckit.opsmill.extract` to move lasting knowledge into the project documentation.
