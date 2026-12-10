# AGENTS.md

Infrahub Python SDK - async/sync client for Infrahub infrastructure management.

## Product context

Foundational library for programmatically interacting with Infrahub. Abstracts the underlying API so developers work with infrastructure data as native Python objects (built-in auth, batching, caching, tracking).

**Primary audience:** Network automation engineers and software developers.

**Three main use cases:**

- **Automate inside Infrahub** — Write transforms, generators, and checks that run as part of Infrahub's pipeline.
- **Integrate with external systems** — Query and sync data between Infrahub and existing tools. `infrahubctl` and the Infrahub Ansible collection both use this SDK internally.
- **Build custom applications** — Use Infrahub as a data backend for Python projects entirely outside of Infrahub's own pipeline.

## Commands

```bash
uv sync --all-groups --all-extras   # Install all deps
uv run invoke format                # Format code
uv run invoke lint                  # Full pipeline: ruff, yamllint, ty, mypy, rumdl, vale
uv run invoke lint-code             # All linters for Python code
uv run invoke docs-generate         # Generate all docs (CLI + SDK)
uv run invoke docs-validate         # Check generated docs match committed version
uv run pytest tests/unit/           # Unit tests
uv run pytest tests/integration/    # Integration tests
```

## Tech stack

Python (supported versions: `requires-python` in `pyproject.toml`), UV, pydantic >=2.0, httpx, graphql-core

## Code pattern

```python
# Always provide both async and sync versions
client = InfrahubClient()           # async
client = InfrahubClientSync()       # sync

node = await client.get(kind="NetworkDevice")
await node.save()
```

## Project structure

```text
infrahub_sdk/
├── client.py           # Main client implementations
├── config.py           # Pydantic configuration
├── node/               # Node system (core data model)
├── ctl/                # CLI (infrahubctl)
└── pytest_plugin/      # Custom pytest plugin
```

## Branches

| Branch | Holds |
|--------|-------|
| `stable` | The released SDK and its fixes |
| `develop` | SDK features that work with the current Infrahub version |
| `infrahub-release-x.y` | The SDK that ships with Infrahub `x.y`; created from `infrahub-develop` when Infrahub cuts `release-x.y` |
| `infrahub-develop` | SDK changes that need the next Infrahub version |

The Infrahub repository pins `python_sdk` to the branch that matches its own: `stable` to `stable`,
`release-x.y` to `infrahub-release-x.y`, `develop` to `infrahub-develop`.

A bot opens a pull request to sync each branch into the next one, in this order:
`stable` → `develop` → `infrahub-release-x.y` → `infrahub-develop`. The rules are in
[opsmill/infrahub-github-bot `config.yaml`](https://github.com/opsmill/infrahub-github-bot/blob/main/config.yaml).

## Markdown style

When editing `.md` or `.mdx` files (`uv run invoke lint-docs` enforces these):

- Use `text` language for directory structure code blocks
- Add blank lines before and after lists
- Always specify language in fenced code blocks (`python`, `bash`, `text`)

## Boundaries

✅ **Always**

- Run `uv run invoke format lint-code` before committing Python code
- Run `uv run invoke docs-generate` after creating, modifying or deleting CLI commands, SDK config, or Python docstrings
- Run `uv run invoke lint-docs` before committing markdown changes
- Follow async/sync dual pattern for new features
- Use type hints on all function signatures

⚠️ **Ask first**

- Adding new dependencies
- Changing public API signatures
- Opening a pull request in `opsmill/infrahub`, such as a draft that runs its CI against an SDK branch ([dev/guides/testing-against-infrahub-ci.md](dev/guides/testing-against-infrahub-ci.md))

🚫 **Never**

- Update `CLAUDE.md` (it is a thin `@AGENTS.md` router — edit `AGENTS.md` instead)
- Mix async/sync inappropriately
- Modify generated code (protocols.py)
- Bypass type checking without justification

## Subdirectory guides

- [docs/AGENTS.md](docs/AGENTS.md) - Documentation (Docusaurus)
- [infrahub_sdk/ctl/AGENTS.md](infrahub_sdk/ctl/AGENTS.md) - CLI development
- [infrahub_sdk/pytest_plugin/AGENTS.md](infrahub_sdk/pytest_plugin/AGENTS.md) - Pytest plugin
- [tests/AGENTS.md](tests/AGENTS.md) - Testing
