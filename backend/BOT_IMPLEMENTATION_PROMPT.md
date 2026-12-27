# Implementation brief for the Sorcerer Intelligence Discord adapter

You are implementing the Discord bot adapter for an existing Sorcerer Intelligence backend. Work only in this repository and on branch `feature/sorcerer-intelligence-core`. Do not merge, deploy, publish to GitHub Pages, or modify the default branch.

## Goal

Build a small, reliable, production-conscious Discord bot using Python 3.11+ and `discord.py`. The bot is only an event adapter. It forwards Discord events to the existing application service; it must not implement parsing, market analytics, forecasts, recommendations, or direct database persistence.

Before coding, read these files completely:
- `backend/README.md`
- `backend/ADAPTER_CONTRACT.md`
- `backend/si_core/service.py`
- `backend/si_core/contracts.py`
- `backend/si_core/repository.py`
- `backend/si_core/worker.py`
- `backend/pyproject.toml`
- `backend/tests/test_core.py`
- `backend/tests/test_service_flow.py`

Treat the service methods and event schemas in the checked-in code as authoritative. If this brief and code disagree, explain the discrepancy and do not silently invent a new API.

## Fixed Discord configuration

Use environment variables with these defaults:
- Guild ID: `1231455183632994384`
- Trading channel ID: `1231458151514247168`
- Completed trades / W-F-L channel ID: `1231458313259188224`

The bot must ignore every other guild and channel. No user allowlist is needed.

## Secrets and configuration

Read these only from environment variables:
- `DISCORD_TOKEN`
- `SUPABASE_URL`
- `SUPABASE_SERVICE_ROLE_KEY`
- `DISCORD_GUILD_ID`
- `DISCORD_TRADE_CHANNEL_ID`
- `DISCORD_COMPLETED_TRADES_CHANNEL_ID`

Never hardcode, print, commit, echo, or request secret values in chat. Do not create a real `.env` file. Keep `.env.example` placeholder-only. Fail fast with a clear message if a required secret is missing, but never include its value in the error.

The service-role key belongs only in the trusted Python process. It must never enter frontend code, browser bundles, Discord messages, logs, exception traces, or CI artifacts.

## Required Windows one-click setup (owner experience)

The owner uses Windows 11 and should not need to use a terminal or edit Python files.

Deliver these two files in `backend/`:
- `CONFIGURAR_BOT.bat`: create `.venv` if missing, install the backend and adapter dependencies, copy `.env.example` to `.env` only if `.env` does not exist, then open `.env` in Notepad. Show a short Spanish message telling the owner to paste the Discord token, Supabase URL and service-role key into the matching fields, save and close Notepad. Do not overwrite an existing `.env`.
- `INICIAR_BOT.bat`: activate the existing virtual environment, validate that required settings exist without printing their values, and launch the adapter using its documented module entry point. Keep the console open and show readable Spanish errors if setup is incomplete. It must not create, reset or expose secrets.

The final README setup must be exactly this simple:
1. Install Python 3.11+ once.
2. Double-click `CONFIGURAR_BOT.bat`.
3. Paste the three secrets into Notepad and save.
4. Double-click `INICIAR_BOT.bat`.

The scripts must use paths relative to their own location, work when launched by double-click, avoid requiring Git or Node, and never write secrets to logs. Include `.env` and `.venv/` in the repository ignore rules. Add tests or static checks for missing .env, existing .env preservation, and safe secret validation. Do not claim the bot is ready until the adapter entry point and both scripts exist and tests pass.

## Existing core API

Initialize one Supabase client, repository and service following the existing README and adapter contract:

```python
client = create_client(SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY)
repository = SupabaseRepository(client)
service = SorcererIntelligenceService(
    repository,
    DiscordSourceConfig(
        guild_id=GUILD_ID,
        trade_channel_id=TRADE_CHANNEL_ID,
        completed_trades_channel_id=COMPLETED_TRADES_CHANNEL_ID,
    ),
)
```

Forward events only through these methods:
- Create/edit: `service.handle_message(event)`
- Delete: `service.handle_message_deleted(message_id, guild_id, channel_id)`
- W/F/L current-count snapshot: `service.handle_reaction_snapshot(event)`
- Startup/periodic durable parser retry: `service.reprocess_pending_queue(limit=200)`
- After manual emoji mapping: `service.reprocess_review_queue(limit=200)`

Do not write directly to `discord_messages`, `message_revisions`, `trades_log`, `emoji_discovery_log`, `emoji_discovery_observations`, `trade_reaction_snapshots`, predictions or statistics. Do not call the SQL RPCs directly. The core owns those operations.

## Message event behavior

Subscribe to message create, edit and delete events. Only forward messages in the configured guild and two configured channels.

For create/edit, construct the exact schema accepted by `validate_message_event`:
- `message_id`, `guild_id`, `channel_id`
- `author_discord_id`, `author_name`
- `content_original`, `content_current`
- `discord_created_at` as ISO-8601
- `discord_edited_at` as ISO-8601 or null

Use string IDs. Do not assume message content contains plain text only; Discord custom emoji tokens in `message.content` must be preserved unchanged. Do not strip or rewrite emoji markup.

For edits, preserve first-seen content semantics. Inspect `si_save_discord_message` and repository behavior before deciding what to pass in `content_original`; the database RPC/core is responsible for preserving the original stored value. Always send the latest body as `content_current`.

For deletes, call the service soft-delete method. Never hard-delete database records.

**Preserve per-message event order.** Create, edit and delete callbacks for the same Discord message must pass through one per-message serialized queue/lock in the order received from the gateway. Do not let a slow create/edit handler finish after a later delete has already been processed, because the core's soft-delete update only affects an ingested row. Different message IDs may still be processed concurrently. If a delete cannot be safely ordered with an earlier pending create/edit for that same message, retry it after the pending operation; do not silently drop it.

Handle bot-authored messages deliberately: ignore the bot's own messages to prevent loops; do not blanket-ignore all other bots unless there is a clear reason and it is documented.

## Durable pending-message retry

The core saves each new or edited source message as `PENDING` before parsing.
If a later parser/discovery/database step fails, the row remains durable and
must not be acknowledged as processed.

Call `service.reprocess_pending_queue(limit=200)` once after service startup
and periodically (recommended every 60 seconds). The core processes the oldest
pending rows in bounded batches, isolates per-message failures and leaves
failed rows pending for a later pass. Do not retry `REVIEW` rows through this
method; those wait for manual mapping and are reprocessed through
`service.reprocess_review_queue(limit=200)` after the owner verifies mappings.

If the initial save itself fails before a message row exists, retain/retry the
gateway event in the adapter and rely on bounded Discord history recovery after
a non-resumable reconnect. Do not treat a raised service exception as success.
The daily analytics worker is the backstop if parsing committed but the
incremental analytics refresh failed afterward.

## W/F/L reaction behavior

Only W, F, L reactions on messages in the completed-trades channel are relevant.

Handle raw reaction add/remove gateway events so the bot receives updates when the message is not cached. For each relevant event:
1. Fetch the source Discord message if necessary.
2. Confirm its guild/channel match the configured completed-trades source.
3. Read the current total counts for the actual W/F/L reactions from the message; do not send a +1/-1 delta.
4. Normalize the server's actual W/F/L emoji names or IDs to exactly `W`, `F`, or `L`.
5. Capture an ISO-8601 UTC timestamp as soon as the raw gateway event is received, before scheduling or awaiting other work. Include it as `captured_at` when calling `service.handle_reaction_snapshot`, alongside `message_id`, `guild_id`, `channel_id`, `emoji_key`, `count`, and `is_completed_trade_channel=True`. This preserves event-observation order if asynchronous handlers finish out of order; do not generate the timestamp after fetching counts or immediately before the database write.

Do not guess which emoji means W/F/L. Make the normalization mapping explicit and configurable in code/config, with safe documented defaults only if the real server emoji identity is known. If an emoji cannot be confidently normalized, ignore it and log a non-sensitive diagnostic.

The core can return `RETRY_AFTER_MESSAGE_INGEST` if the message has not yet been ingested. In that case, ingest the source message through `service.handle_message`, then retry the snapshot once using freshly fetched current counts. Do not create placeholders.

A zero count after removing the last reaction is a valid snapshot. Do not treat it as missing.

W/F/L are community sentiment only. Never treat them as unit attribute votes or proof that a trade executed.

## Startup, reconnects and bounded recovery

The bot must reconnect safely and rely on Discord gateway resume behavior. Duplicate gateway deliveries are expected; the core is designed for idempotent message persistence.

Default behavior remains live events only. Implement bounded recovery behind explicit settings:
- `DISCORD_RECOVERY_ENABLED=false` by default.
- `DISCORD_RECOVERY_LOOKBACK_HOURS=24`.
- `DISCORD_RECOVERY_MAX_MESSAGES_PER_CHANNEL=500` (hard cap 1000).
- Run recovery once after a fresh gateway identify/startup and after a reconnect that cannot resume the previous session. Do not launch overlapping recovery jobs; resumed sessions should rely on replayed gateway events.

For each configured channel, use a fixed UTC window `[now - lookback, now]`. Fetch channel history oldest-to-newest with a limit of `max_messages + 1`. If the extra row exists, the window exceeded the cap: report recovery as incomplete and do not perform deletion reconciliation for that channel. Do not silently truncate and claim success.

For every recovered live message, forward the current message body through `service.handle_message` in chronological order. The core's message RPC is idempotent and preserves the original stored content/revision history. Retry only bounded transient failures; stop and report permanent permission/schema/validation failures.

For completed-trades messages, also read the current W/F/L reaction totals and send one snapshot for each configured W/F/L key, including zero counts. Use an ISO-8601 UTC `captured_at` recorded immediately after the current counts are read. Never use historical reaction deltas; the Discord API exposes current totals for this recovery.

After a complete history scan only, call `service.get_recovery_candidates(channel_id, after, before, limit)` to retrieve non-deleted rows already stored in Supabase for that exact channel/window. For each stored candidate absent from the complete live history set, call Discord `fetch_message(message_id)`: only a definitive Discord NotFound result permits `service.handle_message_deleted(message_id, guild_id, channel_id)`. On Forbidden, rate-limit exhaustion or transient API errors, abort deletion reconciliation and report it incomplete. Never mark missing candidates deleted when the history scan hit its cap or failed partway through.

This recovery can restore extant messages and their current reactions, and can mark previously ingested messages deleted. It cannot reconstruct a message that was both created and deleted entirely while the bot was offline, because Discord no longer exposes that content. Document this limitation.

Use bounded exponential backoff with jitter for transient failures. Do not retry validation, permission or schema errors indefinitely. Never perform an unlimited historical backfill.

## Analytics retry signals

The core may return `RETRY_ANALYTICS` after the message or W/F/L snapshot has
already been persisted but one or more affected-unit analytics refreshes failed.
The adapter must not acknowledge that event as complete. Retry the same original
event within the bounded transient retry policy; message persistence and W/F/L
snapshot writes are idempotent. For W/F/L, preserve the original gateway
`captured_at` on retries so the database's message/key/UTC-second idempotency
key and stale-event protection remain effective.

Incremental analytics processes each affected unit independently and reports
`units_failed`, so one bad unit does not block the rest. The scheduled full
analytics reconciliation also isolates failures per unit and returns
`status='PARTIAL'` with `units_failed`; the daily job exits unsuccessfully in
that case so GitHub Actions exposes the failure. Do not mark a partial daily run
as successful.

## Reliability and observability

- Log event type, message ID, channel ID and service result status where useful.
- Never log tokens, service-role keys, full environment dumps, or secret-bearing request headers.
- Catch and classify Discord HTTP errors, rate limits, Supabase transient failures and permanent validation failures.
- Use bounded retries; preserve enough event data to retry safely.
- Do not block the Discord event loop with synchronous sleeps or long CPU work.
- Avoid unbounded in-memory queues. If a durable queue is proposed, explain the schema and migration impact before implementing it.
- Handle shutdown cleanly and close clients.
- Do not request Administrator permission.

## Discord intents and permissions

Enable only what is needed:
- guilds
- guild_messages
- message_content
- guild_reactions

Enable the privileged Message Content Intent in the Discord Developer Portal. Minimum channel permissions: View Channel and Read Message History. Do not request Administrator. Do not request members/presences intents.

## Market semantics — mandatory

- Trading-channel messages are offers (`OFFER`), not completed trades.
- Completed-channel messages are reported agreements (`AGREEMENT`), not independently verified executions.
- Only genuinely independent evidence may ever produce `TRADE_CONFIRMED`; do not infer it from a completed-channel post or W/F/L reactions.
- Unknown emojis remain in manual REVIEW; do not guess their meaning.
- Missing FOR or a missing side must never be invented.
- Do not add a default trait unless the core/database mapping explicitly defines it.
- Never modify `units.valor` or `unit_votes`.
- Never treat W/F/L as `unit_votes`.

## Files and tests expected

Keep the adapter isolated, preferably under `backend/discord_adapter/` or another clearly documented package. Add:
- adapter entry point
- configuration validation
- event forwarding/listeners
- W/F/L normalization that is explicit and testable
- graceful shutdown
- placeholder-only environment example updates if needed
- setup/run instructions in README
- unit tests using fakes/mocks; tests must not require a live Discord token or Supabase project

Add tests for at least:
1. ignores unrelated guilds and channels
2. create/edit events call the service with correct IDs/timestamps/content
3. delete events call the soft-delete service method
4. W/F/L reaction add/remove sends current counts, not deltas
5. unknown reaction emoji is ignored
6. reaction-before-message-ingest path ingests the message and retries once
7. duplicate event delivery does not cause adapter-side duplicate writes
8. missing secrets fail without printing secret values
9. transient failures retry only within the configured bound
10. shutdown closes resources cleanly

Run:
```bash
cd backend
python -m pip install -e ".[dev]"
python -m pytest -q
```

Also run the existing web build if any frontend/dependency files were touched. Report exact commands and results; do not claim tests passed unless they were actually run.

## Scope limits

Do not:
- configure GitHub Actions secrets
- request or paste the Discord token in chat
- enable the scheduled analytics workflow
- deploy, merge, or push to the default branch
- change the frontend or database schema without explaining why and asking first
- change market semantics, parser behavior, thresholds, or prediction formulas
- add paid hosting or paid services
- change unrelated project files

## Completion report

When finished, report:
- files created/changed
- event behavior implemented
- how W/F/L emoji identities are configured
- tests actually run and exact outcomes
- setup steps the owner must perform in Discord Developer Portal
- exact secret names the owner must configure locally
- any unresolved blockers

Do not ask the owner to share any secret value.