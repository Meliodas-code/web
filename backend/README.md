# Sorcerer Intelligence — backend core

This folder contains the deterministic parser, Supabase repository and market-analytics engine. The Discord bot is a separate adapter: it forwards Discord events to this core and must not reimplement parsing, analytics or database writes.

## Configured Discord sources

- Guild: `1231455183632994384`
- Trade listings: `1231458151514247168`
- Completed-trades / W-F-L: `1231458313259188224`

Ignore other guilds/channels. No user allowlist is required. The owner manages emoji meanings directly in Supabase.

## Non-negotiable market rules

- Trade-channel messages are offers (`OFFER`), not completed trades.
- Completed-channel messages are community-reported agreements (`AGREEMENT`), not independently verified executions.
- W/F/L reactions are community sentiment only. They are not unit attribute votes and do not prove execution.
- Only independently verified `TRADE_CONFIRMED` rows count as confirmed executions/liquidity.
- Unknown emojis and ambiguous messages remain in manual `REVIEW`; never guess an emoji or invent offered/requested sides.
- Insufficient samples produce `OBSERVE`, not a trading instruction.
- The pipeline never updates `units.valor` or `unit_votes`.

## Environment and secrets

Copy `.env.example` to `.env` in the trusted backend environment. The Discord IDs are already configured. Keep `DISCORD_TOKEN`, `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` private. Never commit `.env`, print secret values in logs, or expose the service-role key to the browser.

## Windows quick start

1. Install Python 3.11 or newer once.
2. Double-click `CONFIGURAR_BOT.bat`.
3. In Notepad, fill `DISCORD_TOKEN`, `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`; save and close. W/F/L emoji labels default to `W`, `F`, `L`; if the server uses custom emoji, set `SI_W_EMOJI`, `SI_F_EMOJI`, `SI_L_EMOJI` to the exact emoji name or ID.
4. Double-click `INICIAR_BOT.bat` and leave its window open.

The setup script does not overwrite an existing `.env`. The service-role key stays in this local Python process and must never be uploaded to GitHub.

## Adapter status and current limits

The live adapter forwards create/edit/delete events and W/F/L reaction snapshots to the existing service, serializes message operations per message, retries bounded transient/service retry statuses, and retries the durable PENDING parser queue every 60 seconds. It only listens to the configured guild/channels. Bounded offline history recovery is not implemented yet; if the bot is offline, messages missed during that period are not automatically backfilled. W/F/L defaults are literal reaction names; configure the three `SI_*_EMOJI` values if your server uses different custom emoji.

## Supabase migration status

The migration `supabase/migrations/20261225180000_sorcerer_intelligence_semantics_wfl.sql` has been applied to the linked Supabase project and verified.

It adds `emoji_mapping.semantic_type` (`UNIT`, `TRAIT`, `PLUS`, `FOR`, `IGNORE`), the W/F/L snapshot table, the unique parser-version/message index, and the `service_role` UPDATE permission required by prediction evaluation. The existing JSONB GIN indexes were checked and intentionally not duplicated. RLS is enabled on the snapshot table; public roles have no access, while `service_role` can read and insert.

## Emoji mapping

The existing `emoji_type` column describes transport format (`CUSTOM` or `UNICODE`); `semantic_type` describes meaning. Only verified mappings are loaded.

- Custom Discord emoji: `emoji_type='CUSTOM'`, `discord_emoji_id` set, `raw_emoji_string` and `normalized_unicode` NULL. The parser resolves it by Discord ID, not by its display name.
- Unicode emoji: `emoji_type='UNICODE'`, with `raw_emoji_string` and `normalized_unicode` set to the emoji.
- Unit mapping: `semantic_type='UNIT'`, `unit_id` references `units.id`.
- Trait/PLUS/FOR/IGNORE mapping: use the matching `semantic_type` and leave `unit_id` NULL.
- Set `is_verified=true` only after confirming the meaning. Unknown tokens are logged in `emoji_discovery_log`.

After manual mapping changes, call `SorcererIntelligenceService.reprocess_review_queue(limit=200)`. Messages still missing FOR or a recognizable side remain in REVIEW.

## Adapter event contract

See [ADAPTER_CONTRACT.md](./ADAPTER_CONTRACT.md) for complete event examples.

- Create/edit: `service.handle_message(event)`. Required fields include `message_id`, `guild_id`, `channel_id`, author fields, original/current content and ISO-8601 creation time. Preserve first-seen content in `content_original`; send latest content in `content_current`.
- Delete: `service.handle_message_deleted(message_id, guild_id, channel_id)`. Soft-delete; do not erase records.
- W/F/L: `service.handle_reaction_snapshot(event)` with normalized key `W`, `F` or `L` and the current count, not a delta. Only the completed-trades channel is accepted.
- The core handles parsing, revision history, unknown-emoji discovery and incremental analytics. Do not write to Supabase directly from Discord handlers.
- Optional outage recovery is disabled by default. When explicitly enabled, scan only a bounded recent window (recommended 24 hours / 500 messages per channel), oldest-to-newest. Use `service.get_recovery_candidates(channel_id, after, before, limit)` for safe deletion reconciliation only after a complete Discord history scan. Never mark messages deleted based on a partial scan. See `ADAPTER_CONTRACT.md`.
- Use the official Discord bot account, `discord.py` on Python 3.11+, minimum channel permissions and no Administrator permission.

## Durable parser recovery

New and edited messages are stored as `PENDING` before parsing. If parsing or
its dependent persistence fails after that point, the message remains available
for retry. The trusted adapter should call
`service.reprocess_pending_queue(limit=200)` at startup and periodically
(recommended every 60 seconds). Each pass is bounded to 1000 rows and isolates
individual failures; unresolved rows remain pending.

Do not use the pending queue for `REVIEW` messages. Those intentionally require
manual emoji/format review and should be reprocessed with
`service.reprocess_review_queue(limit=200)` after a verified mapping change.
Both queues isolate per-message failures and report a `failed` count, so one
problematic row does not block the rest of the batch.
If the initial message save fails before a row exists, the adapter must retain
the gateway event and use the bounded Discord recovery procedure. A daily
analytics run reconciles data if an incremental refresh failed after parsing
was committed. Incremental and daily refreshes isolate errors per unit and expose
`units_failed`; a partial daily run causes the scheduled job to fail visibly.
When an event handler returns `RETRY_ANALYTICS`, the adapter must retry the same
idempotent message or reaction event (preserving W/F/L `captured_at`).

## Prediction evaluation recovery

Matured `prediction_history` rows are evaluated oldest-first in batches capped
at 1000. Each row transitions from `PENDING` only if it is still pending when
the conditional update runs; concurrent workers therefore cannot overwrite an
already completed evaluation. A row-level failure remains `PENDING` for a later
run, while other rows continue. Audit-read failures leave affected units'
evaluations pending. The daily job exits unsuccessfully if any evaluation row
fails, making the issue visible in Actions. Evaluation uses the last audited
official value at or before exact maturity, never a later current value.

## Analytics and publication

`si_core.analytics` aggregates current parser versions. Only distinct OFFER source messages contribute to offer/demand sample counts. AGREEMENT reports are tracked separately and contribute W/F/L sentiment for units in that report. They do not count as confirmed trades. Liquidity uses confirmed trades only.

The short-horizon estimate is relative to the official value snapshot and capped at ±15%. Current conservative defaults are 10 distinct OFFER messages per unit for sufficient market data and 5 W/F/L reactions for usable sentiment. These thresholds should be tuned only after real market observations.

The event service recalculates affected units after accepted message create/edit/delete events and W/F/L snapshots. The frontend polls the public AI panel every five minutes. The daily reconciliation/evaluation job is `python -m si_core.jobs`; it evaluates matured prediction history and publishes market history, statistics, predictions and recommendations. It must run only in a trusted backend with the service-role key.

The GitHub Actions workflow `.github/workflows/si-daily-analytics.yml` is scheduled for 03:20 UTC. It remains gated by repository variable `SI_ANALYTICS_ENABLED=true` for scheduled runs and requires Actions secrets `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`. Scheduled workflows run from the default branch, so the daily schedule is not active until this branch is reviewed and merged. Manual dispatch is available for controlled testing after secrets are configured.

## Frontend integration

The Vite frontend reads active predictions/recommendations and market statistics through the public Supabase REST API using `VITE_SUPABASE_ANON_KEY` only. It never receives the service-role key. The Predictions page refreshes every five minutes and displays AI recommendations only when the sample is sufficient; the existing local heuristic remains as fallback. The unit loader preserves `units.id` for safe joins.

## Tests

From `backend/`:

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
```


### Atomic message persistence (RPC)
Message creation/edits and revision numbering are serialized by
`si_save_discord_message(jsonb)` using a PostgreSQL row lock. Parser output
and the current `trades_log` interpretation are committed together through
`si_persist_message_parse(...)`. The parser sends the `edit_count` it read;
if a newer edit won the race, the RPC returns `STALE` and the core reloads and
retries up to three times. Both functions are `SECURITY INVOKER`; execution is
granted only to `service_role`. Migration
`20261225210000_sorcerer_message_atomicity.sql` has been applied to the linked Supabase
project and verified. No frontend or public role calls these RPCs.


### Atomic unknown-emoji discovery (applied and verified)
Unknown emoji observations are written through `si_record_unknown_emoji(...)`, not a client-side SELECT/INSERT/UPDATE sequence. PostgreSQL locks the discovery row and stores a unique `(discovery_id, message_id)` observation, so duplicate Discord deliveries and concurrent messages cannot double-count the same pair. Existing `sample_message_ids` were backfilled into the observation table where the referenced Discord messages still existed; the display sample remains capped at 100 IDs. Migration `20261226003000_sorcerer_emoji_discovery_atomicity.sql` is applied to the linked Supabase project and verified. RLS is enabled, public roles have no table access or RPC execution, and `service_role` has the required table, sequence and function privileges.


## Supabase transient failures

The core retries only idempotent message/discovery/parse RPC calls and the
schema-backed W/F/L snapshot RPC on recognized transient connection or
availability errors. Retries are bounded to three total attempts with
exponential backoff and jitter. Permission, schema, validation and constraint
errors are raised immediately. Do not wrap arbitrary database writes in a
generic retry loop: a timed-out INSERT may already have committed.

W/F/L snapshots use a generated UTC-second bucket and a unique key per
message/reaction/bucket. Duplicate gateway deliveries are upserted; within one
second, only the newest capture timestamp wins. Older out-of-order snapshots
return STALE and do not trigger analytics refresh.

### Atomic analytics publication (applied)

Daily per-unit publication now calls `si_publish_unit_analytics(...)` once. The
PostgreSQL function commits market history, market statistics, the active
prediction, its pending evaluation record, and the trading recommendation in
one transaction. It locks the corresponding `units` row to serialize concurrent
publishers for the same unit, but never changes `units.valor`.

The RPC is `SECURITY INVOKER` and execution is granted only to `service_role`.
Its same-day upsert behavior makes an ambiguous network retry safe: market
rows are upserted, the same day's prediction/recommendation are reused, and an
unchanged pending evaluation is not duplicated. A changed forecast revises the
single pending evaluation row. The RPC is wrapped in the bounded transient
retry helper because its database operation is idempotent.

Migrations `20261226020000_sorcerer_analytics_atomicity.sql` and
`20261226021000_sorcerer_analytics_expiry_alignment.sql` have been applied to
the linked Supabase project. A transaction-scoped test called the RPC twice
for one unit/day and observed exactly one market-history row, one statistics
row, one prediction, one pending history row and one recommendation; the test
then rolled back all test writes.


### Atomic W/F/L snapshot persistence (applied)

Migration `20261226030000_sorcerer_reaction_snapshot_idempotency.sql` adds a
generated UTC-second bucket and a unique key per message/reaction/bucket. The
`si_save_reaction_snapshot(...)` RPC uses an idempotent upsert, preserves the
latest capture timestamp within a second, rejects stale observations, and
rechecks source-message/channel/deletion state inside the transaction. It is
`SECURITY INVOKER`; only `service_role` can execute it or write snapshots.
