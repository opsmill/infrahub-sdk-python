# Alignment check: spec.md against the request

## Source

- GitHub issue [opsmill/infrahub-sdk-python#1634](https://github.com/opsmill/infrahub-sdk-python/issues/1634), read with the GitHub CLI on 2026-12-21. The user named the issue as the Jira/JPD content for this feature.

## Verdict

⚠️ MINOR DRIFT

Every requirement of the issue is in the spec. The spec adds three items that the issue does not ask for. Each follows from a project rule or from a fact found in the code, and none changes or narrows what the issue asks.

## Findings

| Severity | Category | PRD reference | Spec reference | Description |
|----------|----------|---------------|----------------|-------------|
| Minor | added | "Two repositories each wrote their own timer and counter … one consistent number" | User Story 3, FR-009 | The spec makes the counter usable outside the CLI. The issue asks only for a CLI option. Constitution Principle III requires reusable logic to live in the SDK, and the issue's reason (one number that authors and skill guidance can refer to) supports it. |
| Minor | added | Not in the issue | FR-005, edge cases | A retried request counts once, and a request without a response is not counted. The issue does not mention retries. The code records only the final response of a retried request, so the spec states the limit instead of promising a network-level count. |
| Minor | added | "whether the run succeeded" | FR-006, Assumptions | The spec keeps today's behavior of stopping at the first failed target and prints the failed target's line first. The issue does not say whether the command should continue after a failure. |
| None | — | "An option to write the same values as one JSON line per target" | User Story 2, FR-007 | Present. The spec writes the lines to a file, which the issue leaves open. |
| None | — | "The same option could later apply to `infrahubctl check` and `infrahubctl transform`" | Assumptions | Out of scope in the spec, which matches "could later". |
| None | — | "a recorder has to be installed before" the clone; "must not be counted twice"; "cold and warm runs differ" | FR-004, FR-005, edge cases | All three points are covered. Schema loading after each clone is counted and documented. |
| None | — | wall time, HTTP count, GraphQL count, success, per target | FR-001, FR-002 | Present. |

## Action

Proceed to implementation. No remediation pass is needed.
