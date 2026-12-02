from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from types import TracebackType
from typing import Self
from unittest.mock import AsyncMock, NonCallableMagicMock, create_autospec

import hikari
import lightbulb
import pytest
from guild_fakes import FakeGuilds, on_shard
from hub_server import serving
from librebots.hub.v1 import guilds_pb2_grpc

from librebots.kit import (
    LOCALES,
    BotInfo,
    Catalog,
    GuildLanguages,
    GuildReporter,
    Hub,
    HubRequestError,
    LanguageSetting,
)

GUILD = on_shard(0)
STARBOARD = BotInfo(
    name="LibreStarboard",
    hub_name="starboard",
    version="1.2.0",
    accent_color=0xEF9F27,
    source_url="https://github.com/libre-bots/starboard",
)
RED = hikari.Color(0xE24B4A)


@pytest.fixture
async def guilds() -> AsyncGenerator[tuple[Hub, FakeGuilds]]:
    fake = FakeGuilds()
    async with serving(lambda server: guilds_pb2_grpc.add_GuildServiceServicer_to_server(fake, server)) as hub:
        yield hub, fake


@pytest.fixture
def catalog() -> Catalog:
    return Catalog.load(LOCALES)


class SettingsBot:
    def __init__(self, hub: Hub, catalog: Catalog) -> None:
        self.cache = create_autospec(hikari.api.Cache, instance=True)
        self.cache.get_guild.return_value = None
        app: hikari.GatewayBot = create_autospec(hikari.GatewayBot, instance=True, cache=self.cache)
        self.client = lightbulb.client_from_app(
            app, localization_provider=catalog.localization_provider, sync_commands=False
        )
        registry = self.client.di.registry_for(lightbulb.di.Contexts.DEFAULT)
        registry.register_value(Catalog, catalog)
        registry.register_value(BotInfo, STARBOARD)
        registry.register_value(GuildLanguages, GuildLanguages(hub))
        registry.register_value(GuildReporter, GuildReporter(hub))
        settings = lightbulb.Group("settings", "Settings")
        settings.register(LanguageSetting)
        self.client.register(settings)

    async def __aenter__(self) -> Self:
        await self.client.start()
        return self

    async def __aexit__(
        self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        await self.client.stop()

    def cache_guild(self, preferred_locale: hikari.Locale, member_count: int) -> None:
        guild = create_autospec(hikari.GatewayGuild, instance=True)
        guild.preferred_locale = preferred_locale
        guild.member_count = member_count
        self.cache.get_guild.side_effect = {GUILD: guild}.get

    async def run_settings_language(
        self, language: str | None = None, *, locale: hikari.Locale = hikari.Locale.EN_US
    ) -> None:
        given: list[hikari.CommandInteractionOption] = []
        if language is not None:
            given.append(
                hikari.CommandInteractionOption(
                    name="language", type=hikari.OptionType.STRING, value=language, options=None
                )
            )
        interaction = create_autospec(hikari.CommandInteraction, instance=True)
        interaction.command_name = "settings"
        interaction.command_type = hikari.CommandType.SLASH
        interaction.options = [
            hikari.CommandInteractionOption(
                name="language", type=hikari.OptionType.SUB_COMMAND, value=None, options=given
            )
        ]
        interaction.registered_guild_id = None
        interaction.guild_id = hikari.Snowflake(GUILD)
        interaction.locale = locale
        self.interaction: NonCallableMagicMock = interaction
        await self.client.handle_interaction_create(interaction)

    async def settings_language(
        self, language: str | None = None, *, locale: hikari.Locale = hikari.Locale.EN_US
    ) -> tuple[hikari.Color, list[str]]:
        await self.run_settings_language(language, locale=locale)
        assert self.deferred_ephemerally()
        follow_up: AsyncMock = self.interaction.execute
        call = follow_up.await_args
        assert call is not None
        assert follow_up.await_count == 1
        assert call.kwargs["flags"] == hikari.MessageFlag.EPHEMERAL
        (container,) = call.kwargs["components"]
        payload, _ = container.build()
        texts = [child["content"] for child in payload["components"]]
        return payload["accent_color"], texts

    def deferred_ephemerally(self) -> bool:
        response: AsyncMock = self.interaction.create_initial_response
        sent = [(call.args[0], call.kwargs["flags"]) for call in response.await_args_list]
        return sent == [(hikari.ResponseType.DEFERRED_MESSAGE_CREATE, hikari.MessageFlag.EPHEMERAL)]

    async def offered(self, typed: str) -> list[tuple[str, str | int | float]]:
        focused = hikari.AutocompleteInteractionOption(
            name="language", type=hikari.OptionType.STRING, value=typed, options=None, is_focused=True
        )
        interaction = create_autospec(hikari.AutocompleteInteraction, instance=True)
        interaction.command_name = "settings"
        interaction.command_type = hikari.CommandType.SLASH
        interaction.options = [
            hikari.AutocompleteInteractionOption(
                name="language", type=hikari.OptionType.SUB_COMMAND, value=None, options=[focused]
            )
        ]
        interaction.registered_guild_id = None
        interaction.guild_id = hikari.Snowflake(GUILD)
        response: AsyncMock = interaction.create_response
        await self.client.handle_interaction_create(interaction)

        call = response.await_args
        assert call is not None
        (choices,) = call.args
        return [(choice.name, choice.value) for choice in choices]


async def test_shows_the_current_language(guilds: tuple[Hub, FakeGuilds], catalog: Catalog) -> None:
    guilds[1].locales[GUILD] = "de"

    async with SettingsBot(guilds[0], catalog) as bot:
        shown = await bot.settings_language()

    assert shown == (hikari.Color(0xEF9F27), ["### Language", "LibreStarboard writes in Deutsch on this server."])


async def test_defers_before_asking_the_hub(guilds: tuple[Hub, FakeGuilds], catalog: Catalog) -> None:
    guilds[1].locales[GUILD] = "de"
    guilds[1].hold_next_lookup = release = asyncio.Event()

    async with SettingsBot(guilds[0], catalog) as bot:
        answering = asyncio.create_task(bot.settings_language())
        async with asyncio.timeout(5):
            await guilds[1].lookup_held.wait()
        deferred_while_the_hub_answers = bot.deferred_ephemerally()
        release.set()
        await answering

    assert deferred_while_the_hub_answers


async def test_changes_the_language(guilds: tuple[Hub, FakeGuilds], catalog: Catalog) -> None:
    guilds[1].locales[GUILD] = "en-US"

    async with SettingsBot(guilds[0], catalog) as bot:
        shown = await bot.settings_language("de")

    assert guilds[1].locales[GUILD] == "de"
    assert shown == (
        hikari.Color(0xEF9F27),
        ["### Language changed", "LibreStarboard now writes in Deutsch on this server."],
    )


@pytest.mark.parametrize("typed", ["Deutsch", "deutsch", "DE"])
async def test_takes_a_language_by_name_or_code_in_any_case(
    guilds: tuple[Hub, FakeGuilds], catalog: Catalog, typed: str
) -> None:
    guilds[1].locales[GUILD] = "en-US"

    async with SettingsBot(guilds[0], catalog) as bot:
        _, texts = await bot.settings_language(typed)

    assert guilds[1].locales[GUILD] == "de"
    assert texts == ["### Language changed", "LibreStarboard now writes in Deutsch on this server."]


async def test_an_unknown_language_is_refused(guilds: tuple[Hub, FakeGuilds], catalog: Catalog) -> None:
    guilds[1].locales[GUILD] = "en-US"

    async with SettingsBot(guilds[0], catalog) as bot:
        shown = await bot.settings_language("fr")

    assert guilds[1].locales == {GUILD: "en-US"}
    assert shown == (
        RED,
        [
            "### Language not available",
            "LibreStarboard can't write in that language. It can write in: Deutsch, English.",
        ],
    )


async def test_an_unregistered_guild_is_reported_and_tried_again(
    guilds: tuple[Hub, FakeGuilds], catalog: Catalog
) -> None:
    async with SettingsBot(guilds[0], catalog) as bot:
        bot.cache_guild(preferred_locale=hikari.Locale.DE, member_count=42)
        shown = await bot.settings_language("en-US")

    (request,) = guilds[1].joined
    assert (request.guild_id, request.preferred_locale, request.member_count) == (GUILD, "de", 42)
    assert guilds[1].locales == {GUILD: "en-US"}
    assert shown[1] == ["### Language changed", "LibreStarboard now writes in English on this server."]


async def test_a_guild_missing_from_the_cache_is_not_reported(guilds: tuple[Hub, FakeGuilds], catalog: Catalog) -> None:
    failures: list[Exception] = []

    async def keep_failures(exc: lightbulb.exceptions.ExecutionPipelineFailedException) -> bool:
        failures.extend(exc.causes)
        return True

    async with SettingsBot(guilds[0], catalog) as bot:
        bot.client.error_handler(keep_failures)
        await bot.run_settings_language("en-US")

    assert guilds[1].joined == []
    assert guilds[1].locales == {}
    (failure,) = failures
    assert isinstance(failure, HubRequestError)
    assert failure.reason == "REASON_GUILD_NOT_REGISTERED"


async def test_offers_the_bot_languages(guilds: tuple[Hub, FakeGuilds], catalog: Catalog) -> None:
    async with SettingsBot(guilds[0], catalog) as bot:
        by_name = await bot.offered("deu")
        by_code = await bot.offered("EN-us")
        empty = await bot.offered("")

    assert by_name == [("Deutsch", "de")]
    assert by_code == [("English", "en-US")]
    assert empty == [("Deutsch", "de"), ("English", "en-US")]


async def test_answers_in_the_caller_language(guilds: tuple[Hub, FakeGuilds], catalog: Catalog) -> None:
    guilds[1].locales[GUILD] = "de"

    async with SettingsBot(guilds[0], catalog) as bot:
        _, texts = await bot.settings_language(locale=hikari.Locale.DE)

    assert texts == ["### Sprache", "Auf diesem Server schreibt LibreStarboard auf Deutsch."]


async def test_is_named_in_german(catalog: Catalog) -> None:
    builder = await LanguageSetting.as_command_builder(hikari.Locale.EN_US, catalog.localization_provider)

    assert isinstance(builder, hikari.api.SlashCommandBuilder)
    assert builder.name_localizations[hikari.Locale.DE] == "sprache"
    assert [option.name_localizations[hikari.Locale.DE] for option in builder.options] == ["sprache"]
