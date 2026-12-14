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

Suppress a `ty` violation with `# ty: ignore[<rule>]`, naming the rule and adding a reason after it.
Never write a bare `# type: ignore` (`ty` reads it as a blanket ignore) or a coded `# type: ignore[<code>]` (`ty` does not read it).
Delete an ignore comment that `ty` reports as unused (`unused-ignore-comment`).

Violations that exist across many lines belong in `[[tool.ty.overrides]]` in `pyproject.toml`,
scoped to the narrowest file or glob that covers them and annotated with the violation count so they can be
retired incrementally.
