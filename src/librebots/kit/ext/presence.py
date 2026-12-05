"""Shows a custom status that changes every minute: the bot's server count, its version and a line of its own.

Needs `BotInfo`, `Hub` and a `Catalog` with kit's texts and the bot's `bot-presence` in lightbulb's dependency
injection. The status is the same in every server, so it is always the English (`en-US`) text.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from collections.abc import Awaitable, Callable

import hikari
import lightbulb
from librebots.hub.v1.stats_pb2 import GetStatsRequest

from librebots.kit.bot import BotInfo
from librebots.kit.hub import Hub, HubError, call_hub
from librebots.kit.i18n import Catalog

__all__ = ["loader", "rotate_presence"]

_LOGGER = logging.getLogger(__name__)
_ENGLISH = "en-US"
_STATS_TIMEOUT = 5
# Discord limits presence updates, so a status shows no shorter than this.
_INTERVAL = 60
_CUSTOM_STATUS = "Custom Status"

loader = lightbulb.Loader()
_rotations: dict[lightbulb.Client, asyncio.Task[None]] = {}


async def rotate_presence(
    bot: hikari.GatewayBot,
    info: BotInfo,
    hub: Hub,
    catalog: Catalog,
    *,
    interval: float = _INTERVAL,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Show the server count, the version and `bot-presence` in turn on every shard, each for `interval` seconds.

    Runs until cancelled. The server count comes from the hub each time; when the hub fails or does not know the bot,
    the version follows at once. `sleep` waits the seconds it is given, `asyncio.sleep` unless a test stands in for it.
    """
    for line in itertools.cycle(("servers", "version", "bot")):
        try:
            if line == "servers":
                try:
                    stats = await call_hub("GetStats", hub.stats.GetStats(GetStatsRequest(), timeout=_STATS_TIMEOUT))
                except HubError as exc:
                    _LOGGER.warning("Skipping the server count in the presence: %s", exc)
                    continue
                servers = next((entry.figures.guild_count for entry in stats.bots if entry.bot == info.hub_name), None)
                if servers is None:
                    _LOGGER.warning(
                        "Skipping the server count in the presence: the hub has no bot named %r", info.hub_name
                    )
                    continue
                text = catalog.text(_ENGLISH, "kit-presence-servers", servers=servers)
            elif line == "version":
                text = catalog.text(_ENGLISH, "kit-presence-version", version=info.version)
            else:
                text = catalog.text(_ENGLISH, "bot-presence")
            await bot.update_presence(
                activity=hikari.Activity(name=_CUSTOM_STATUS, state=text, type=hikari.ActivityType.CUSTOM)
            )
        except Exception:
            _LOGGER.warning("Could not show the %s line in the presence", line, exc_info=True)
        await sleep(interval)


@loader.listener(hikari.StartedEvent)
async def _start_rotating_presence(
    _: hikari.StartedEvent,
    client: lightbulb.Client = lightbulb.di.INJECTED,
    bot: hikari.GatewayBot = lightbulb.di.INJECTED,
    info: BotInfo = lightbulb.di.INJECTED,
    hub: Hub = lightbulb.di.INJECTED,
    catalog: Catalog = lightbulb.di.INJECTED,
) -> None:
    if (running := _rotations.get(client)) is not None and not running.done():
        return
    _rotations[client] = asyncio.create_task(rotate_presence(bot, info, hub, catalog), name="rotate the bot's presence")


@loader.listener(hikari.StoppingEvent)
async def _stop_rotating_presence(_: hikari.StoppingEvent, client: lightbulb.Client = lightbulb.di.INJECTED) -> None:
    await _cancel_rotation(client)


class _RotationOnUnload(lightbulb.Loadable):
    async def load(self, client: lightbulb.Client) -> None:
        pass

    async def unload(self, client: lightbulb.Client) -> None:
        await _cancel_rotation(client)


loader.add(_RotationOnUnload())


async def _cancel_rotation(client: lightbulb.Client) -> None:
    task = _rotations.pop(client, None)
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
