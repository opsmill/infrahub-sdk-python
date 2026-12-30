# How we would like patches made

## Size and scope of a fix

- Fix the root cause, not only the call site the proof of concept uses. When the same check is missing in several
  places, fix all of them in the same patch.
- Make the same fix in the async client and the sync client.
- No refactoring or unrelated changes. Do not edit `infrahub_sdk/protocols.py`, which is generated.

## Code style

- Follow the code around the change, with type hints on every function signature.
- Write a comment only when the code cannot show why, in one line where possible, as
  `.agents/rules/code-comments.md` describes. Do not put report IDs or ticket references in code, comments or test
  names.
- Format with `uv run invoke format` and check with `uv run invoke lint-code`.

## Tests

- Add a test under `tests/unit/` that fails without the fix and passes with it, for both the async and the sync
  client. Mock server responses with the `httpx_mock` fixture.

## Branch, commit message and changelog

- Make the patch against the `stable` branch.
- Write the commit subject as `fix(<area>): <what changed>`.
- Add a changelog fragment `changelog/+<short-name>.security.md` with one sentence on what the fix prevents.
