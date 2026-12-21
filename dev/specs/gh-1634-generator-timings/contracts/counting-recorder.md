# Contract: `CountingRecorder`

Module: `infrahub_sdk.recorder`, next to `NoRecorder` and `JSONRecorder`. Same import depth as those classes; not added to `infrahub_sdk.__all__`.

```python
class CountingRecorder:
    def __init__(self, inner: Recorder | None = None) -> None: ...
    http_requests: int
    graphql_requests: int
    def record(self, response: httpx.Response) -> None: ...
    def reset(self) -> None: ...
```

It satisfies the `Recorder` protocol, so it is accepted as `Config.custom_recorder` on both `InfrahubClient` and `InfrahubClientSync`.

## Behavior

| Call | Effect |
|------|--------|
| `CountingRecorder()` | Counts start at 0. Forwards to `NoRecorder()`. |
| `CountingRecorder(inner=r)` | Counts start at 0. Forwards to `r`. |
| `record(response)` with path `/graphql` or `/graphql/<branch>` | `http_requests += 1`, `graphql_requests += 1`, then `inner.record(response)` |
| `record(response)` with any other path | `http_requests += 1`, then `inner.record(response)` |
| `reset()` | Both counts become 0. `inner` is unchanged. |

## Usage

```python
from infrahub_sdk import Config, InfrahubClient
from infrahub_sdk.recorder import CountingRecorder

counter = CountingRecorder()
client = InfrahubClient(config=Config(custom_recorder=counter))
await client.all(kind="InfraDevice")
print(counter.http_requests, counter.graphql_requests)
```

To keep a recorder that is already configured, wrap it:

```python
client.config.custom_recorder = CountingRecorder(inner=client.config.custom_recorder)
```

Clients created with `client.clone()` share the same recorder, so their requests are counted too.
