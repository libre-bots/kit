from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator
from http import HTTPStatus
from unittest.mock import create_autospec

import hikari
import lightbulb
import pytest

from librebots.kit import CommandMentions
from librebots.kit.ext import mentions as mentions_ext

EXTENSION = "librebots.kit.ext.mentions"


@pytest.fixture
async def client() -> AsyncGenerator[lightbulb.Client]:
    app: hikari.GatewayBot = create_autospec(hikari.GatewayBot, instance=True)
    client = lightbulb.client_from_app(app, sync_commands=False)
    await client.load_extensions(EXTENSION)
    yield client
    await client.unload_extensions(EXTENSION)


def provide(client: lightbulb.Client, mentions: CommandMentions) -> None:
    client.di.registry_for(lightbulb.di.Contexts.DEFAULT).register_value(CommandMentions, mentions)


async def test_loads_the_command_ids_once_the_bot_starts(client: lightbulb.Client) -> None:
    loaded = asyncio.Event()
    mentions = create_autospec(CommandMentions, instance=True)
    mentions.load.side_effect = loaded.set
    provide(client, mentions)

    await client.start()
    try:
        async with asyncio.timeout(1):
            await loaded.wait()
    finally:
        await client.stop()

    mentions.load.assert_awaited_once_with()


async def test_logs_a_load_that_fails(client: lightbulb.Client, caplog: pytest.LogCaptureFixture) -> None:
    mentions = create_autospec(CommandMentions, instance=True)
    mentions.load.side_effect = hikari.InternalServerError(
        url="https://discord.com/api/v10/applications/1500/commands",
        status=HTTPStatus.INTERNAL_SERVER_ERROR,
        headers={},
        raw_body=b"",
    )
    provide(client, mentions)

    with caplog.at_level(logging.WARNING, logger=mentions_ext.__name__):
        async with client.di.enter_context(lightbulb.di.Contexts.DEFAULT):
            await mentions_ext.load_command_mentions()

    assert "without mentions until the next try" in caplog.text
