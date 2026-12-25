# Sorcerer Intelligence — backend core

This folder contains the deterministic parser and market-analytics core. The Discord bot is a separate adapter and must translate Discord events into these contracts.

## Discord server configuration

- Guild ID: `1231455183632994384`
- Trade channel ID: `1231458151514247168`
- Completed-trades / W-F-L channel ID: `1231458313259188224`

The adapter must ignore messages and reactions from other guilds/channels. The owner will manage emoji mappings directly in Supabase; no Discord user ID allowlist or bot-side emoji administration command is required. Unknown emojis must be logged as unresolved and reprocessed after their mapping is manually verified in the database.

## Rules

- Parse trade listings using verified emoji mappings only.
- Never guess an unknown emoji. Log it for administrator review and reprocess affected messages after verification.
- Ordinary trade-channel posts are offers, not completed exchanges.
- Completed-trade channel posts are community-reported agreements, not independently verified executions.
- W/F/L reactions are community sentiment only. They are not unit attribute votes and do not prove execution.
- Only independently confirmed trades count as confirmed executions/liquidity.
- Insufficient samples produce no recommendation.
- Never update official units.valor from this pipeline.

## Environment

Copy .env.example to .env in the backend deployment environment. The three Discord IDs above are already filled in. Add the secrets privately. Never commit .env, DISCORD_TOKEN, or SUPABASE_SERVICE_ROLE_KEY.

Required secrets:
- DISCORD_TOKEN
- SUPABASE_URL
- SUPABASE_SERVICE_ROLE_KEY

## Adapter event contract

New/edit/delete message events must include message_id, guild_id, channel_id, author_discord_id, author_name, content_original, content_current, discord_created_at, nullable discord_edited_at and message_type.

Use Discord message_id as idempotency key. Upsert discord_messages by message_id. On edits, store the prior content in message_revisions before updating content_current and incrementing edit_count. Do not erase deleted messages; set is_deleted and deletion timestamps.

## Emoji discovery and manual verification

The current database emoji_type column means transport format only: CUSTOM or UNICODE. The migration in supabase/migrations adds semantic_type (UNIT, TRAIT, PLUS, FOR, IGNORE), which is the meaning selected by the owner. Load only emoji_mapping rows where is_verified=true. A UNIT mapping requires unit_id referencing units.id.

Unknown custom emojis: upsert/increment emoji_discovery_log by emoji identity, update last_seen_at, frequency_count and sample_message_ids. Mark UNMAPPED and keep the message in REVIEW. Do not guess meanings. The owner manually updates emoji_mapping in Supabase, marks the mapping verified, resolves the discovery entry and triggers reprocessing of affected messages.

## Parse and trade persistence

Call parse_trade_message(content, verified_mappings, source_kind, parser_version).
- Trade channel: source_kind=TRADE_OFFER and trade_type=OFFER.
- Completed-trade channel: source_kind=COMPLETED_TRADE and trade_type=AGREEMENT.
- Unknown emoji, missing FOR, missing side or ambiguous parsing => parser returns NEEDS_REVIEW; persist discord_messages.parser_status=REVIEW and do not invent sides. Successful parses persist PROCESSED.
- Keep one current trades_log row per source message. On edit, mark old parse row non-current and add a new parser-version row.
- A reported AGREEMENT is NOT database-confirmed. Only mark TRADE_CONFIRMED after independent confirmation by both participants and valid evidence required by the database trigger. Never fabricate confirmation IDs.

## W/F/L

Collect reaction snapshots for posts in the completed-trades channel only. Store W/F/L count snapshots in trade_reaction_snapshots, not in vote_events. vote_events is reserved for formal unit-value proposals.

## Analytics

Use deduplicated OFFER and AGREEMENT observations for demand/interest. Persist recommendation action labels exactly as ACQUIRE, TRADE_OUT, HOLD, OPPORTUNITY or OBSERVE (the current database CHECK constraint). Only TRADE_CONFIRMED contributes to confirmed execution counts/liquidity. Deduplicate edits and avoid counting repeated messages as separate completed trades. Persist daily market_history, market_statistics, predictions, prediction_history and trade_recommendations using exact existing columns and UTC timestamps.

Run tests from this folder with: python -m pip install -e . && python -m pytest


## Application service boundary

The Discord adapter should call `SorcererIntelligenceService.handle_message(event)` for create/edit events and `handle_reaction_snapshot(event)` for W/F/L reaction-count snapshots. The service validates the configured guild and channel IDs before touching persistence. It contains no Discord SDK dependency.

The Supabase repository requires the semantic-emoji/W-F-L migration to be applied first because it reads `emoji_mapping.semantic_type` and writes `trade_reaction_snapshots`. Until then, the deterministic parser can still be tested independently, but live persistence must remain disabled.

Run the backend tests from `backend/`:
```bash
python -m pip install -e ".[dev]"
python -m pytest -q
```


## Market analytics engine

`si_core.analytics` is a deterministic first-pass analytics engine. It aggregates only current parser versions, counts OFFER/AGREEMENT separately from TRADE_CONFIRMED, and attributes W/F/L sentiment only to the units appearing in that completed-trade post. Liquidity uses confirmed trades only; community-reported agreements never count as confirmed executions.

The short-horizon forecast is relative to the official value snapshot and is capped at ±15%. Insufficient sample size keeps the official value as the estimate and returns OBSERVE. The forecast never writes to `units.valor`. Current defaults are 10 distinct source messages per unit for market sufficiency and 5 W/F/L reactions for usable community sentiment. These are conservative starting thresholds and should be tuned only after observing real data.

The analytics module returns payloads; scheduled persistence into market_history, market_statistics, predictions, prediction_history and trade_recommendations is the next integration layer. Do not publish predictions until the semantic/W-F-L migration and repository integration have been reviewed.


## Scheduled publication

A trusted scheduled worker may load `units`, current `trades_log` rows, message authors and W/F/L snapshots, call `build_unit_observations`, then call `calculate_unit_forecast` per unit and `repository.persist_unit_analytics(...)`. The persistence method upserts daily history/statistics and replaces the active prediction/recommendation while retaining prediction history. Run it at most once per unit per daily calculation cycle. It must not be exposed as an unauthenticated frontend endpoint and must never update `units.valor`.


The initial scheduled worker is `si_core.worker.run_daily_analytics(repository)`. It reads unit values, current parser rows, author IDs and the latest W/F/L snapshot per message/reaction, then publishes one daily aggregate per unit. Configure it as a private UTC daily job after the migration and integration tests are complete. It is intentionally not exposed as an HTTP route.


## Daily automation

The private job entrypoint is `python -m si_core.jobs`. It evaluates matured predictions first, then calculates and publishes the new daily market snapshot. A GitHub Actions workflow is provided at `.github/workflows/si-daily-analytics.yml` for 03:20 UTC daily execution and manual dispatch.

Before enabling it, add repository Actions secrets named `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`. Never place these values in workflow YAML or frontend code. GitHub scheduled workflows run from the repository's default branch, so the schedule becomes active after this branch is reviewed and merged into main. The manual workflow can be dispatched against a branch where GitHub permits it.


Demand calculations use only distinct OFFER messages from the configured trade channel. AGREEMENT reports from the completed-trades channel are tracked separately and contribute only their W/F/L community sentiment; they do not inflate offer counts, demand, active offer users or the minimum sample size. Only TRADE_CONFIRMED contributes to confirmed execution/liquidity metrics.


The scheduled workflow is gated by the repository Actions variable `SI_ANALYTICS_ENABLED=true`. Keep it unset/false until the semantic/W-F-L migration has been reviewed and applied and the private service-role secrets are configured. Manual dispatch is available for controlled testing after setup.

### Exact Discord reaction event

For each W/F/L reaction-count update, the adapter passes `message_id`, `guild_id`, `channel_id`, `emoji_key` (normalized to `W`, `F` or `L`), `count` (the current count for that reaction, not a delta), and `is_completed_trade_channel=true`. Send the current total so snapshots can be compared over time; do not send +1/-1 deltas.


### Exact emoji mapping fields

The existing database CHECK constraints require custom Discord emojis to use `emoji_type='CUSTOM'`, `discord_emoji_id` set, and both `raw_emoji_string` and `normalized_unicode` NULL. The parser therefore resolves custom emoji by Discord ID; it does not depend on the name portion of `<:name:id>`.

For a custom unit emoji, set `semantic_type='UNIT'`, `unit_id` to the matching `units.id`, `display_name` to the unit label, and `is_verified=true`. For a trait, PLUS, FOR or IGNORE custom emoji, use the corresponding `semantic_type`, leave `unit_id` NULL, and verify it. For Unicode emojis, use `emoji_type='UNICODE'` and set both `raw_emoji_string` and `normalized_unicode` to the Unicode emoji. After creating the mapping, set the matching discovery row status to `MAPPED`.


## Frontend read integration

The Vite frontend reads active predictions and recommendations plus the latest market statistics through the public Supabase REST API using only `VITE_SUPABASE_ANON_KEY`. It never receives the service-role key. The Predictions page refreshes the AI panel every five minutes and displays only units whose market sample is marked sufficient; the existing local heuristic panel remains below as a fallback. The unit loader preserves `units.id` so backend records can be joined safely without matching names.


After manually verifying new emoji mappings, the adapter/operator can call `SorcererIntelligenceService.reprocess_review_queue(limit=200)`. It re-runs non-deleted messages in REVIEW using the latest verified mappings and updates their current parser-version row without duplicating it. Messages that still lack a FOR separator or a recognizable side remain in REVIEW.


## Event-driven refresh

After each accepted create/edit/delete event, the application service refreshes only the units affected by that message. W/F/L reaction-count updates refresh the units in the corresponding completed-trade post. The incremental worker uses JSONB containment queries against `offered_items` and `requested_items`; the migration adds GIN indexes for these lookups. The Predictions page polls public data every five minutes. The daily job remains as a reconciliation/evaluation pass, not the only update mechanism.

Intraday changes update the active prediction row and create a new `prediction_history.evaluation_revision` only when the forecast actually changes. Repeated delivery of the same event/forecast does not create duplicate history revisions.
