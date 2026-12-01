from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection

import grpc.aio
from librebots.hub.v1.guilds_pb2 import (
    GetGuildSettingsRequest,
    UpdateGuildSettingsRequest,
    WatchGuildSettingsRequest,
)
from librebots.hub.v1.shards_pb2 import ShardSet

from librebots.kit.hub import Hub, HubRequestError, call_hub

__all__ = ["GuildLanguages"]

_LOGGER = logging.getLogger(__name__)
_DEFAULT_LOCALE = "en-US"


class GuildLanguages:
    """Reads and changes each guild's language for the bot's public messages.

    Call `start` once the shards are up, for example with `bot.shards.keys()` and `bot.shard_count`, to keep languages
    between lookups, and `close` before closing the hub. While the hub's stream of changes for those shards is
    connected, a guild's language is asked once and then kept current; while it is not, every lookup asks the hub. A
    lost stream is followed again after `retry_after` seconds. Every other call to the hub gives up after `timeout`
    seconds.
    """

    def __init__(self, hub: Hub, *, timeout: float = 30, retry_after: float = 5) -> None:
        self._hub = hub
        self._timeout = timeout
        self._retry_after = retry_after
        self._task: asyncio.Task[None] | None = None
        self._locales: dict[int, str] = {}
        self._changes: dict[int, int] = {}
        self._connection = 0
        self._live = False

    async def locale(self, guild_id: int) -> str:
        """Return a guild's language, such as `de` or `en-US`; `en-US` for a guild the hub does not know.

        Raises `HubError` if the hub fails.
        """
        if (kept := self._locales.get(guild_id)) is not None:
            return kept
        before = self._watch_state(guild_id)
        request = GetGuildSettingsRequest(guild_id=guild_id)
        try:
            response = await call_hub(
                "GetGuildSettings", self._hub.guilds.GetGuildSettings(request, timeout=self._timeout)
            )
        except HubRequestError as exc:
            if exc.reason == "REASON_GUILD_NOT_REGISTERED":
                return _DEFAULT_LOCALE
            raise
        locale = response.settings.locale
        if before is not None and before == self._watch_state(guild_id):
            self._locales[guild_id] = locale
        return locale

    async def set_locale(self, guild_id: int, locale: str) -> None:
        """Change a guild's language.

        Raises `HubError`: a `HubRequestError` with reason `REASON_GUILD_NOT_REGISTERED` for a guild the hub does not
        know, `REASON_INVALID_LOCALE` for a language it does not accept.
        """
        before = self._watch_state(guild_id)
        request = UpdateGuildSettingsRequest(guild_id=guild_id, locale=locale)
        response = await call_hub(
            "UpdateGuildSettings", self._hub.guilds.UpdateGuildSettings(request, timeout=self._timeout)
        )
        if before is not None and before == self._watch_state(guild_id):
            self._locales[guild_id] = response.settings.locale

    def start(self, shard_ids: Collection[int], shard_count: int) -> None:
        """Follow the hub's language changes for the guilds on these shards until `close`.

        Raises `RuntimeError` if it already runs.
        """
        if self._task is not None:
            raise RuntimeError("GuildLanguages already follows the hub's changes")
        request = WatchGuildSettingsRequest(shards=ShardSet(shard_ids=sorted(set(shard_ids)), shard_count=shard_count))
        self._task = asyncio.create_task(self._watch(request), name="watch the guild languages")

    async def close(self) -> None:
        """Stop following the hub's changes; every lookup asks the hub again."""
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    def _watch_state(self, guild_id: int) -> tuple[int, int] | None:
        if not self._live:
            return None
        return self._connection, self._changes.get(guild_id, 0)

    async def _watch(self, request: WatchGuildSettingsRequest) -> None:
        retrying = f"lookups ask the hub until it is back, trying again in {self._retry_after:g} seconds"
        while True:
            self._connection += 1
            try:
                call = self._hub.guilds.WatchGuildSettings(request)
                try:
                    await call.initial_metadata()
                    self._live = True
                    async for response in call:
                        guild_id = response.settings.guild_id
                        self._changes[guild_id] = self._changes.get(guild_id, 0) + 1
                        self._locales[guild_id] = response.settings.locale
                finally:
                    call.cancel()
                _LOGGER.warning("WatchGuildSettings ended; %s", retrying)
            except grpc.aio.AioRpcError as exc:
                _LOGGER.warning("WatchGuildSettings failed with %s: %s; %s", exc.code().name, exc.details(), retrying)
            except Exception:
                _LOGGER.exception("WatchGuildSettings broke; %s", retrying)
            finally:
                self._live = False
                self._locales.clear()
            await asyncio.sleep(self._retry_after)
