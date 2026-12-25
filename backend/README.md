# Sorcerer Intelligence — backend core

This folder contains the deterministic parser and market-analytics core. The Discord bot is a separate adapter and must translate Discord events into these contracts.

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

New/edit/delete message events must include message_id, guild_id, channel_id, author_discord_id, author_name, content_original, content_current, discord_created_at, nullable discord_edited_at and message_type.

Use Discord message_id as idempotency key. Upsert discord_messages by message_id. On edits, store the prior content in message_revisions before updating content_current and incrementing edit_count. Do not erase deleted messages; set is_deleted and deletion timestamps.

## Emoji discovery and manual verification

The current database emoji_type column means transport format only: CUSTOM or UNICODE. The migration in supabase/migrations adds semantic_type (UNIT, TRAIT, PLUS, FOR, IGNORE), which is the meaning selected by an administrator. Load only emoji_mapping rows where is_verified=true. A UNIT mapping requires unit_id referencing units.id.

Unknown custom emojis: upsert/increment emoji_discovery_log by emoji identity, update last_seen_at, frequency_count and sample_message_ids. Mark UNMAPPED and keep the message in REVIEW. Only configured Discord admins may verify mappings. Resolve unit names against units; never create units from free text. Once verified, set verified_by and verified_at, resolve discovery, and reprocess affected messages.

## Parse and trade persistence

Call parse_trade_message(content, verified_mappings, source_kind, parser_version).
- Trade channel: source_kind=TRADE_OFFER and trade_type=OFFER.
- Completed-trade channel: source_kind=COMPLETED_TRADE and trade_type=AGREEMENT.
- Unknown emoji, missing FOR, missing side or ambiguous parsing => parser returns NEEDS_REVIEW; persist discord_messages.parser_status=REVIEW and do not invent sides. Successful parses persist PROCESSED.
- Keep one current trades_log row per source message. On edit, mark old parse row non-current and add a new parser-version row.
- A reported AGREEMENT is NOT database-confirmed. Only mark TRADE_CONFIRMED after independent confirmation by both participants and valid evidence required by the database trigger. Never fabricate confirmation IDs.

## W/F/L

Collect reaction snapshots for posts in DISCORD_COMPLETED_TRADES_CHANNEL_ID only. The migration adds trade_reaction_snapshots; store W/F/L count snapshots there, not in vote_events. vote_events is reserved for formal unit-value proposals.

## Analytics

Use deduplicated OFFER and AGREEMENT observations for demand/interest. Persist recommendation action labels exactly as ACQUIRE, TRADE_OUT, HOLD, OPPORTUNITY or OBSERVE (the current database CHECK constraint). Only TRADE_CONFIRMED contributes to confirmed execution counts/liquidity. Deduplicate edits and avoid counting repeated messages as separate completed trades. Persist daily market_history, market_statistics, predictions, prediction_history and trade_recommendations using exact existing columns and UTC timestamps.

Run tests from this folder with: python -m pip install -e . && python -m pytest
