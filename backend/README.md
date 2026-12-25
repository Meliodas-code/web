# Sorcerer Intelligence — backend core

This folder contains the deterministic parser and market-analytics core. The Discord bot is a separate adapter and must translate Discord events into these contracts.

## Rules

- Parse trade listings using verified emoji mappings only.
- Never guess an unknown emoji. Log it for administrator review and reprocess affected messages after verification.
- Ordinary trade-channel posts are offers, not completed exchanges.
- Completed-trade channel posts are user-reported completed trades, not independently verified executions.
- W/F/L reactions are community sentiment only. They are not unit attribute votes and do not prove execution.
- Only independently confirmed trades count as confirmed executions/liquidity.
- Insufficient samples produce no recommendation.
- Never update official units.valor from this pipeline.

## Environment

Copy .env.example to .env in the backend deployment environment. Fill Discord IDs and secrets there. Never commit .env, DISCORD_TOKEN, or SUPABASE_SERVICE_ROLE_KEY.

Required Discord configuration:
- DISCORD_GUILD_ID
- DISCORD_TRADE_CHANNEL_ID
- DISCORD_COMPLETED_TRADES_CHANNEL_ID
- DISCORD_ADMIN_USER_IDS (comma-separated IDs allowed to verify emoji meanings)

Required secrets:
- DISCORD_TOKEN
- SUPABASE_URL
- SUPABASE_SERVICE_ROLE_KEY

## Adapter event contract

New/edit/delete message events must include:
- message_id, guild_id, channel_id, author_discord_id, author_name
- content_original, content_current, discord_created_at
- discord_edited_at (nullable), message_type

Use Discord message_id as idempotency key. Upsert discord_messages by message_id. On edits, store the prior content in message_revisions before updating content_current and incrementing edit_count. Do not erase deleted messages; set is_deleted and deletion timestamps.

## Emoji discovery and manual verification

Load only emoji_mapping rows where is_verified=true. Mapping token is exact custom emoji markup (<:name:id> / <a:name:id>) or exact Unicode string. Supported emoji_type: UNIT, TRAIT, PLUS, FOR, IGNORE. A UNIT mapping requires unit_id referencing units.id.

Unknown custom emojis: upsert/increment emoji_discovery_log by emoji identity, update last_seen_at, frequency_count and sample_message_ids. Mark UNMAPPED and keep the message NEEDS_REVIEW. Only configured Discord admins may verify mappings. Resolve unit names against units; never create units from free text. Once verified, set verified_by and verified_at, resolve discovery, and reprocess affected messages.

## Parse and trade persistence

Call parse_trade_message(content, verified_mappings, source_kind, parser_version).
- Trade channel: source_kind=TRADE_OFFER and trade_type=TRADE_OFFER.
- Completed-trade channel: source_kind=COMPLETED_TRADE and trade_type=TRADE_REPORTED.
- Unknown emoji, missing FOR, missing side or ambiguous parsing => NEEDS_REVIEW; do not invent sides.
- Keep one current trades_log row per source message. On edit, mark old parse row non-current and add a new parser-version row.
- A reported completed trade is NOT database-confirmed. Only mark TRADE_CONFIRMED after independent confirmation by both participants and valid evidence required by the database trigger. Never fabricate confirmation IDs.

## W/F/L

Collect reaction snapshots for posts in DISCORD_COMPLETED_TRADES_CHANNEL_ID only. Validate that the source is that channel before aggregation. Do not write W/F/L into vote_events: that table is reserved for formal unit-value proposals.

The inspected schema has no dedicated W/F/L persistence columns/table. Keep raw reaction snapshots in an adapter-side durable queue until a reviewed migration adds an appropriate model; do not silently overload vote_events.

## Analytics

Use deduplicated TRADE_OFFER and TRADE_REPORTED observations for demand/interest. Only TRADE_CONFIRMED contributes to confirmed execution counts/liquidity. Deduplicate edits and avoid counting repeated messages as separate completed trades. Persist daily market_history, market_statistics, predictions, prediction_history and trade_recommendations using exact existing columns and UTC timestamps.

Run tests from this folder with: python -m pip install -e . && python -m pytest
