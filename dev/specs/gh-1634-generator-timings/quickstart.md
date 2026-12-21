# Quickstart: validate per-target timings

## Prerequisites

```bash
uv sync --all-groups --all-extras
```

## 1. Unit tests

```bash
uv run pytest tests/unit/sdk/test_recorder.py tests/unit/ctl/test_generator.py -q
```

Expected: all pass. The tests cover:

- `CountingRecorder` on both clients: one GraphQL query adds 1 HTTP and 1 GraphQL request; a schema request adds 1 HTTP request only; a cloned client's requests are counted; a wrapped `JSONRecorder` still writes its file. See [contracts/counting-recorder.md](contracts/counting-recorder.md).
- The generator command with a stubbed group of two members: two text lines; two JSON lines with the keys from [contracts/cli-generator-timings.md](contracts/cli-generator-timings.md); a failing second member gives a failed line and the original error; no lines without the options.

## 2. Full local checks

```bash
uv run pytest tests/unit -q
uv run invoke format lint-code
uv run invoke docs-generate
uv run invoke docs-validate
uv run invoke lint-docs
```

Expected: all pass, and `docs/docs/infrahubctl/infrahubctl-generator.mdx` lists `--timings` and `--timings-json`.

## 3. Manual run against an Infrahub instance (optional)

In a repository with a generator definition whose target group has members:

```bash
infrahubctl generator <name> --branch <branch> --timings --timings-json /tmp/timings.jsonl
```

Expected:

- One `Timing  target=...` line per member, after that member's generator output.
- `/tmp/timings.jsonl` has one JSON object per member with the same values.
- Running again without the options prints no timing lines.
