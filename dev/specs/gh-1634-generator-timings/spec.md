# Feature Specification: Request count and run time per target in `infrahubctl generator`

**Feature Branch**: `iddocohen/feature-report-request-count-and-time-per-target`

**Created**: 2026-12-21

**Status**: Draft

**Input**: GitHub issue [opsmill/infrahub-sdk-python#1634](https://github.com/opsmill/infrahub-sdk-python/issues/1634), used as the ticket for this feature: "feature: report request count and time per target in infrahubctl generator".

## User Scenarios & Testing *(mandatory)*

### User Story 1 - View run time and request counts for each target (Priority: P1)

A generator author runs `infrahubctl generator <name>` with a timings option against a branch. After each target finishes, they view one line that shows the target, how long its run took, how many HTTP requests the run made, how many of those were GraphQL requests, and whether the run succeeded. They change the generator to make fewer requests, run the command again and compare the numbers.

**Why this priority**: This is the problem the issue describes. Authors cannot reduce the requests a generator makes without measuring them, and today each team builds its own counter.

**Independent Test**: Run the generator command with the timings option against a mocked Infrahub server that serves a target group with two members. Check that two lines are printed, one per member, and that each line shows the number of requests the mocked server received for that member's run.

**Acceptance Scenarios**:

1. **Given** a generator definition whose target group has three members, **When** the author runs the generator command with the timings option, **Then** the output shows three timing lines, one per member, each with the target, the wall time, the HTTP request count, the GraphQL request count and the status "succeeded".
2. **Given** the same generator, **When** the author runs the command without the timings option, **Then** the output is the same as before this feature, with no timing lines.
3. **Given** a generator run with explicit `key=value` variables instead of a target group, **When** the author adds the timings option, **Then** the output shows one timing line for that run, labelled with the variables.
4. **Given** a generator whose run fails for the second of three members, **When** the author runs the command with the timings option, **Then** the output shows a "succeeded" line for the first member and a "failed" line for the second member, and then the command stops and exits with a non-zero code, as it does today.

---

### User Story 2 - Write one JSON line per target for scripts (Priority: P2)

A reviewer wants to compare two versions of a generator. They run the generator command with an option that writes the same values as one JSON object per line, one line per target, to a file. A script reads both files and compares the request counts and run times per target.

**Why this priority**: The issue names this as the way a script can compare two versions of a generator. It reuses the values from User Story 1, so it depends on it.

**Independent Test**: Run the command with the JSON option and a file path against a mocked server with two targets. Parse the file and check that it has two lines, each a JSON object with the same values the text output shows.

**Acceptance Scenarios**:

1. **Given** a generator with two targets, **When** the author runs the command with the JSON option and a file path, **Then** the file contains two lines, each a JSON object with the fields target, wall time in seconds, HTTP request count, GraphQL request count and success status.
2. **Given** a run in which the second target fails, **When** the author uses the JSON option, **Then** the file contains a line for the failed target with the success status set to false.
3. **Given** the JSON option, **When** the generator itself prints to the terminal, **Then** that output does not appear in the JSON file.

---

### User Story 3 - Count requests in a custom script with the same rules (Priority: P3)

A developer who runs generators from their own Python code, outside `infrahubctl`, wants the same numbers the command prints. They attach the same counting component to their client and read the totals after a run.

**Why this priority**: The project rules require reusable logic to live in the SDK so that other consumers do not have to rebuild it. The issue reports that two repositories wrote their own counter.

**Independent Test**: Create a client with the counting component, make two GraphQL queries and one non-GraphQL request against a mocked server, and check the totals are three HTTP requests and two GraphQL requests, on both the async and the sync client.

**Acceptance Scenarios**:

1. **Given** a client configured with the counting component, **When** a generator built on that client clones it, **Then** requests from the cloned client are counted in the same totals.
2. **Given** a client configured with the counting component, **When** the code makes one GraphQL query, **Then** the totals increase by one HTTP request and one GraphQL request, not two.

---

### Edge Cases

- A target run that fails before it makes any request, for example when the parameters cannot be extracted from the member: the line shows zero requests and the status "failed".
- A request that the client retries, for example after a rate-limit response: it counts as one HTTP request, because the client records only the final response of a retried request. The documentation states this, so that authors do not read a low count as proof that no retries happened.
- A request that ends with no response, for example after a connection failure: it is not counted, because there is no response to record.
- The target group has no members: the command prints the existing "No members found" message and no timing lines.
- The user also enables the existing JSON recorder: the recorder still writes its files, and the counts are the same as without it.
- Requests made before the per-target loop, such as fetching the target group and its members, belong to no target and are not counted in any target's line.
- Each target's generator clones the client, which loads the schema again. Those schema requests are part of that target's count, so the first and later targets can show different counts if the schema cache behaves differently.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The `infrahubctl generator` command MUST accept an option, off by default, that prints one timing line for each target after that target's run ends.
- **FR-002**: Each timing line MUST show the target label, the wall time of the run, the number of HTTP requests the run made, the number of those requests that were GraphQL requests, and whether the run succeeded.
- **FR-003**: A target's run MUST cover every step the command performs for that target: building the generator, extracting the parameters, querying the generator's data, loading the schema and running the generator.
- **FR-004**: The request counts MUST include requests from every client the command uses during the target's run, including clients that the generator clones and the separate client that queries the generator's data.
- **FR-005**: A GraphQL request MUST be counted once as an HTTP request and once as a GraphQL request. It MUST NOT be counted as two HTTP requests. A retried request MUST be counted once, as the client records it.
- **FR-006**: When a target's run fails, the command MUST print that target's line with a failed status before it stops, and MUST keep its current exit code and error message.
- **FR-007**: The command MUST accept an option that writes the same values as one JSON object per line, one line per target, to a file path the user gives.
- **FR-008**: Without the timings options, the command output and behavior MUST be the same as before this feature.
- **FR-009**: The counting MUST be available to SDK users outside the CLI, on both the async and the sync client, and MUST keep counting requests from cloned clients.
- **FR-010**: The counting MUST work together with a recorder the user has already configured, such as the JSON recorder, without changing what that recorder writes.
- **FR-011**: The CLI reference documentation MUST describe the new options and what each value means, including that schema loading is counted.

### Key Entities

- **Target run**: One execution of the generator for one target. Attributes: target label, start and end time, HTTP request count, GraphQL request count, success status.
- **Request counter**: A component attached to a client that receives every response the client and its clones record, and keeps the HTTP and GraphQL totals.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: In a run against a test server where no request is retried, the HTTP request count on each target's line equals the number of requests the server answered for that target, with no difference.
- **SC-002**: In the same run, the GraphQL request count on each line equals the number of GraphQL queries and mutations the server answered for that target.
- **SC-003**: A generator author can get per-target run time and request counts with one command option, without writing any counting code.
- **SC-004**: A script can read the JSON output of two runs and match each line by target without parsing terminal text.
- **SC-005**: With the options off, the existing generator command tests pass with their assertions unchanged.

## Assumptions

- Targets run one after another, as they do today, so each request belongs to the target that is running when the response arrives.
- A GraphQL request is a request to the server's GraphQL endpoint, with or without a branch in the path.
- The command keeps today's behavior of stopping at the first failed target. Continuing with the remaining targets after a failure, which would help compare two generator versions across all targets, is out of scope and possible later work.
- Requests the client makes to log in or refresh its token are counted, because they are requests the run made.
- The JSON option writes to a file rather than to standard output, so terminal output from the generator cannot mix with the JSON lines.
- Wall time is measured in seconds with millisecond precision.
- The same options for `infrahubctl check` and `infrahubctl transform` are out of scope. The issue names them as possible later work.
- The option names `--timings` and `--timings-json` are working names. The issue gives `--timings` as an example.
