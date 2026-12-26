from __future__ import annotations

import argparse
import asyncio
import logging
import os
from datetime import datetime, timezone
from typing import Any

import discord
from dotenv import load_dotenv
from supabase import create_client

from si_core.repository import SupabaseRepository
from si_core.service import DiscordSourceConfig, SorcererIntelligenceService

LOGGER = logging.getLogger("sorcerer.discord")


def _required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"Falta configurar {name} en backend/.env")
    return value


def _positive_id(name: str, default: str) -> str:
    value = os.getenv(name, default).strip()
    if not value.isdigit() or int(value) <= 0:
        raise ValueError(f"{name} debe ser un ID numérico válido")
    return value


def load_config() -> dict[str, Any]:
    return {
        "token": _required("DISCORD_TOKEN"),
        "supabase_url": _required("SUPABASE_URL"),
        "service_role_key": _required("SUPABASE_SERVICE_ROLE_KEY"),
        "guild_id": _positive_id("DISCORD_GUILD_ID", "1231455183632994384"),
        "trade_channel_id": _positive_id("DISCORD_TRADE_CHANNEL_ID", "1231458151514247168"),
        "completed_channel_id": _positive_id("DISCORD_COMPLETED_TRADES_CHANNEL_ID", "1231458313259188224"),
        "w_emoji": os.getenv("SI_W_EMOJI", "W").strip(),
        "f_emoji": os.getenv("SI_F_EMOJI", "F").strip(),
        "l_emoji": os.getenv("SI_L_EMOJI", "L").strip(),
        "recovery_enabled": os.getenv("DISCORD_RECOVERY_ENABLED", "true").strip().lower() in {"1", "true", "yes", "on"},
        "recovery_lookback_hours": int(os.getenv("DISCORD_RECOVERY_LOOKBACK_HOURS", "24")),
        "recovery_max_messages": int(os.getenv("DISCORD_RECOVERY_MAX_MESSAGES_PER_CHANNEL", "500")),
    }


def _emoji_matches(emoji: discord.PartialEmoji, configured: str) -> bool:
    configured = configured.strip()
    if not configured:
        return False
    return configured in {str(emoji), emoji.name or "", str(emoji.id or "")}


class SorcererBot(discord.Client):
    def __init__(self, config: dict[str, Any], service: SorcererIntelligenceService):
        intents = discord.Intents.default()
        intents.guilds = True
        intents.guild_messages = True
        intents.message_content = True
        intents.guild_reactions = True
        super().__init__(intents=intents)
        self.config = config
        self.service = service
        self._message_locks: dict[str, asyncio.Lock] = {}
        self._pending_task: asyncio.Task | None = None
        self._has_connected = False
        self._recovery_lock = asyncio.Lock()

    def _allowed(self, guild_id: int | None, channel_id: int) -> bool:
        return (
            guild_id is not None
            and str(guild_id) == self.config["guild_id"]
            and str(channel_id) in {
                self.config["trade_channel_id"],
                self.config["completed_channel_id"],
            }
        )

    def _lock_for(self, message_id: str) -> asyncio.Lock:
        lock = self._message_locks.get(message_id)
        if lock is None:
            lock = asyncio.Lock()
            self._message_locks[message_id] = lock
        if len(self._message_locks) > 5000:
            self._message_locks = {
                key: value for key, value in self._message_locks.items() if value.locked()
            }
        return lock

    @staticmethod
    def _message_event(message: discord.Message, original: str | None = None) -> dict[str, Any]:
        return {
            "message_id": str(message.id),
            "guild_id": str(message.guild.id),
            "channel_id": str(message.channel.id),
            "author_discord_id": str(message.author.id),
            "author_name": getattr(message.author, "display_name", message.author.name),
            "content_original": message.content if original is None else original,
            "content_current": message.content,
            "discord_created_at": message.created_at.astimezone(timezone.utc).isoformat(),
            "discord_edited_at": (
                message.edited_at.astimezone(timezone.utc).isoformat()
                if message.edited_at else None
            ),
        }

    async def _service_call(self, callback, *args, **kwargs):
        return await asyncio.to_thread(callback, *args, **kwargs)

    async def _retry_message(self, event: dict[str, Any]) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                result = await self._service_call(self.service.handle_message, event)
                if result.get("status") not in {"RETRY", "RETRY_ANALYTICS"}:
                    return result
                last_error = RuntimeError(f"Core returned {result.get('status')}")
            except (ValueError, TypeError):
                raise
            except Exception as exc:
                last_error = exc
            if attempt < 2:
                await asyncio.sleep(2 ** attempt)
        assert last_error is not None
        raise last_error

    async def _process_message(self, message: discord.Message, original: str | None = None) -> None:
        if message.guild is None or not self._allowed(message.guild.id, message.channel.id):
            return
        if self.user and message.author.id == self.user.id:
            return
        event = self._message_event(message, original)
        async with self._lock_for(str(message.id)):
            result = await self._retry_message(event)
        LOGGER.info("message status=%s id=%s channel=%s", result.get("status"), message.id, message.channel.id)

    async def on_ready(self) -> None:
        LOGGER.info("Conectado como %s; servidor y canales configurados.", self.user)
        if self.config["recovery_enabled"] and not self._has_connected:
            await self._recover_recent_history()
        self._has_connected = True
        if self._pending_task is None:
            self._pending_task = asyncio.create_task(self._pending_retry_loop())

    async def on_resumed(self) -> None:
        LOGGER.info("Sesión de Discord reanudada; no hace falta recuperar historial.")

    async def _recover_recent_history(self) -> None:
        if self._recovery_lock.locked():
            LOGGER.warning("Recuperación omitida: ya hay un escaneo en curso.")
            return
        async with self._recovery_lock:
            hours = int(self.config["recovery_lookback_hours"])
            maximum = int(self.config["recovery_max_messages"])
            if not 1 <= hours <= 168 or not 1 <= maximum <= 1000:
                LOGGER.error("Recuperación desactivada: lookback debe ser 1-168 h y máximo 1-1000.")
                return

            end = datetime.now(timezone.utc)
            start = datetime.fromtimestamp(end.timestamp() - hours * 3600, tz=timezone.utc)
            channels = (self.config["trade_channel_id"], self.config["completed_channel_id"])
            LOGGER.info("Recuperación limitada: últimas %s horas, máximo %s mensajes por canal.", hours, maximum)
            for channel_id in channels:
                try:
                    channel = self.get_channel(int(channel_id))
                    if channel is None:
                        channel = await self.fetch_channel(int(channel_id))
                    if not hasattr(channel, "history") or getattr(channel, "guild", None) is None:
                        LOGGER.error("Canal %s no es un canal de servidor accesible.", channel_id)
                        continue
                    if str(channel.guild.id) != self.config["guild_id"]:
                        LOGGER.error("Canal %s pertenece a otro servidor; recuperación omitida.", channel_id)
                        continue

                    found: set[str] = set()
                    scanned = 0
                    overflow = False
                    async for message in channel.history(limit=maximum + 1, after=start, before=end, oldest_first=True):
                        if scanned >= maximum:
                            overflow = True
                            break
                        scanned += 1
                        if message.author.bot:
                            continue
                        found.add(str(message.id))
                        try:
                            await self._process_message(message)
                            if str(channel_id) == self.config["completed_channel_id"]:
                                captured_at = datetime.now(timezone.utc).isoformat()
                                for key in ("w", "f", "l"):
                                    emoji = discord.PartialEmoji.from_str(self.config[f"{key}_emoji"])
                                    await self._reaction_snapshot(message, emoji, captured_at)
                        except Exception:
                            LOGGER.exception("No se pudo recuperar el mensaje %s.", message.id)

                    if overflow:
                        LOGGER.warning("Canal %s supera el límite; se omite reconciliación de eliminaciones.", channel_id)
                        continue

                    try:
                        candidates = await self._service_call(
                            self.service.get_recovery_candidates,
                            str(channel_id), start.isoformat(), end.isoformat(), 1000,
                        )
                    except Exception:
                        LOGGER.exception("No se pudieron consultar candidatos del canal %s.", channel_id)
                        continue
                    if len(candidates) >= 1000:
                        LOGGER.warning("Canal %s tiene al menos 1000 candidatos; borrados no reconciliados.", channel_id)
                        continue

                    deleted = 0
                    incomplete = False
                    for candidate in candidates:
                        message_id = str(candidate["message_id"])
                        if message_id in found:
                            continue
                        try:
                            await channel.fetch_message(int(message_id))
                        except discord.NotFound:
                            try:
                                result = await self._service_call(
                                    self.service.handle_message_deleted,
                                    message_id, self.config["guild_id"], str(channel_id),
                                )
                                if result.get("status") == "RETRY_ANALYTICS":
                                    await self._service_call(
                                        self.service.handle_message_deleted,
                                        message_id, self.config["guild_id"], str(channel_id),
                                    )
                                deleted += 1
                            except Exception:
                                incomplete = True
                                LOGGER.exception("No se pudo marcar como eliminado %s.", message_id)
                        except (discord.Forbidden, discord.HTTPException):
                            incomplete = True
                            LOGGER.exception("No se pudo verificar %s; no se marcará como eliminado.", message_id)
                    LOGGER.info("Recuperación canal %s: %s leídos, %s borrados confirmados%s.",
                        channel_id, scanned, deleted, " (incompleta)" if incomplete else "")
                except (discord.Forbidden, discord.HTTPException):
                    LOGGER.exception("No se pudo leer historial del canal %s.", channel_id)
                except Exception:
                    LOGGER.exception("Falló recuperación del canal %s; no se inferirán eliminaciones.", channel_id)

    async def _pending_retry_loop(self) -> None:
        await asyncio.sleep(2)
        while not self.is_closed():
            try:
                result = await self._service_call(self.service.reprocess_pending_queue, limit=200)
                LOGGER.info("pending queue: %s", result)
            except Exception:
                LOGGER.exception("No se pudo procesar la cola pendiente; se reintentará.")
            await asyncio.sleep(60)

    async def on_message(self, message: discord.Message) -> None:
        await self._process_message(message)

    async def on_message_edit(self, before: discord.Message, after: discord.Message) -> None:
        await self._process_message(after, original=before.content)

    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        if not self._allowed(payload.guild_id, payload.channel_id):
            return
        async with self._lock_for(str(payload.message_id)):
            result = await self._service_call(
                self.service.handle_message_deleted,
                str(payload.message_id),
                str(payload.guild_id),
                str(payload.channel_id),
            )
            if result.get("status") == "RETRY_ANALYTICS":
                result = await self._service_call(
                    self.service.handle_message_deleted,
                    str(payload.message_id),
                    str(payload.guild_id),
                    str(payload.channel_id),
                )
        LOGGER.info("delete status=%s id=%s", result.get("status"), payload.message_id)

    def _reaction_key(self, emoji: discord.PartialEmoji) -> str | None:
        for key, env_name in (("W", "w_emoji"), ("F", "f_emoji"), ("L", "l_emoji")):
            if _emoji_matches(emoji, self.config[env_name]):
                return key
        return None

    async def _reaction_snapshot(
        self,
        message: discord.Message,
        emoji: discord.PartialEmoji,
        captured_at: str,
    ) -> dict[str, Any]:
        key = self._reaction_key(emoji)
        if key is None:
            return {"status": "IGNORED", "reason": "unknown_reaction_emoji"}
        count = 0
        for reaction in message.reactions:
            if _emoji_matches(discord.PartialEmoji.from_str(str(reaction.emoji)), self.config[key.lower() + "_emoji"]):
                count = int(reaction.count)
                break
        event = {
            "message_id": str(message.id),
            "guild_id": str(message.guild.id),
            "channel_id": str(message.channel.id),
            "emoji_key": key,
            "count": count,
            "is_completed_trade_channel": True,
            "captured_at": captured_at,
        }
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                result = await self._service_call(self.service.handle_reaction_snapshot, event)
                if result.get("status") == "RETRY_AFTER_MESSAGE_INGEST":
                    await self._retry_message(self._message_event(message))
                    result = await self._service_call(self.service.handle_reaction_snapshot, event)
                if result.get("status") != "RETRY_ANALYTICS":
                    return result
                last_error = RuntimeError("Core returned RETRY_ANALYTICS for reaction snapshot")
            except (ValueError, TypeError):
                raise
            except Exception as exc:
                last_error = exc
            if attempt < 2:
                await asyncio.sleep(2 ** attempt)
        assert last_error is not None
        raise last_error

    async def _handle_raw_reaction(self, payload: discord.RawReactionActionEvent) -> None:
        captured_at = datetime.now(timezone.utc).isoformat()
        if not self._allowed(payload.guild_id, payload.channel_id):
            return
        if str(payload.channel_id) != self.config["completed_channel_id"]:
            return
        emoji = payload.emoji
        if self._reaction_key(emoji) is None:
            return
        channel = self.get_channel(payload.channel_id)
        if channel is None:
            channel = await self.fetch_channel(payload.channel_id)
        message = await channel.fetch_message(payload.message_id)
        async with self._lock_for(str(payload.message_id)):
            result = await self._reaction_snapshot(message, emoji, captured_at)
        LOGGER.info("reaction status=%s key=%s id=%s", result.get("status"), self._reaction_key(emoji), payload.message_id)

    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        await self._handle_raw_reaction(payload)

    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        await self._handle_raw_reaction(payload)

    async def close(self) -> None:
        if self._pending_task:
            self._pending_task.cancel()
            try:
                await self._pending_task
            except asyncio.CancelledError:
                pass
        await super().close()


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Sorcerer Intelligence Discord adapter")
    parser.add_argument("--check", action="store_true", help="validate local configuration only")
    args = parser.parse_args()
    try:
        config = load_config()
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    if args.check:
        print("Configuración válida. No se muestran secretos.")
        return

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    client = create_client(config["supabase_url"], config["service_role_key"])
    repository = SupabaseRepository(client)
    service = SorcererIntelligenceService(
        repository,
        DiscordSourceConfig(
            guild_id=config["guild_id"],
            trade_channel_id=config["trade_channel_id"],
            completed_trades_channel_id=config["completed_channel_id"],
        ),
    )
    bot = SorcererBot(config, service)
    try:
        bot.run(config["token"], log_handler=None)
    except discord.LoginFailure:
        raise SystemExit("Discord rechazó el token. Comprueba DISCORD_TOKEN en backend/.env.") from None


if __name__ == "__main__":
    main()
