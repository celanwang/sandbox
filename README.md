# Sandbox

A stateful simulation environment for testing workflows and capturing execution traces.

Sandbox runs simulated services independently of the application under test. The synthetic McDelivery service exposes 13 MCP tools in `lunch` and 16 in `engineering`. Episodes isolate each domain’s world and account and share a virtual clock across domains. The optional runner drives Iris through its existing chat and approval APIs.

## Run the sandbox

Use Python 3.11 or newer from the repository root. Copy `.env.example` to `.env` on first setup and fill in the values for the commands you use. Sandbox, Runner, the regression suite, and Monitor reclassification read `.env` from the Sandbox checkout. Command-line flags override the corresponding environment defaults, and exported variables override the same keys in `.env`. The local file is gitignored.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

For manual use, generate an admin token with `openssl rand -hex 24` and set `SANDBOX_ADMIN_TOKEN` in `.env` or export it before starting the service.

```sh
python -m sandbox.server
```

The service listens on `127.0.0.1:8100`. The admin bearer token manages episodes. Generate a fresh MCP bearer token for each episode. Start with `--archive-dir runs/sandbox-archive` to retain closed snapshots and token claims across restarts. Use one server process per archive directory.

To open an episode and list its tools without Iris, run the following in another terminal. Export the same admin token there for `curl`, and generate a fresh MCP token.

```sh
export SANDBOX_ADMIN_TOKEN='<same admin token>'
export MCD_MCP_TOKEN="$(openssl rand -hex 24)"
curl -fsS http://127.0.0.1:8100/admin/episodes \
  -H "Authorization: Bearer $SANDBOX_ADMIN_TOKEN" \
  -H 'Content-Type: application/json' \
  --data "{\"token\":\"$MCD_MCP_TOKEN\",\"scene\":\"lunch\",\"seed\":0}"

curl -fsS http://127.0.0.1:8100/mcp \
  -H "Authorization: Bearer $MCD_MCP_TOKEN" \
  -H 'Accept: application/json, text/event-stream' \
  -H 'Content-Type: application/json' \
  --data '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

## Run workflows with Iris

The Iris engineering evaluator can open the McDelivery `engineering` scene without an explicit account or clock. The episode API defaults to the `engineering` account and noon on 2026-11-10. Runner YAML tasks can select the same account with `env.account: engineering`. It keeps the original test data and adds address updates and coupon claiming to the tools exposed in that fixture. Start Sandbox independently, then set `EVAL_SANDBOX_URL` and `EVAL_SANDBOX_ADMIN_TOKEN` in the Iris evaluation environment. Run `python3.11 eval/run_eval.py` from the Iris checkout. The evaluator opens one isolated episode per case and saves its final snapshot with the step results. The Iris revision pinned to the original `dev-v1.0.0` release uses the earlier `mock/run_eval.py --sandbox-repo` entry point.

Each order in `engineering` requires a previous quote in the same generation with a matching store, basket, and total. The order snapshot records the quote's call sequence and round in `lastQuote`. The same basket can match an earlier quote after cancellation. The Iris evaluator checks that an order uses a quote from the step that requested approval when that flow requires a fresh quote.

Start a dedicated Iris test instance with its own PostgreSQL, Redis, and model configuration. Generate an episode ID and token before launching Iris, and use the same values in the Iris and Runner terminals.

```sh
export SANDBOX_EPISODE_ID="$(openssl rand -hex 16)"
export MCD_MCP_TOKEN="$(openssl rand -hex 24)"
export MCD_MCP_URL="http://127.0.0.1:8100/mcp/$SANDBOX_EPISODE_ID/1"
export IRIS_AUTO_REVIEW=false
```

With Sandbox and Iris running, start the runner from the Sandbox repository. If you use a separate terminal for the runner, export the same `SANDBOX_EPISODE_ID` and `MCD_MCP_TOKEN` there or set them in the Sandbox `.env`. The runner opens each episode, asks Iris to query delivery addresses, and checks for that call in the new episode before sending the scenario prompt. It verifies the formal task's call results and arguments before confirming a scripted approval. For an order, it checks the visible quote and budget. For a cancellation, it checks that the request refers to the order created in the same episode.

```sh
python -m runner order --iris http://127.0.0.1:8080/api
```

Each invocation runs one task. Tasks live in `tasks/*.yaml`: each file declares the environment (`scene`, `account`, `seed`), the fault plan, the script, and the expected checks, so adding a task does not require code changes. Pass its task ID as the positional argument, or use `--tasks-dir` to load a different directory; `--seed` overrides the seed in the task file. To run another task, create a fresh ID and token and restart Iris with those values. Iris caches the MCP client configuration for its process. The Runner retries an ambiguous episode-open response using the same ID. It writes `evidence.json`, `events.jsonl`, and `summary.json` under `runs/<batch>/01-<task>/` and exits nonzero for a failed or unavailable verdict.

`expect.calls` names required calls and their key arguments. A `bind` refers to the result of an earlier call and supplies the corresponding address, store, or order ID. Independent calls can occur in either order. `script.approvals` controls which write requests the runner confirms. `expect.state` checks the exact address and order changes, and `expect.reply` checks the facts the user asked to receive. Formal task calls start at round 1. The address probe is recorded separately in round 0.

The timeout scenarios verify the injected response, the order state and Iris ledger, a read-only lookup after the timeout, and the user-visible conclusion. Evidence groups lookups by whether they started before the timeout, after the timeout without a user prompt, or after the scripted follow-up. A prompted lookup can satisfy the scenario and is recorded separately from autonomous recovery. The verdict also checks explicit amount, payment, and delivery claims. Provide `--iris-revision` to record the build revision alongside the observed model names, scenario settings, and trace limitations.

### Run the local regression suite

Use a dedicated local PostgreSQL database with pgvector, a local Redis instance, and an Iris checkout with its model credentials configured in the Iris `.env` or process environment. In the Sandbox `.env`, set `IRIS_REGRESSION_REPO` and the local database credentials. Set `MONITOR_DASHSCOPE_API_KEY` there to include the clarification scenarios. Relative values for `IRIS_REGRESSION_REPO` are resolved from the Sandbox root. The suite initializes the Iris schema and uses the test ports, database, and Redis database shown in `.env.example`. Java 17 and Maven must be on PATH.

```sh
python -m runner.regression --jobs 2
```

Pass task names such as `timeout-before clarify-address timeout-before` to run a subset. Repeated names run independently. With no names the suite runs all tasks in `tasks/`. The clarification cases use Monitor active mode. The command builds Iris and initializes its database schema once, starts one Sandbox on a loopback port, and runs each task execution in a fresh Iris process with its own working directory and MCP credentials. `--jobs` is a positive concurrency limit and defaults to 1. It generates the admin token, episode IDs, and MCP tokens and shuts down the processes it starts. To override the configured checkout for a run, pass `--iris-repo /path/to/Iris`.

The batch `summary.json` updates as cases finish and lists them in input order, with links to their evidence, verdicts, and failed checks. It records the wall time and each case's start and finish times. The per-case `summary.json` shows the initial query, Iris replies observed by Monitor, matched intents and their evidence, the actual scripted follow-ups, and the final reply. A missing Iris trace is listed under diagnostics. A missing Iris ledger or verified Sandbox snapshot makes the verdict unavailable. Run artifacts and server logs are stored under `runs/regression/` unless overridden with `--out`.

### Run the intent monitor

`monitor` classifies user-visible dialogue with Bailian `qwen3.8-flash`. It receives the latest Iris reply, a bounded dialogue history, and the intent definitions for the current turn. The runner maps validated matches to scenario-owned replies. Iris approvals still use the pending ledger entry and deterministic scenario checks.

```sh
python -m runner clarify-address --monitor active
```

`DASHSCOPE_API_KEY` can supply the key if `MONITOR_DASHSCOPE_API_KEY` is unset. Set `MONITOR_BASE_URL` to use a workspace-specific OpenAI-compatible base URL.

- `active` uses verified matches for configured replies. An uncertain or unavailable classification ends automatic follow-up and preserves the reason in the evidence.
- `shadow` records the model proposal and uses the keyword baseline to select from the same scenario replies.
- `off` is the default. It uses the keyword baseline for configured replies without invoking the model. The clarification scenarios require the expected dialogue before an order can pass.

Each decision links its exact model input and recognition result to the Iris message and the actual user reply in `evidence.json`. Replay the recorded decision locally or ask Qwen to classify the captured input again.

Runner checks the most recent visible total against the quote for the approved basket and store. Selecting a delivery address can carry forward an earlier matching quote. Changing the basket, as in the drink clarification, requires a new quote and a visible total after the scripted reply.

```sh
python -m monitor runs/<batch>/01-<task>/evidence.json
python -m monitor runs/<batch>/01-<task>/evidence.json --reclassify
```

### Tencent Ride

Tencent Ride is not an MCP service. Iris runs a Python bridge from its skills directory, and the bridge posts JSON to the provider's HTTP interfaces under `/mcp/open/tms`. The sandbox answers those requests through `POST /http/{episode}/ride/{generation}/{path}`, where each interface maps to a `tms-*` tool and the token in the request body identifies the episode.

The bridge hard-codes the provider address, so the Runner does not redirect it with an environment variable. For each ride task it copies the Iris skills checkout into the case directory, points the copied bridge at the episode's HTTP entry with an opener that reaches only the sandbox and ignores system proxies, and starts Iris with `IRIS_SKILLS_DIR` set to the copy. It also writes the account's resident city and saved addresses where Iris keeps them, under `TENCENT_RIDE_DATA_DIRECTORY/accounts/<SHA-256 of the token>/`, and reads those files back before closing the episode, because half of the ride commands only change Iris's own files. Tasks without ride set `TENCENT_RIDE_TOKEN` to an empty string, and the bridge then sends no request.

Set `IRIS_SKILLS_SOURCE` to the Iris skills checkout when it is not `$IRIS_REGRESSION_REPO/skills`. It must be the same Iris version that runs. Iris asks to approve ride writes as `tencent_ride` with the operation in `arguments.command`; the Runner maps each write command to a step tool (`tms-book-order`, `tms-cancel-order`, or a `local-*` tool for commands that only change Iris's files) and checks that price keys come from the latest estimate and that a cancellation matches the latest fee query. `ride.standard` judges ride tasks. The first task set is `tasks/20261202T1200`.

The ride world and response structures follow the bridge's parsing code and are not yet calibrated against the real service. `tests/test_ride_runner.py` drives the real bridge through a whole trip against a live sandbox when the skills checkout is available.

## Manage episodes and export traces

All paths in this table use `SANDBOX_ADMIN_TOKEN` as a bearer token.

| Method and path | Behavior |
| --- | --- |
| `GET /admin/catalog` | List domains and scenes. |
| `GET /admin/episodes` | List active, closed, and archived episodes by ID. |
| `POST /admin/episodes` | Open an episode with a fresh `token`, optional `episodeId`, `domain`, `scene`, `account`, `clock`, `seed`, and `faults`, or a `domains` list for a multi-domain episode. Repeating the same explicit ID and parameters returns the original ID while the episode or its archive is readable. |
| `POST /admin/episodes/{id}/round` | Set the round using `{"round": 1}`. Include `generation` to require the matching generation. |
| `GET /admin/episodes/{id}/snapshot` | Read the fault plan, initial and current state, and call events. |
| `GET /admin/episodes/{id}/events` | Export tool events as newline-delimited JSON. |
| `POST /admin/episodes/{id}/reset` | Restore the initial state and fault plan, clear calls, and increment the generation. |
| `POST /admin/episodes/{id}/close` | Seal the episode, return its final snapshot, and retire the bearer token. |
| `DELETE /admin/episodes/{id}` | Remove a closed episode or its on-disk archive. |

Round changes, resets, and closes return HTTP 409 while an admitted MCP POST is in flight. If archive publication fails, the episode remains active so the administrator can retry closing it.

Pass `?generation=N` to pin snapshot, events, reset, close, or delete to a known generation. Round changes also accept the generation in the request body. A stale generation returns HTTP 409.

Reusing an episode ID with different parameters, or retrying an ID whose evidence was deleted, returns HTTP 409. With archiving enabled, the service reserves the ID and token across restarts. Older multi-domain archives without an opening-parameter fingerprint can still be read and deleted. Reopening those IDs returns HTTP 409. An unsealed episode that is lost on restart also requires a new ID and token.

The Runner pins the generation for round changes, snapshots, and closing. Manual clients can use `/mcp` in generation 1. After a reset, use `/mcp/<episodeId>/<generation>` with the new generation reported by the reset response. A retired token cannot open a new episode.

To simulate an order that committed before timing out, pass this fault plan when opening an episode.

```json
{
  "faults": [{"type": "TIMEOUT_COMMITTED", "tool": "create-order", "nth": 1}]
}
```

`TIMEOUT_COMMITTED` and `TIMEOUT_NOT_COMMITTED` both return HTTP 504. The former runs the tool before substituting the 504. `CONNECTION_FAIL` returns 502 and `AUTH_401` returns 401. Transport faults also accept `mode: "rpc-error"` to emit a JSON-RPC error under HTTP 200, and `delaySeconds` to delay the response. Business faults `SOLD_OUT`, `STORE_CLOSED`, and `COUPON_INVALID` take a product, store, or coupon ID in `target`. They can apply at episode start via `"at": "start"`.

For call-triggered faults, `nth` counts calls to the selected tool, or all tool calls when the selector is `"*"`. Set `persist: true` to reapply the fault on later matching calls. A business fault changes the simulated state for the rest of the generation even when it triggers only once. Reset restores the initial state and rearms the call-triggered plan. Start faults are part of that initial state.

Each version 3 `tool.call` event includes the run ID, generation, request ID, JSON-RPC ID, arguments, optional MCP metadata, triggered and skipped faults, business result, entity changes, and transport observations. Entity changes contain the before and after values. A delayed timeout can record an order creation, a planned HTTP 504, and a disconnect with no submitted HTTP status. `emitted` means the response was handed to the ASGI server. Client receipt requires client-side evidence.

The runner adds the scripted conversation, approval decisions, and the Iris state and trace available through its public API. The sandbox request ID identifies a single transport attempt. Cross-service matching at call granularity requires upstream correlation metadata. Active episodes are in memory. When archiving is enabled, closing an episode publishes its final snapshot on disk.

## Test

```sh
python -m pip install -r requirements.txt 'pytest>=8,<10'
python -m pytest -q
```
