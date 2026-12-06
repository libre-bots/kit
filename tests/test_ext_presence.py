from __future__ import annotations

import asyncio
import logging
import sys
from collections.abc import AsyncGenerator, Sequence
from pathlib import Path
from unittest.mock import AsyncMock, create_autospec

import hikari
import lightbulb
import pytest
from hub_server import serving
from librebots.hub.v1 import stats_pb2_grpc
from stats_fakes import FakeStats

from librebots.kit import LOCALES, BotInfo, Catalog, Hub, Presence, PresenceLine
from librebots.kit.ext import presence

EXTENSION = "librebots.kit.ext.presence"
STARBOARD = BotInfo(
    name="LibreStarboard",
    hub_name="starboard",
    version="1.2.0",
    accent_color=0xEF9F27,
    source_url="https://github.com/libre-bots/starboard",
)
SERVERS = (hikari.ActivityType.WATCHING, "over 1,234 servers")
VERSION = (hikari.ActivityType.PLAYING, "on v1.2.0")
STARS = (hikari.ActivityType.WATCHING, "42 starred messages")
HINT = (hikari.ActivityType.LISTENING, "star reactions")
HINT_LINE = PresenceLine(activity=hikari.ActivityType.LISTENING, key="bot-presence-hint")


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
    texts = {
        "en-US": "bot-presence-stars = { $stars } starred messages\nbot-presence-hint = star reactions\n",
        "de": "bot-presence-stars = { $stars } markierte Nachrichten\nbot-presence-hint = Stern-Reaktionen\n",
    }
    for locale, text in texts.items():
        folder = tmp_path / locale
        folder.mkdir()
        (folder / "bot.ftl").write_text(text, encoding="utf-8")
    return Catalog.load(LOCALES, tmp_path)


def stars_line(figures: AsyncMock) -> PresenceLine:
    return PresenceLine(activity=hikari.ActivityType.WATCHING, key="bot-presence-stars", figures=figures)


class Rotation:
    def __init__(self, hub: Hub, catalog: Catalog) -> None:
        bot = create_autospec(hikari.GatewayBot, instance=True)
        self.bot: hikari.GatewayBot = bot
        self.update: AsyncMock = bot.update_presence
        self.clock = Clock()
        self.hub = hub
        self.catalog = catalog
        self.task: asyncio.Task[None] | None = None

    def start(self, lines: Sequence[PresenceLine]) -> asyncio.Task[None]:
        rotation = presence.rotate_presence(self.bot, self.catalog, lines, sleep=self.clock.sleep)
        self.task = asyncio.create_task(rotation)
        return self.task

    def start_with_kit_lines(self, *lines: PresenceLine) -> asyncio.Task[None]:
        return self.start((*presence.kit_lines(STARBOARD, self.hub), *lines))


@pytest.fixture
async def rotation(stats: tuple[Hub, FakeStats], catalog: Catalog) -> AsyncGenerator[Rotation]:
    rotation = Rotation(stats[0], catalog)
    yield rotation
    if rotation.task is not None:
        rotation.task.cancel()
        await asyncio.gather(rotation.task, return_exceptions=True)


def shown(update: AsyncMock) -> list[tuple[hikari.ActivityType | int, str]]:
    activities: list[hikari.Activity] = [call.kwargs["activity"] for call in update.await_args_list]
    assert all(activity.state is None for activity in activities)
    return [(activity.type, activity.name) for activity in activities]


async def test_shows_kit_lines_then_the_bot_lines_each_with_its_activity_and_starts_again(rotation: Rotation) -> None:
    rotation.start_with_kit_lines(stars_line(AsyncMock(return_value={"stars": 42})), HINT_LINE)

    waits = await rotation.clock.wake(5)

    assert shown(rotation.update) == [SERVERS, VERSION, STARS, HINT, SERVERS]
    assert waits == [60, 60, 60, 60, 60]


async def test_fills_a_text_with_figures_fetched_each_time_the_line_comes_up(rotation: Rotation) -> None:
    figures = AsyncMock(side_effect=[{"stars": 42}, {"stars": 7}])
    rotation.start([stars_line(figures)])

    await rotation.clock.wake(2)

    assert shown(rotation.update) == [STARS, (hikari.ActivityType.WATCHING, "7 starred messages")]


@pytest.mark.parametrize(("count", "text"), [(1, "over 1 server"), (1234, "over 1,234 servers")])
async def test_counts_the_servers_of_the_bot_itself(
    stats: tuple[Hub, FakeStats], rotation: Rotation, count: int, text: str
) -> None:
    stats[1].guilds["starboard"] = count
    rotation.start_with_kit_lines()

    await rotation.clock.wake()

    assert shown(rotation.update) == [(hikari.ActivityType.WATCHING, text)]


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
        rotation.start_with_kit_lines(HINT_LINE)
        waits = await rotation.clock.wake(2)
        fake.failing = False
        fake.guilds["starboard"] = 1234
        await rotation.clock.wake()

    assert shown(rotation.update) == [VERSION, HINT, SERVERS]
    assert waits == [60, 60]
    assert "server count" in caplog.text


@pytest.mark.parametrize("cause", ["no figures", "figures failed"])
async def test_skips_a_line_without_figures_at_once(
    rotation: Rotation, caplog: pytest.LogCaptureFixture, cause: str
) -> None:
    if cause == "no figures":
        figures = AsyncMock(return_value=None)
    else:
        figures = AsyncMock(side_effect=RuntimeError("no database"))

    with caplog.at_level(logging.WARNING, logger=presence.__name__):
        task = rotation.start([stars_line(figures), HINT_LINE])
        waits = await rotation.clock.wake(2)

    assert shown(rotation.update) == [HINT, HINT]
    assert waits == [60, 60]
    assert figures.await_count == 2
    assert not task.done()
    assert ("bot-presence-stars" in caplog.text) == (cause == "figures failed")


async def test_skips_a_line_whose_figures_take_too_long(rotation: Rotation) -> None:
    async def never_ready() -> dict[str, int]:
        await asyncio.Event().wait()
        return {}

    task = asyncio.create_task(
        presence.rotate_presence(
            rotation.bot,
            rotation.catalog,
            [stars_line(AsyncMock(side_effect=never_ready)), HINT_LINE],
            figures_timeout=0.01,
            sleep=rotation.clock.sleep,
        )
    )
    rotation.task = task

    await rotation.clock.wake()

    assert shown(rotation.update) == [HINT]


async def test_skips_figures_that_arrive_after_swallowing_the_timeout(rotation: Rotation) -> None:
    async def late() -> dict[str, int]:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            pass
        return {"stars": 1}

    rotation.task = asyncio.create_task(
        presence.rotate_presence(
            rotation.bot,
            rotation.catalog,
            [stars_line(AsyncMock(side_effect=late)), HINT_LINE],
            figures_timeout=0.01,
            sleep=rotation.clock.sleep,
        )
    )

    await rotation.clock.wake()

    assert shown(rotation.update) == [HINT]


async def test_skips_figures_cancelled_on_their_own_and_goes_on(rotation: Rotation) -> None:
    rotation.start([stars_line(AsyncMock(side_effect=asyncio.CancelledError)), HINT_LINE])

    await rotation.clock.wake(2)

    assert shown(rotation.update) == [HINT, HINT]


@pytest.mark.parametrize("ending", ["returns figures", "raises another error"])
async def test_stops_even_when_figures_swallow_the_cancellation(rotation: Rotation, ending: str) -> None:
    waiting = asyncio.Event()

    async def stubborn() -> dict[str, int]:
        waiting.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if ending == "raises another error":
                raise RuntimeError("cleanup failed") from None
        return {"stars": 1}

    next_figures = AsyncMock(return_value={"stars": 2})
    task = rotation.start([stars_line(AsyncMock(side_effect=stubborn)), stars_line(next_figures)])
    async with asyncio.timeout(2):
        await waiting.wait()

    task.cancel()
    async with asyncio.timeout(2):
        await asyncio.gather(task, return_exceptions=True)

    assert task.cancelled()
    assert shown(rotation.update) == []
    next_figures.assert_not_awaited()


async def test_waits_the_interval_when_every_line_is_skipped(rotation: Rotation) -> None:
    figures = AsyncMock(return_value=None)
    rotation.start([stars_line(figures)])

    waits = await rotation.clock.wake(2)

    assert waits == [60, 60]
    assert figures.await_count == 2
    assert shown(rotation.update) == []


async def test_goes_on_after_a_failed_presence_update(rotation: Rotation, caplog: pytest.LogCaptureFixture) -> None:
    rotation.update.side_effect = [RuntimeError("bad payload"), None, None]

    with caplog.at_level(logging.WARNING, logger=presence.__name__):
        task = rotation.start_with_kit_lines(HINT_LINE)
        waits = await rotation.clock.wake(3)

    assert shown(rotation.update) == [SERVERS, VERSION, HINT]
    assert waits == [60, 60, 60]
    assert not task.done()
    assert "kit-presence-servers" in caplog.text


async def test_stays_quiet_while_the_gateway_is_disconnected(
    rotation: Rotation, caplog: pytest.LogCaptureFixture
) -> None:
    disconnected = hikari.ComponentStateConflictError("shard 0 is not connected so it cannot be interacted with")
    rotation.update.side_effect = [disconnected, disconnected, None]

    with caplog.at_level(logging.INFO, logger=presence.__name__):
        task = rotation.start_with_kit_lines(HINT_LINE)
        waits = await rotation.clock.wake(3)

    assert shown(rotation.update) == [SERVERS, VERSION, HINT]
    assert waits == [60, 60, 60]
    assert not task.done()
    assert not caplog.records


@pytest.mark.parametrize(
    "activity",
    [
        hikari.ActivityType.PLAYING,
        hikari.ActivityType.WATCHING,
        hikari.ActivityType.LISTENING,
        hikari.ActivityType.COMPETING,
    ],
)
def test_takes_the_activities_discord_writes_before_a_text(activity: hikari.ActivityType) -> None:
    assert PresenceLine(activity=activity, key="bot-presence-hint").activity is activity


@pytest.mark.parametrize("activity", [hikari.ActivityType.STREAMING, hikari.ActivityType.CUSTOM])
def test_refuses_streaming_and_custom_lines(activity: hikari.ActivityType) -> None:
    with pytest.raises(ValueError, match=activity.name):
        PresenceLine(activity=activity, key="bot-presence-hint")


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
    registry.register_value(Presence, Presence(lines=(HINT_LINE,)))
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
    registry.register_value(Presence, Presence(lines=()))
    await client.load_extensions(EXTENSION)

    await events.dispatch(hikari.StartedEvent(app=app), return_tasks=True)
    await events.dispatch(hikari.StartedEvent(app=app), return_tasks=True)
    rotations = [task for task in asyncio.all_tasks() if task.get_name() == "rotate the bot's presence"]
    await client.unload_extensions(EXTENSION)

    assert len(rotations) == 1
    assert rotations[0].cancelled()


async def test_rotates_the_kit_lines_and_then_the_lines_the_bot_registered(
    stats: tuple[Hub, FakeStats], catalog: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    rotated: list[Sequence[PresenceLine]] = []
    started = asyncio.Event()

    async def note_lines(_: hikari.GatewayBot, __: Catalog, lines: Sequence[PresenceLine]) -> None:
        rotated.append(lines)
        started.set()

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
    registry.register_value(Presence, Presence(lines=(HINT_LINE,)))
    await client.load_extensions(EXTENSION)
    # Unloading drops the module, so the listener lives in the one this load imported.
    monkeypatch.setattr(sys.modules[EXTENSION], "rotate_presence", note_lines)

    await events.dispatch(hikari.StartedEvent(app=app), return_tasks=True)
    async with asyncio.timeout(2):
        await started.wait()
    await client.unload_extensions(EXTENSION)

    (lines,) = rotated
    assert [(line.activity, line.key) for line in lines] == [
        (hikari.ActivityType.WATCHING, "kit-presence-servers"),
        (hikari.ActivityType.PLAYING, "kit-presence-version"),
        (hikari.ActivityType.LISTENING, "bot-presence-hint"),
    ]
