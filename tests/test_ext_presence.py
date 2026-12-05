from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from pathlib import Path
from unittest.mock import AsyncMock, create_autospec

import hikari
import lightbulb
import pytest
from hub_server import serving
from librebots.hub.v1 import stats_pb2_grpc
from stats_fakes import FakeStats

from librebots.kit import LOCALES, BotInfo, Catalog, Hub
from librebots.kit.ext import presence

EXTENSION = "librebots.kit.ext.presence"
STARBOARD = BotInfo(
    name="LibreStarboard",
    hub_name="starboard",
    version="1.2.0",
    accent_color=0xEF9F27,
    source_url="https://github.com/libre-bots/starboard",
)
SERVERS = "In 1,234 servers"
VERSION = "v1.2.0"
OWN = "Pinning the best messages"


class Clock:
    """Stands in for asyncio.sleep: a sleep lasts until the test wakes it."""

    def __init__(self) -> None:
        self.sleepers: list[tuple[float, asyncio.Future[None]]] = []
        self.asleep = asyncio.Condition()

    async def sleep(self, seconds: float) -> None:
        future = asyncio.get_running_loop().create_future()
        async with self.asleep:
            self.sleepers.append((seconds, future))
            self.asleep.notify_all()
        await future

    async def wake(self, count: int = 1) -> list[float]:
        """End the next `count` sleeps, one after another, and return how long they were meant to last."""
        woken: list[float] = []
        for _ in range(count):
            async with asyncio.timeout(2), self.asleep:
                await self.asleep.wait_for(lambda: bool(self.sleepers))
            (seconds, future), *self.sleepers = self.sleepers
            future.set_result(None)
            woken.append(seconds)
        return woken


@pytest.fixture
async def stats() -> AsyncGenerator[tuple[Hub, FakeStats]]:
    fake = FakeStats()
    async with serving(lambda server: stats_pb2_grpc.add_StatsServiceServicer_to_server(fake, server)) as hub:
        yield hub, fake


@pytest.fixture
def catalog(tmp_path: Path) -> Catalog:
    for locale, line in [("en-US", OWN), ("de", "Heftet die besten Nachrichten an")]:
        folder = tmp_path / locale
        folder.mkdir()
        (folder / "bot.ftl").write_text(f"bot-presence = {line}\n", encoding="utf-8")
    return Catalog.load(LOCALES, tmp_path)


class Rotation:
    def __init__(self, hub: Hub, catalog: Catalog) -> None:
        bot = create_autospec(hikari.GatewayBot, instance=True)
        self.bot: hikari.GatewayBot = bot
        self.update: AsyncMock = bot.update_presence
        self.clock = Clock()
        self.hub = hub
        self.catalog = catalog
        self.task: asyncio.Task[None] | None = None

    def start(self) -> asyncio.Task[None]:
        rotation = presence.rotate_presence(self.bot, STARBOARD, self.hub, self.catalog, sleep=self.clock.sleep)
        self.task = asyncio.create_task(rotation)
        return self.task


@pytest.fixture
async def rotation(stats: tuple[Hub, FakeStats], catalog: Catalog) -> AsyncGenerator[Rotation]:
    rotation = Rotation(stats[0], catalog)
    yield rotation
    if rotation.task is not None:
        rotation.task.cancel()
        await asyncio.gather(rotation.task, return_exceptions=True)


def shown(update: AsyncMock) -> list[str | None]:
    activities: list[hikari.Activity] = [call.kwargs["activity"] for call in update.await_args_list]
    assert all(activity.type is hikari.ActivityType.CUSTOM for activity in activities)
    return [activity.state for activity in activities]


async def test_shows_the_servers_the_version_and_the_bot_line_in_turn_and_starts_again(rotation: Rotation) -> None:
    rotation.start()

    waits = await rotation.clock.wake(4)

    assert shown(rotation.update) == [SERVERS, VERSION, OWN, SERVERS]
    assert waits == [60, 60, 60, 60]


@pytest.mark.parametrize(("count", "line"), [(1, "In 1 server"), (1234, SERVERS)])
async def test_counts_the_servers_of_the_bot_itself(
    stats: tuple[Hub, FakeStats], rotation: Rotation, count: int, line: str
) -> None:
    stats[1].guilds["starboard"] = count
    rotation.start()

    await rotation.clock.wake()

    assert shown(rotation.update) == [line]


@pytest.mark.parametrize("cause", ["hub down", "bot unknown to the hub"])
async def test_skips_the_server_line_without_a_count_from_the_hub(
    stats: tuple[Hub, FakeStats], rotation: Rotation, caplog: pytest.LogCaptureFixture, cause: str
) -> None:
    fake = stats[1]
    if cause == "hub down":
        fake.failing = True
    else:
        del fake.guilds["starboard"]

    with caplog.at_level(logging.WARNING, logger=presence.__name__):
        rotation.start()
        waits = await rotation.clock.wake(2)
        fake.failing = False
        fake.guilds["starboard"] = 1234
        await rotation.clock.wake()

    assert shown(rotation.update) == [VERSION, OWN, SERVERS]
    assert waits == [60, 60]
    assert "server count" in caplog.text


async def test_goes_on_after_a_failed_presence_update(rotation: Rotation, caplog: pytest.LogCaptureFixture) -> None:
    rotation.update.side_effect = [hikari.ComponentStateConflictError("bot is not running"), None, None]

    with caplog.at_level(logging.WARNING, logger=presence.__name__):
        task = rotation.start()
        waits = await rotation.clock.wake(3)

    assert shown(rotation.update) == [SERVERS, VERSION, OWN]
    assert waits == [60, 60, 60]
    assert not task.done()
    assert "servers line" in caplog.text


async def test_starts_with_the_bot_and_stops_quietly(
    stats: tuple[Hub, FakeStats], catalog: Catalog, caplog: pytest.LogCaptureFixture
) -> None:
    mock = create_autospec(hikari.GatewayBot, instance=True)
    events = mock.event_manager = hikari.impl.EventManagerImpl(
        hikari.impl.EntityFactoryImpl(mock), hikari.impl.EventFactoryImpl(mock), hikari.Intents.NONE
    )
    update: AsyncMock = mock.update_presence
    updated = asyncio.Event()

    def note_update(**_: object) -> None:
        updated.set()

    update.side_effect = note_update
    app: hikari.GatewayBot = mock
    client = lightbulb.client_from_app(app, sync_commands=False)
    registry = client.di.registry_for(lightbulb.di.Contexts.DEFAULT)
    registry.register_value(BotInfo, STARBOARD)
    registry.register_value(Hub, stats[0])
    registry.register_value(Catalog, catalog)
    await client.load_extensions(EXTENSION)

    with caplog.at_level(logging.DEBUG):
        await events.dispatch(hikari.StartedEvent(app=app), return_tasks=True)
        async with asyncio.timeout(2):
            await updated.wait()
        (task,) = [task for task in asyncio.all_tasks() if task.get_name() == "rotate the bot's presence"]
        await events.dispatch(hikari.StoppingEvent(app=app), return_tasks=True)

    await client.unload_extensions(EXTENSION)
    assert task.cancelled()
    assert shown(update) == [SERVERS]
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]


async def test_starts_one_rotation_only_and_stops_it_when_unloaded(
    stats: tuple[Hub, FakeStats], catalog: Catalog
) -> None:
    mock = create_autospec(hikari.GatewayBot, instance=True)
    events = mock.event_manager = hikari.impl.EventManagerImpl(
        hikari.impl.EntityFactoryImpl(mock), hikari.impl.EventFactoryImpl(mock), hikari.Intents.NONE
    )
    app: hikari.GatewayBot = mock
    client = lightbulb.client_from_app(app, sync_commands=False)
    registry = client.di.registry_for(lightbulb.di.Contexts.DEFAULT)
    registry.register_value(BotInfo, STARBOARD)
    registry.register_value(Hub, stats[0])
    registry.register_value(Catalog, catalog)
    await client.load_extensions(EXTENSION)

    await events.dispatch(hikari.StartedEvent(app=app), return_tasks=True)
    await events.dispatch(hikari.StartedEvent(app=app), return_tasks=True)
    rotations = [task for task in asyncio.all_tasks() if task.get_name() == "rotate the bot's presence"]
    await client.unload_extensions(EXTENSION)

    assert len(rotations) == 1
    assert rotations[0].cancelled()
