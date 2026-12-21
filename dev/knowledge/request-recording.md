# Request recording

- The sync and async clients record only the final response returned by the retry handler.
  See `infrahub_sdk/client.py:2028` and `infrahub_sdk/client.py:4444`.
- `Config.clone()` shares the original recorder. See `infrahub_sdk/config.py:337`.
- The CLI fetches data for generators, checks, and transforms through `execute_graphql_query`.
  This helper creates a separate sync client. See `infrahub_sdk/ctl/utils.py:162`.
  See the calls in `infrahub_sdk/ctl/generator.py:73`, `infrahub_sdk/ctl/check.py:98`,
  and `infrahub_sdk/ctl/cli_commands.py:244`.
- Login and token refresh requests use the same recording path as other requests.
  See `infrahub_sdk/client.py:2065` and `infrahub_sdk/client.py:2098` for the async calls.
  See `infrahub_sdk/client.py:4481` and `infrahub_sdk/client.py:4514` for the sync calls.
