# Discord adapter contract — Sorcerer Intelligence

The Discord bot is an event adapter only. It must not implement parsing, market calculations, predictions, recommendations, or direct database writes.

## Configured Discord sources

- Guild: `1231455183632994384`
- Trade listings channel: `1231458151514247168`
- Completed-trades / W-F-L channel: `1231458313259188224`

Ignore all other guilds and channels. Do not require a user ID allowlist; emoji meanings are managed manually in Supabase.

## Runtime initialization

Use an official Discord bot account with `discord.py` (Python 3.11+). Never use a userbot.

Create one Supabase client in the trusted backend process with `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`. Never expose the service-role key to the browser, public logs, or source control.

```python
from supabase import create_client
from si_core.repository import SupabaseRepository
from si_core.service import DiscordSourceConfig, SorcererIntelligenceService

client = create_client(SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY)
repository = SupabaseRepository(client)
service = SorcererIntelligenceService(
    repository,
    DiscordSourceConfig(
        guild_id="1231455183632994384",
        trade_channel_id="1231458151514247168",
        completed_trades_channel_id="1231458313259188224",
    ),
)
```

## Message create/edit events

Call `service.handle_message(event)` for messages created or edited in either configured channel.

Required event fields: `message_id`, `guild_id`, `channel_id`, `author_discord_id`, `author_name`, `content_original`, `content_current`, `discord_created_at` (ISO-8601). Include nullable `discord_edited_at` when available.

```python
event = {
    "message_id": str(message.id),
    "guild_id": str(message.guild.id),
    "channel_id": str(message.channel.id),
    "author_discord_id": str(message.author.id),
    "author_name": message.author.display_name,
    "content_original": first_seen_content,
    "content_current": message.content,
    "discord_created_at": message.created_at.isoformat(),
    "discord_edited_at": message.edited_at.isoformat() if message.edited_at else None,
}
result = service.handle_message(event)
```

Preserve first-seen content in `content_original`; send the latest body as `content_current`. Use Discord message ID as the idempotency key. The core persists the message/revision, parses it with verified mappings, logs unknown emojis and refreshes affected unit analytics. Do not duplicate those operations in the bot.

## Message delete events

```python
service.handle_message_deleted(
    message_id=str(message_id),
    guild_id=str(guild_id),
    channel_id=str(channel_id),
)
```

Do not hard-delete database records. The core soft-deletes the source message and refreshes affected units.

The adapter must serialize create/edit/delete handling per message ID in gateway-received order. Do not process a later delete concurrently with an earlier create/edit for the same ID: the soft-delete operation updates an already-ingested row, so a race could otherwise allow a late create to appear after a delete. Different message IDs can be processed concurrently.

## W/F/L reaction events

Only process reactions on posts in the completed-trades channel. For each W/F/L reaction add/remove, fetch the message's current reaction counts and call `service.handle_reaction_snapshot(event)`.

Before forwarding a reaction, ensure the source post has been ingested through `service.handle_message(event)`. The reaction snapshot table has a foreign key to `discord_messages`; if the core returns `RETRY_AFTER_MESSAGE_INGEST`, fetch the original Discord message, ingest it, and retry the snapshot with the latest counts. Do not write a placeholder message or bypass the core.

Required fields: `message_id`, `guild_id`, `channel_id`, `emoji_key` normalized exactly to `W`, `F` or `L`, `count` as the current total (not a delta), and `is_completed_trade_channel=True`. Also include `captured_at` as an ISO-8601 timestamp captured immediately when the raw gateway event is received, before asynchronous work begins. This lets the analytics worker choose the newest observed count even if handlers complete database writes out of order.

```python
event = {
    "message_id": str(message.id),
    "guild_id": str(message.guild.id),
    "channel_id": str(message.channel.id),
    "emoji_key": "W",
    "count": current_w_reaction_count,
    "is_completed_trade_channel": True,
    "captured_at": gateway_event_received_at.isoformat(),
}
service.handle_reaction_snapshot(event)
```

The adapter must normalize the server's actual W/F/L reaction emoji names/IDs to W/F/L and ignore all other reactions. W/F/L is community sentiment only; it is not an attribute vote and does not prove execution.

## Bounded outage recovery

Live gateway events remain the default. Optional recovery is disabled unless `DISCORD_RECOVERY_ENABLED=true`. Suggested defaults: 24-hour lookback and 500 messages per channel (hard maximum 1000).

After a fresh identify or a reconnect that cannot resume the previous session, scan each configured channel over one fixed UTC window, oldest-to-newest. Request one more than the configured maximum; if the extra message exists, the scan is incomplete and deletion reconciliation must be skipped. Do not run overlapping scans.

Forward each extant message through `service.handle_message`. In the completed-trades channel, also forward current W/F/L counts, including zeros, through `service.handle_reaction_snapshot`; set `captured_at` immediately after reading those counts.

Only after a complete history scan, call `service.get_recovery_candidates(channel_id, after, before, limit)`. For each stored candidate absent from the complete live history set, call Discord `fetch_message`; soft-delete through `service.handle_message_deleted` only after a definitive NotFound. Permission or transient errors make deletion reconciliation incomplete; never infer deletion from a partial scan.

Recovery can restore extant messages and current reactions, and detect deletion of previously ingested messages. It cannot reconstruct content for a message created and deleted entirely while the bot was offline. The adapter must report this limitation and never perform unlimited history backfills.

## Manual emoji review

Unknown emojis are recorded automatically and messages remain in REVIEW. The owner maps the emoji in Supabase and marks the mapping verified. The bot must not guess meanings or silently substitute a unit.

Unknown emoji logging is atomic in the backend via `si_record_unknown_emoji`. Migration `20261226003000_sorcerer_emoji_discovery_atomicity.sql` has been applied to the linked Supabase project and verified. The RPC and observation table are restricted to `service_role`; the bot adapter must not call them directly.

After manual mapping changes, call:

```python
service.reprocess_review_queue(limit=200)
```

This reprocesses non-deleted REVIEW messages using the latest verified mappings and refreshes affected units. Messages that remain ambiguous stay in REVIEW.

## Mandatory boundaries

- Trade-channel messages are `OFFER`, not completed trades.
- Completed-channel messages are `AGREEMENT`, not independently verified executions.
- Never create `TRADE_CONFIRMED` unless independent confirmation evidence required by database constraints genuinely exists.
- Never write directly to `units.valor` or `unit_votes`.
- Never treat W/F/L as `unit_votes`.
- Never invent sides when FOR or either side is missing.
- Never guess unknown emojis.
- Do not write to the database directly from Discord event handlers; call the service methods above.
- Use retries with backoff for transient network failures, but do not retry permanent validation/constraint errors indefinitely.
- Handle reconnects, rate limits, duplicate gateway delivery, message edits/deletes and process restarts.
- Do not log tokens, service-role keys or secret environment values.

## Database prerequisite — already applied

The migration `supabase/migrations/20261225180000_sorcerer_intelligence_semantics_wfl.sql` has been applied to the linked Supabase project and verified. It adds emoji semantic types, W/F/L reaction snapshots, parser-version/message idempotency and the permission needed to evaluate prediction history. The existing JSONB GIN indexes were verified separately and were not duplicated.

The `trade_reaction_snapshots` table has RLS enabled, no public-role access, and `service_role` SELECT/INSERT privileges. The repository can therefore use `emoji_mapping.semantic_type` and persist reaction snapshots.

## Discord intents and permissions

```python
intents = discord.Intents.default()
intents.guilds = True
intents.guild_messages = True
intents.message_content = True
intents.guild_reactions = True
```

The bot needs View Channel, Read Message History and access to the configured channels. Do not request Administrator permission. Enable the privileged Message Content Intent in the Discord Developer Portal. For raw reaction add/remove events, fetch the affected message and read the current count for the W/F/L reaction before forwarding the snapshot.


## Atomic persistence requirements
- The adapter calls only `service.handle_message(...)`; it must not write
  `discord_messages`, `message_revisions` or `trades_log` directly.
- The backend uses `si_save_discord_message` to serialize inserts/edits and
  preserve one revision number per actual content change.
- Parser writes use `si_persist_message_parse` and an expected `edit_count`.
  If an edit lands while parsing, the core reloads the latest persisted body
  and retries. If it cannot stabilize after three attempts, it returns
  `RETRY`; the adapter should enqueue/retry that message event.
- Migrations `20261225210000_sorcerer_message_atomicity.sql` and
  `20261226003000_sorcerer_emoji_discovery_atomicity.sql` are applied and
  verified in the linked Supabase project. The RPCs are invoker-security
  functions and executable only by `service_role`; never expose that key to
  the browser.


## Durable parser retry queue

A message is first committed with `parser_status='PENDING'`. It becomes
`PROCESSED` or `REVIEW` only after parser output and the current trade row
are committed together. If parsing, unknown-emoji discovery or the parse RPC
fails after the message row was saved, it remains `PENDING` and is eligible
for a later bounded retry.

The adapter should call `service.reprocess_pending_queue(limit=200)` once
after startup and periodically (for example, every 60 seconds). The core reads
oldest-first, caps each batch at 1000, isolates failures per message and leaves
failed rows pending for the next pass. It refreshes analytics for units from
successfully parsed rows. Do not call this queue for `REVIEW` rows: those are
intentionally waiting for manual emoji/format correction and use
`service.reprocess_review_queue(limit=200)` after mappings change. That queue
also isolates per-message failures and reports a `failed` count, so one bad row
does not stop the remaining manual reviews.

Rows that never reached the database cannot enter this queue. The adapter must
still retain/retry a failed gateway event and use the bounded Discord history
recovery after a non-resumable reconnect. Daily analytics remains the backstop
for a transient incremental-analytics failure after parsing has already
committed.

## Transient Supabase failures

The core performs bounded retries (three attempts maximum, exponential backoff
with jitter) only for the idempotent RPCs that save message state, unknown-emoji
observations and parse results. Permanent errors (permissions, schema, invalid
payloads, constraints) fail immediately and must be logged without secrets.

The adapter must not acknowledge an event as successfully processed when a core
call raises or returns `RETRY`, `RETRY_AFTER_MESSAGE_INGEST` or
`RETRY_ANALYTICS`. Retain/retry the original event through its durable/recovery
mechanism, preserving per-message ordering. For W/F/L retries, preserve the
original gateway `captured_at`; the database RPC deduplicates by message, key
and UTC second and suppresses stale observations. The RPC itself is retried by
the core only because this database idempotency key makes it safe. Do not add a
blanket retry around non-idempotent database operations.

Incremental analytics isolates failures per unit and returns `units_failed`.
When the service returns `RETRY_ANALYTICS`, retry the same source event within
the adapter's bounded retry policy; message persistence and W/F/L snapshot
persistence are idempotent. The scheduled full analytics reconciliation is the
backstop. The daily job exits unsuccessfully if any unit publication fails, so
the problem is visible in GitHub Actions rather than silently reported as a
successful run.


## Idempotent W/F/L persistence

The adapter must forward current reaction counts (including zero) and the
gateway-received UTC `captured_at` timestamp. The core persists them through
`si_save_reaction_snapshot(...)`; do not insert into the snapshot table
directly. Duplicate events in the same UTC second update one row, and an older
out-of-order event returns `STALE` without refreshing analytics. The RPC
rechecks that the source message exists, belongs to the same channel and is
not deleted.
