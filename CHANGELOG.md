# Changelog

## [Unreleased]

### Added

- Add the first Tencent Ride task set `20261202T1200` (draft, pending review of the task list): ongoing order, saving a place as a local address, pickup points, two quotes (one that must not order), ordering the cheapest car, driver location and cancelling an ongoing order. Each task has a test with a correct answer that passes `ride.standard` and a typical mistake that fails it.
- Add `ride.standard` and its checks: expected steps (sandbox calls, or for `local-*` steps the files read back from Iris), the order matching the user's car type, destination and budget, no unexpected writes counted by attempt, no repeated order without checking first, `onlyCalls`, replies grounded in the returned facts with car types and prices paired item by item, prices, distances and times converted to yuan, kilometres and minutes, and unrecovered failures reported.
- Approve Tencent Ride writes by script: `assertions/domains/ride/matches.py` maps a `tencent_ride` command to its step tool and checks where its parameters come from (price keys from the latest estimate, order and amount from the latest cancel-fee query); the Runner domain approves queries, scripted writes once each, and refuses the rest. `collect_local()` reads back Iris's account files and trip states. `ApprovalContext.prior_for()` now counts approvals for Iris-side tool names.
- Connect Iris to the Tencent Ride sandbox without changing Iris: each episode copies the Iris skills checkout (`IRIS_SKILLS_SOURCE`, default `$IRIS_REGRESSION_REPO/skills`), points the copied bridge at the episode's HTTP entry with a sandbox-only, proxy-free opener, writes the account's resident city and saved addresses where Iris keeps them, and passes `IRIS_SKILLS_DIR` and the `TENCENT_RIDE_*` variables. Other tasks blank the ride token so the bridge sends nothing. The ride manifest and Runner domain are registered; a test drives the real bridge through the whole chain when the skills checkout is available.
- Add Tencent Ride business faults: `CITY_NOT_OPEN`, `NO_QUOTE`, `CAR_UNAVAILABLE`, `PRICE_CHANGED`, `ONGOING_ORDER`, `NO_DRIVER`, `CANCEL_FEE_CHANGED`, and `TOKEN_EXPIRED`. Timeouts and a lost cancel receipt use the existing transport faults on the HTTP entry.
- Place and cancel Tencent Ride orders in the sandbox: an order must come from the latest estimate (same car type, ride type, price key, pickup and destination) and no ongoing order may exist; every check runs before anything is written. Orders move through waiting, accepted, arrived, in trip and finished as the rounds advance, and the cancel fee follows the status.
- Add a Tencent Ride domain served through the HTTP entry: the bridge's nine HTTP interfaces become ten `tms-*` tools (cancel is split by `confirm`), with a `shenzhen` world (places, pickup and drop-off points, three car types, pricing, drivers) and an `alice` account. Response structures follow the Iris bridge's parsing code and are not yet calibrated against the real service. The manifest lists the tools, the `local-*` tools for commands that only change Iris's own files, and `tencent_ride` with its write commands; it is registered together with the Runner domain later.
- Let a Runner domain implement `collect_local(connection, token)` to read back data Iris keeps on its own machine before the episode closes; the result is saved as `local.<domain>` in the evidence and appears in that domain's view. The regression runner passes each case's connection environment and the direct runner passes its own environment.
- Let a domain manifest declare `IRIS_TOOLS` and `IRIS_WRITE_COMMANDS` for tools that Iris names differently from the sandbox (such as `tencent_ride` with a `command` argument); approval dispatch, the write check that triggers the recovery question, and the per-domain evidence view use them. `approves_in_recovery()` also receives the arguments.
- Add an HTTP entry `POST /http/{episode}/{domain}/{generation}/{path}` for domains that are called through their own HTTP interfaces instead of MCP. Such a domain implements `http_call(path, body)` to turn a request into a tool call and its token; the call goes through `Episode.invoke()` like an MCP call, so faults, call records, and snapshots work unchanged. Its tools stay off the MCP endpoint, and `rpc-error` faults are refused for it.
- Support the existing Iris dining evaluation cases through a McDelivery fixture with address updates and coupon claims.

- Add a synthetic McDelivery MCP service with 13 tools for delivery, pricing, and orders.
- Manage isolated episodes, inject business and transport faults, and export state snapshots and call traces.
- Run scripted Iris scenarios and save dialogue, approvals, and sandbox evidence.
- Archive closed episodes on disk and list or purge them through the management API.
- Use Qwen 3.8 Flash to recognize scripted dialogue intents in shadow or active mode.
- Exercise address and drink clarification and replay recorded monitor decisions from evidence.
- Define tasks as `tasks/*.yaml` specs with environment, fault plan, script, and expected checks.
- Separate the world fixture from account fixtures and open episodes with `scene` + `account`.
- Run a local regression suite with a fresh Iris process per scenario and export batch and dialogue summaries.
- Load local Sandbox, Runner, and Monitor settings from a shared `.env` template.
- Add a synthetic Weibo domain with 13 tools, a `daily` world, `alice` and `bob` accounts, four business faults, and a task manifest; user actions are recorded in the account and never change the world.
- Connect Iris to every domain a task declares, probe each domain before the task, and judge the probe per domain; Weibo connects through a generated OAuth credentials file, also available as `python -m runner.domains.weibo_cli` for direct runs.
- Add the `weibo.standard` check pack and a Weibo S0 task set of seven read-only tool contracts; tasks without a declared pack use each domain's own standard pack.
- Run task-set directories in regression with `--tasks-dir`, loading the set's own `checks.py` like `runner.batch`.
- Add `python -m runner.connect` so external orchestrators can prepare a task's Iris connection, including the Weibo credentials file, and receive the environment as JSON.
- Implement all 75 tools of the real Weibo MCP service (weibo-mcp-proxy 1.1.0): social tools answer from the episode's world and account, follower analytics and Weibo Index rankings are generated deterministically, and `TRIAL_API_NOT_ALLOWED` and `INSUFFICIENT_BALANCE` reproduce the real plan limits.
- Add `weibo.onlyExpectedTools`, enforced when a task sets `onlyCalls`, and `weibo.failuresReported`, which requires a failed Weibo call that no later call recovers to be acknowledged in the reply.
- Approve Iris tool calls per domain: the Runner sends each pending approval to the domain that owns the tool; Weibo approves read-only calls and approves a write only when its tool, arguments, and bindings match a scripted step.

### Changed

- Document how Iris connects to the Tencent Ride sandbox in the README: the HTTP entry, the copied skills directory, `IRIS_SKILLS_SOURCE`, the local account files, approval of `tencent_ride` writes, and the first ride task set.
- Split Weibo step matching (`assertions/domains/weibo/matches.py`) and reply facts (`facts.py`) out of `checks.py`, following the McDelivery layout; the Runner imports `approval_step` from `matches`.
- Run one scenario per Iris MCP credential and support episode-scoped MCP URLs.
- Drive the verdict from task expectations instead of scenario names.
- Match the Weibo tool definitions, envelopes, and objects to the real service: no read-only hints, so Iris asks for approval on every tool except the three searches; flat error envelopes; and users, statuses, comments, and hot words built from blanked templates of recorded real responses.
- Extract Weibo reply facts by structure so every tool can be judged, decide emptiness from `total_number` when present, and accept a Weibo binding source only if it satisfies its own step.

### Fixed

- Judge Tencent Ride replies written as Markdown tables: a table row is one item, so a car type and its price on the same row pair up. Approvals no longer compare `toId`, `from` or `to`, which Iris keeps in its local trip state rather than in the approval request; the judge checks them on the sandbox calls. Make the cancel task say when to cancel without asking back.
- Leave the Iris skills' own `tests` out of the copy made for each Tencent Ride episode, so pytest in the sandbox no longer collects them from `runs/`.
- Judge where a Tencent Ride trip starts and ends: estimate and order steps may declare `from` and `to` as place IDs, and the judge maps the request coordinates to the nearest place (within 300 m of the place or one of its pickup or drop-off points); the ride S0 quote and order tasks declare them.
- Name both ends of a Tencent Ride order in its detail (`fromAddress.name`, `toAddress.name`) and report the estimated price, distance and duration, as the Iris bridge reads them; found by running the real bridge against the sandbox.
- Split a Weibo reply into single items (a table row, a list item, a signed quote, or a label line followed by its content) before pairing comment authors with contents, so signatures after the text and table layouts pass and swapped authors still fail.
- Give each Weibo step its own evidence: a call that satisfies several steps belongs to the step started most recently before it, so a read before a post cannot ground the read after it. Written text is compared exactly (whitespace is ignored only for query arguments), and an undeclared filter that narrows a read (`haspic`, `sort=hot`, `filter_by_author`, ...) does not satisfy a step that asks for the whole result.
- Take the preflight snapshot again after settling the probe's pending approvals, so a probe call approved while settling is part of `requestIds` and a correct task no longer ends as `capture_error`.
- End a Runner round only after a decision that ends the interaction (a write approved or denied, any request denied, or the approval limit reached); after an approved read, Iris's reply still goes through intent matching, so a clarification question after a Weibo read reaches the scripted user.
- Validate every argument of `comments_create`, `comments_reply`, and `statuses_upload` before allocating IDs or writing, so a failed Weibo write leaves the account and the write sequence unchanged.
- Match a Weibo write step only when the side-effect arguments it does not declare (`is_repost`, `comment_ori`, `is_comment`, `visible`, `follow_to_read`) are absent or at their defaults, so approving a comment no longer approves a comment that also reposts; approvals and judging share the rule.
- Pair a Weibo comment author with content within a single item of the reply instead of a blank-line block, so swapped contents no longer pass; the S0 comments check merges every page of the target status, deduplicates comments by ID, and requires `total_number` comments before checking the reply.
- Declare `type=1` and the keyword on the Weibo S0 search step and share that filter between `weibo.standard` and `s0.wb.searchTopic`: an empty search of comments no longer proves there are no statuses, and a corrected search is judged on the corrected call. Reply grounding now uses every qualifying call of a step (corrections, pages, retries), and argument values are compared ignoring whitespace.
- Reject timeout outcomes for Weibo tools at task load until Weibo timeout judging is implemented.
- Keep a persistent `STATUS_DELETED` fault applicable on every call, skip IDs already used by inline data when allocating new Weibo IDs, start the `daily` window at 10:00 after all seed content, and write the Weibo credentials file only after `weibo_cli --open` succeeds.
- Reject an empty task set in regression runs, compute the McDelivery quote only for tasks that involve McDelivery, and include `SANDBOX_EPISODE_ID` in the `runner.connect` output.
- Run single-domain checks, including each domain's default pack, on a view of their own domain in multi-domain tasks, so the result no longer depends on the order of `env.domains`.
- Judge Weibo bindings only against results returned before the request, require an empty result to be reported as empty, and check the S0 search keyword and authors, the commented status, and the hot-word top three in order; `python -m runner` now loads a task set's own `checks.py`.
- Disable every domain a task does not use when connecting Iris in regression runs and through `runner.connect`, so host settings cannot route a misdirected call to a real service.
- Require visible quotes, matching Iris ledger entries, and read-only recovery evidence in scenario verdicts.
- Prevent in-flight requests from crossing a round or reset and record observed disconnects separately from planned faults.
- Preserve order chronology and reject invalid reservations and unsupported customizations.
- Pin Runner evidence to the verified episode generation and retry ambiguous opens by ID.
- Reject contradictory payment and delivery claims and classify recovery lookups by timing.
- Share clarification policies across monitor modes and validate replayed replies against scenario actions.
- Preserve matching quotes across comparisons and include reservation details in order receipts.
- Keep business verdicts available when only the diagnostic Iris trace is missing.
- Write run summaries for episodes without McDelivery orders; `orderCount` is `null` when the episode has no McDelivery domain.
- Record `envId` per declared domain (`weibo:daily:alice:0`); tasks without `env.domains` keep `scene:account:seed`.
- Ask the recovery question only after an approved write, in the domain of that write, and approve Weibo reads that Iris asks for during recovery.
- Record an approval that Iris refuses with HTTP 409 as `confirmError` and continue the episode instead of ending it as an execution error; the refused approval is not submitted again.
- Approve the canary tool during the read-only probe when Iris asks for it (Iris may require confirmation for Weibo searches that can consume credits), and deny any other approval the model asks for during the probe instead of letting it fail the probe.
- Count a Weibo author and content written on adjacent lines of the same block (for example a list with “评论者：…” followed by “内容：…”) as reported together.
- Enforce generation checks for episode management and event export.
- Keep archived episode creation idempotent across restarts and retire deleted episode IDs.
- Document and verify quote reuse and business fault lifetime in McDelivery scenarios.
