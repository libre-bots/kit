from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable
from unittest.mock import DEFAULT, create_autospec

import grpc
import msgspec
import pytest
from guild_fakes import FakeGuilds, WatchFeed, on_shard
from hub_server import serving
from librebots.hub.v1 import guilds_pb2_grpc
from librebots.hub.v1.guilds_pb2 import GuildSettings
from librebots.hub.v1.guilds_pb2_grpc import GuildServiceStub

from librebots.kit import GuildLanguages, HubRequestError

GUILD = on_shard(0, 1)
PROBE = on_shard(0, 2)


@pytest.fixture
async def hub() -> AsyncGenerator[tuple[GuildLanguages, FakeGuilds]]:
    fake = FakeGuilds()
    async with serving(lambda server: guilds_pb2_grpc.add_GuildServiceServicer_to_server(fake, server)) as hub:
        languages = GuildLanguages(hub, retry_after=0)
        try:
            yield languages, fake
        finally:
            await languages.close()


async def wait_until(check: Callable[[], Awaitable[bool]]) -> None:
    async with asyncio.timeout(5):
        while not await check():
            await asyncio.sleep(0)


async def next_stream(fake: FakeGuilds) -> WatchFeed:
    async with asyncio.timeout(5):
        return await fake.watches.get()


async def kept(languages: GuildLanguages, fake: FakeGuilds, guild: int) -> bool:
    await languages.locale(guild)
    asked = fake.lookups
    await languages.locale(guild)
    return fake.lookups == asked


async def answers(languages: GuildLanguages, guild: int, locale: str) -> bool:
    return await languages.locale(guild) == locale


async def start_watching(languages: GuildLanguages, fake: FakeGuilds) -> WatchFeed:
    fake.locales[PROBE] = "en-US"
    languages.start([0], 4)
    stream = await next_stream(fake)
    await wait_until(lambda: kept(languages, fake, PROBE))
    return stream


async def test_an_unknown_guild_has_the_default_language(hub: tuple[GuildLanguages, FakeGuilds]) -> None:
    languages, _ = hub

    assert await languages.locale(GUILD) == "en-US"


async def test_a_language_is_read_from_the_hub(hub: tuple[GuildLanguages, FakeGuilds]) -> None:
    languages, fake = hub
    fake.locales[GUILD] = "de"

    assert await languages.locale(GUILD) == "de"


async def test_the_watch_follows_the_given_shards(hub: tuple[GuildLanguages, FakeGuilds]) -> None:
    languages, fake = hub

    languages.start([3, 1], 4)
    await next_stream(fake)

    shards = fake.watched[0].shards
    assert (list(shards.shard_ids), shards.shard_count) == ([1, 3], 4)


async def test_languages_are_kept_while_the_watch_is_live(hub: tuple[GuildLanguages, FakeGuilds]) -> None:
    languages, fake = hub
    fake.locales[GUILD] = "de"
    await start_watching(languages, fake)
    asked = fake.lookups

    assert await languages.locale(GUILD) == "de"
    assert await languages.locale(GUILD) == "de"

    assert fake.lookups == asked + 1


async def test_without_a_watch_every_lookup_asks_the_hub(hub: tuple[GuildLanguages, FakeGuilds]) -> None:
    languages, fake = hub
    fake.locales[GUILD] = "de"

    await languages.locale(GUILD)
    await languages.locale(GUILD)

    assert fake.lookups == 2


async def test_the_default_language_is_not_kept(hub: tuple[GuildLanguages, FakeGuilds]) -> None:
    languages, fake = hub
    await start_watching(languages, fake)
    asked = fake.lookups

    assert await languages.locale(GUILD) == "en-US"
    assert await languages.locale(GUILD) == "en-US"

    assert fake.lookups == asked + 2


async def test_a_change_from_the_watch_is_used(hub: tuple[GuildLanguages, FakeGuilds]) -> None:
    languages, fake = hub
    fake.locales[GUILD] = "de"
    stream = await start_watching(languages, fake)
    assert await languages.locale(GUILD) == "de"
    asked = fake.lookups

    stream.put_nowait(GuildSettings(guild_id=GUILD, locale="en-US"))
    await wait_until(lambda: answers(languages, GUILD, "en-US"))

    assert fake.lookups == asked


async def test_lookups_ask_the_hub_while_the_watch_is_down(
    hub: tuple[GuildLanguages, FakeGuilds], caplog: pytest.LogCaptureFixture
) -> None:
    languages, fake = hub
    fake.locales[GUILD] = "de"
    stream = await start_watching(languages, fake)
    await wait_until(lambda: kept(languages, fake, GUILD))
    fake.send_watch_headers.clear()

    with caplog.at_level(logging.WARNING, logger="librebots.kit"):
        stream.put_nowait(grpc.StatusCode.UNAVAILABLE)
        await next_stream(fake)
    asked = fake.lookups
    assert await languages.locale(GUILD) == "de"
    assert await languages.locale(GUILD) == "de"

    assert fake.lookups == asked + 2
    assert "UNAVAILABLE" in caplog.text
    fake.send_watch_headers.set()
    await wait_until(lambda: kept(languages, fake, GUILD))


async def test_the_watch_goes_on_after_an_unexpected_error(caplog: pytest.LogCaptureFixture) -> None:
    fake, error = FakeGuilds(), RuntimeError("a bug")

    with caplog.at_level(logging.WARNING, logger="librebots.kit"):
        async with serving(lambda server: guilds_pb2_grpc.add_GuildServiceServicer_to_server(fake, server)) as hub:
            guilds = GuildServiceStub(hub.channel)
            guilds.WatchGuildSettings = create_autospec(
                guilds.WatchGuildSettings, wraps=guilds.WatchGuildSettings, side_effect=[error, DEFAULT]
            )
            languages = GuildLanguages(msgspec.structs.replace(hub, guilds=guilds), retry_after=0)
            try:
                await start_watching(languages, fake)
            finally:
                await languages.close()

    [record] = [record for record in caplog.records if record.name == "librebots.kit.languages"]
    assert record.levelno == logging.ERROR
    assert record.exc_info is not None and record.exc_info[1] is error


async def test_a_lookup_does_not_overwrite_a_newer_change(hub: tuple[GuildLanguages, FakeGuilds]) -> None:
    languages, fake = hub
    fake.locales[GUILD] = "de"
    stream = await start_watching(languages, fake)
    fake.hold_next_lookup = release = asyncio.Event()

    async with asyncio.timeout(5):
        lookup = asyncio.create_task(languages.locale(GUILD))
        await fake.lookup_held.wait()
        stream.put_nowait(GuildSettings(guild_id=GUILD, locale="fr"))
        await wait_until(lambda: answers(languages, GUILD, "fr"))
        release.set()
        assert await lookup == "de"
    asked = fake.lookups

    assert await languages.locale(GUILD) == "fr"
    assert fake.lookups == asked


async def test_a_lookup_from_before_a_reconnect_is_not_kept(hub: tuple[GuildLanguages, FakeGuilds]) -> None:
    languages, fake = hub
    fake.locales[GUILD] = "de"
    stream = await start_watching(languages, fake)
    fake.hold_next_lookup = release = asyncio.Event()

    async with asyncio.timeout(5):
        lookup = asyncio.create_task(languages.locale(GUILD))
        await fake.lookup_held.wait()
        stream.put_nowait(grpc.StatusCode.UNAVAILABLE)
        await next_stream(fake)
        await wait_until(lambda: kept(languages, fake, PROBE))
        release.set()
        assert await lookup == "de"
    asked = fake.lookups

    await languages.locale(GUILD)
    assert fake.lookups == asked + 1


async def test_set_locale_stores_the_language(hub: tuple[GuildLanguages, FakeGuilds]) -> None:
    languages, fake = hub
    fake.locales[GUILD] = "en-US"
    await start_watching(languages, fake)

    await languages.set_locale(GUILD, "de")

    assert fake.locales[GUILD] == "de"
    asked = fake.lookups
    assert await languages.locale(GUILD) == "de"
    assert fake.lookups == asked


async def test_set_locale_for_an_unknown_guild_raises(hub: tuple[GuildLanguages, FakeGuilds]) -> None:
    languages, _ = hub

    with pytest.raises(HubRequestError) as caught:
        await languages.set_locale(GUILD, "de")

    assert caught.value.reason == "REASON_GUILD_NOT_REGISTERED"


async def test_close_stops_the_watch(hub: tuple[GuildLanguages, FakeGuilds]) -> None:
    languages, fake = hub
    fake.locales[GUILD] = "de"
    await start_watching(languages, fake)
    await wait_until(lambda: kept(languages, fake, GUILD))

    await languages.close()

    async with asyncio.timeout(5):
        await fake.watch_ended.wait()
    asked = fake.lookups
    await languages.locale(GUILD)
    await languages.locale(GUILD)
    assert fake.lookups == asked + 2


async def test_start_twice_raises(hub: tuple[GuildLanguages, FakeGuilds]) -> None:
    languages, _ = hub
    languages.start([0], 4)

    with pytest.raises(RuntimeError):
        languages.start([0], 4)
