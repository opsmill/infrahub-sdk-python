# Contract: `infrahubctl generator` timing options

## New options

| Option | Type | Default | Help text |
|--------|------|---------|-----------|
| `--timings` | flag | off | Print the wall time, HTTP request count, GraphQL request count and status of each target after it runs. Schema loading is counted. |
| `--timings-json PATH` | file path | none | Write the same values as one JSON object per line, one line per target, to PATH. The file is replaced. |

The options are independent. Either one turns on counting. Both apply to group targets and to a run with command-line variables.

## Text line (`--timings`)

Printed through the command's Rich console after each target finishes, successful or not:

```text
Timing  target=<label>  time=<seconds with 3 decimals>s  http_requests=<int>  graphql_requests=<int>  status=<succeeded|failed>
```

The label is printed as given, without Rich markup.

## JSON line (`--timings-json`)

One object per target, keys in this order, followed by `\n`:

```json
{"generator": "<name>", "target": "<label>", "wall_time_seconds": 1.234, "http_requests": 12, "graphql_requests": 7, "succeeded": true}
```

- The file is opened for writing at the start of the command, so an earlier file at PATH is replaced.
- Each line is flushed when written, so the lines of finished targets are in the file even if a later target fails.
- If PATH cannot be opened, the command fails before running any target, with the error from opening the file.

## Exit behavior

- All targets succeed: exit code 0, as today.
- A target fails: its line is printed and written with `failed` / `"succeeded": false`, then the original exception propagates. `@catch_exception` prints it and exits non-zero, as today. Remaining targets do not run.
- Without either option: output and behavior are unchanged.

## Counting scope per target

Counted: every response recorded by the generator command's async client and its clones, and by the sync client that runs the data query, between the start and the end of the target's run.

Not counted:

- the target group lookup before the first target
- extra attempts of a retried request (the client records only the final response)
- requests that end without a response
