---
paths:
  - "**/*"
---

# Comment and reference rules

## Comment sparingly

- Prefer clear code over explanation. Add a comment only when it conveys intent the code cannot — a non-obvious tradeoff, gotcha, or "why".
- Keep comments as short as possible — one line where you can.
- Do not restate what the code plainly does.

## Do not reference ephemeral artifacts

Do not reference specs, tasks, plans, tickets, issue numbers, user stories, or the current spec-kit command/feature name in any file — including code, comments, docstrings, `AGENTS.md`, and `CLAUDE.md`. These artifacts are archived over time; every file must stand on its own.

## Type-ignore comments

Suppress a `ty` violation with the standard comment and a `ty:`-prefixed rule, for example
`# type: ignore[ty:invalid-argument-type]`, and add a reason after it. Do not use `# ty: ignore[<rule>]`.

`ty` reads every `# type: ignore[...]` comment, but only the codes that start with `ty:` suppress its diagnostics.
Never write a bare `# type: ignore`, because it hides every error on the line. A code without the `ty:` prefix,
such as `# type: ignore[arg-type]`, suppresses nothing in `ty`.

Delete a `# type: ignore[ty:<rule>]` comment that `ty` reports as unused (`unused-type-ignore-comment`).

Violations that exist across many lines belong in `[[tool.ty.overrides]]` in `pyproject.toml`,
scoped to the narrowest file or glob that covers them and annotated with the violation count so they can be
retired incrementally.
