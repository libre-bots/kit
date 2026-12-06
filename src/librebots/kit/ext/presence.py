"""Shows a status that changes every minute: the bot's server count, its version and then the bot's own lines.

Needs `BotInfo`, `Hub`, `Presence` and a `Catalog` with kit's texts and the bot's line texts in lightbulb's dependency
injection. The status is the same in every server, so it is always the English (`en-US`) text.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence

import hikari
import lightbulb
from librebots.hub.v1.stats_pb2 import GetStatsRequest

from librebots.kit.bot import BotInfo
from librebots.kit.hub import Hub, HubError, call_hub
from librebots.kit.i18n import Catalog
from librebots.kit.presence import Presence, PresenceLine

__all__ = ["kit_lines", "loader", "rotate_presence"]

_LOGGER = logging.getLogger(__name__)
_ENGLISH = "en-US"
_STATS_TIMEOUT = 5
# Discord limits presence updates, so a line shows no shorter than this.
_INTERVAL = 60
_FIGURES_TIMEOUT = 10

loader = lightbulb.Loader()
_rotations: dict[lightbulb.Client, asyncio.Task[None]] = {}


async def rotate_presence(
    bot: hikari.GatewayBot,
    catalog: Catalog,
    lines: Sequence[PresenceLine],
    *,
    interval: float = _INTERVAL,
    figures_timeout: float = _FIGURES_TIMEOUT,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Show `lines` in turn on every shard, each for `interval` seconds, and start again after the last one.

    Runs until cancelled. A line whose figures are missing, fail or take longer than `figures_timeout` seconds is
    skipped at once; when a whole round is skipped, the next one starts after `interval` seconds. `sleep` waits the
    seconds it is given, `asyncio.sleep` unless a test stands in for it.
    """
    rotation = asyncio.current_task()
    while True:
        shown = False
        for line in lines:
            try:
                figures: Mapping[str, int | str] | None = {}
                if line.figures is not None:
                    async with asyncio.timeout(figures_timeout) as deadline:
                        figures = await line.figures()
                    if deadline.expired():
                        raise TimeoutError
            except asyncio.CancelledError:
                if rotation is not None and rotation.cancelling():
                    raise
                _LOGGER.warning("Skipping %s in the presence: its figures were cancelled", line.key)
                continue
            except Exception:
                if rotation is not None and rotation.cancelling():
                    raise asyncio.CancelledError from None
                _LOGGER.warning("Skipping %s in the presence: its figures failed", line.key, exc_info=True)
                continue
            # A figures callback may swallow the cancellation that stops the rotation.
            if rotation is not None and rotation.cancelling():
                raise asyncio.CancelledError
            if figures is None:
                continue
            shown = True
            try:
                text = catalog.text(_ENGLISH, line.key, **figures)
                await bot.update_presence(activity=hikari.Activity(name=text, type=line.activity))
            except hikari.ComponentStateConflictError:
                _LOGGER.debug("Not showing %s in the presence while the gateway is disconnected", line.key)
            except Exception:
                _LOGGER.warning("Could not show %s in the presence", line.key, exc_info=True)
            await sleep(interval)
        if not shown:
            await sleep(interval)


def kit_lines(info: BotInfo, hub: Hub) -> tuple[PresenceLine, PresenceLine]:
    """Return the lines kit shows before the bot's own: the server count from the hub and the version."""

    async def count_servers() -> dict[str, int] | None:
        try:
            stats = await call_hub("GetStats", hub.stats.GetStats(GetStatsRequest(), timeout=_STATS_TIMEOUT))
        except HubError as exc:
            _LOGGER.warning("Skipping the server count in the presence: %s", exc)
            return None
        servers = next((entry.figures.guild_count for entry in stats.bots if entry.bot == info.hub_name), None)
        if servers is None:
            _LOGGER.warning("Skipping the server count in the presence: the hub has no bot named %r", info.hub_name)
            return None
        return {"servers": servers}

    async def read_version() -> dict[str, str]:
        return {"version": info.version}

    return (
        PresenceLine(activity=hikari.ActivityType.WATCHING, key="kit-presence-servers", figures=count_servers),
        PresenceLine(activity=hikari.ActivityType.PLAYING, key="kit-presence-version", figures=read_version),
    )


@loader.listener(hikari.StartedEvent)
async def _start_rotating_presence(
    _: hikari.StartedEvent,
    client: lightbulb.Client = lightbulb.di.INJECTED,
    bot: hikari.GatewayBot = lightbulb.di.INJECTED,
    info: BotInfo = lightbulb.di.INJECTED,
    hub: Hub = lightbulb.di.INJECTED,
    catalog: Catalog = lightbulb.di.INJECTED,
    presence: Presence = lightbulb.di.INJECTED,
) -> None:
    if (running := _rotations.get(client)) is not None and not running.done():
        return
    lines = (*kit_lines(info, hub), *presence.lines)
    _rotations[client] = asyncio.create_task(rotate_presence(bot, catalog, lines), name="rotate the bot's presence")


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
    task = _rotations.get(client)
    if task is None:
        return
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    if _rotations.get(client) is task:
        del _rotations[client]
