# Discord adapter contract — Sorcerer Intelligence

This document is the complete boundary for the separate Discord bot. The bot is an event adapter only. It must not implement parsing, market calculations, predictions, recommendations, or direct database writes.

## Configured Discord sources

- Guild: `1231455183632994384`
- Trade listings channel: `1231458151514247168`
- Completed-trades / W-F-L channel: `1231458313259188224`

Ignore all other guilds and channels. Do not require a user ID allowlist; emoji meanings are managed manually in Supabase.

## Runtime initialization

Use an official Discord bot account with `discord.py` (Python 3.11+). Never use a userbot.

Create one Supabase client in the trusted backend process with `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY`. Never expose the service-role key to the browser, public logs, or source control.

Initialize the core once:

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

The package loads `.env` via python-dotenv. The adapter may also load its environment before creating the Discord client.

## Message create/edit events

Call `service.handle_message(event)` for messages created or edited in either configured channel.

Required event fields:

| Field | Type | Meaning |
|---|---|---|
| `message_id` | string | Discord message ID |
| `guild_id` | string | Server ID |
| `channel_id` | string | Source channel ID |
| `author_discord_id` | string | Author ID |
| `author_name` | string | Display name |
| `content_original` | string | First-seen content; preserve on edits |
| `content_current` | string | Current Discord content |
| `discord_created_at` | ISO-8601 string | Original creation time |
| `discord_edited_at` | ISO-8601 or null | Latest edit timestamp |
| `message_type` | string, optional | Adapter metadata; core classifies it |

Example:

```python
event = {
    "message_id": str(message.id),
    "guild_id": str(message.guild.id),
    "channel_id": str(message.channel.id),
    "author_discord_id": str(message.author.id),
    "author_name": message.author.display_name,
    "content_original": message.content if not message.edited_at else before.content,
    "content_current": message.content,
    "discord_created_at": message.created_at.isoformat(),
    "discord_edited_at": message.edited_at.isoformat() if message.edited_at else None,
}
result = service.handle_message(event)
```

The service persists the message, preserves edit revisions, parses it using verified emoji mappings, records unknown emojis, and refreshes affected unit analytics immediately. Do not duplicate those operations in the bot.

For edits, preserve the first content as `content_original`; send the latest body as `content_current`. Use Discord message ID as the idempotency key.

## Message delete events

Call:

```python
service.handle_message_deleted(
    message_id=str(message_id),
    guild_id=str(guild_id),
    channel_id=str(channel_id),
)
```

Do not hard-delete database records. The core soft-deletes the source message and refreshes affected unit analytics.

## W/F/L reaction events

Only process reactions on posts in the completed-trades channel. For each W/F/L reaction add/remove, fetch the message's current reaction counts and call `service.handle_reaction_snapshot(event)`.

Required fields:

| Field | Type | Meaning |
|---|---|---|
| `message_id` | string | Completed-trade post ID |
| `guild_id` | string | Server ID |
| `channel_id` | string | Must be the configured completed-trades channel |
| `emoji_key` | string | Normalized exactly to `W`, `F` or `L` |
| `count` | integer | Current total count for that reaction, not a +1/-1 delta |
| `is_completed_trade_channel` | boolean | Must be `true` |

Example:

```python
event = {
    "message_id": str(message.id),
    "guild_id": str(message.guild.id),
    "channel_id": str(message.channel.id),
    "emoji_key": "W",
    "count": current_w_reaction_count,
    "is_completed_trade_channel": True,
}
service.handle_reaction_snapshot(event)
```

After saving a snapshot, the core recalculates the units involved in that reported trade. W/F/L is community sentiment only; it is not an attribute vote and does not prove execution.

The adapter must normalize the server's actual W/F/L reaction emoji names/IDs to W/F/L. Ignore all other reactions.

## Manual emoji review

Unknown emojis are recorded automatically and messages remain in REVIEW. The owner maps the emoji in Supabase and marks the mapping verified. The bot must not guess meanings or silently substitute a unit.

After manual mapping changes, call:

```python
service.reprocess_review_queue(limit=200)
```

This reprocesses non-deleted REVIEW messages using the latest verified mappings and refreshes the affected units. It is safe to run periodically; messages still ambiguous remain in REVIEW.

## Mandatory boundaries

- Trade-channel messages are `OFFER`, not completed trades.
- Completed-channel messages are `AGREEMENT`, not independently verified executions.
- Never create `TRADE_CONFIRMED` unless the independent confirmation evidence required by the database constraints is genuinely present.
- Never write directly to `units.valor` or `unit_votes`.
- Never treat W/F/L as `unit_votes`.
- Never invent sides when FOR or either side is missing.
- Never guess unknown emojis.
- Do not write to the database directly from Discord event handlers; call the service methods above.
- Use retries with backoff for transient network failures, but do not retry permanent validation/constraint errors indefinitely.
- Handle reconnects, rate limits, duplicate gateway delivery, message edits/deletes, and process restarts.
- Do not log tokens, service-role keys, or full secret environment values.

## Database prerequisite

The migration `supabase/migrations/20261225180000_sorcerer_intelligence_semantics_wfl.sql` must be reviewed and applied before starting the bot. It adds emoji semantic types, W/F/L snapshots, JSONB lookup indexes, and the permission needed to evaluate prediction history. It has not been executed by this project workflow.


## Discord intents and permissions

Enable the intents needed to receive message content, message edits/deletes and reactions:

```python
intents = discord.Intents.default()
intents.guilds = True
intents.guild_messages = True
intents.message_content = True
intents.guild_reactions = True
```

The bot needs View Channel, Read Message History and access to the configured channels. Do not request Administrator permission. Enable the privileged Message Content Intent for the bot in the Discord Developer Portal. For raw reaction add/remove events, fetch the affected message and read the current count for the W/F/L reaction before forwarding the snapshot.
