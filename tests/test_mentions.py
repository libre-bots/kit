from __future__ import annotations

import logging
from http import HTTPStatus
from typing import Any
from unittest.mock import create_autospec

import hikari
import pytest

from librebots.kit import CommandMentions
from librebots.kit import mentions as mentions_module

APPLICATION = hikari.Snowflake(1500)


def slash(name: str, command_id: int) -> hikari.SlashCommand:
    command = create_autospec(hikari.SlashCommand, instance=True)
    command.name = name
    command.id = hikari.Snowflake(command_id)
    return command


def discord(*commands: hikari.PartialCommand) -> Any:
    rest = create_autospec(hikari.api.RESTClient, instance=True)
    application = create_autospec(hikari.Application, instance=True)
    application.id = APPLICATION
    rest.fetch_application.return_value = application
    rest.fetch_application_commands.return_value = list(commands)
    return rest


async def test_mentions_commands_and_subcommands_after_one_lookup() -> None:
    message_command = create_autospec(hikari.ContextMenuCommand, instance=True)
    message_command.name = "privacy"
    message_command.id = hikari.Snowflake(9)
    rest = discord(message_command, slash("privacy", 1502), slash("starboard", 1503))
    mentions = CommandMentions(rest)

    assert await mentions.mention("privacy") == "</privacy:1502>"
    assert await mentions.mention("starboard setup") == "</starboard setup:1503>"
    assert await mentions.mention("privacy") == "</privacy:1502>"
    rest.fetch_application.assert_awaited_once_with()
    rest.fetch_application_commands.assert_awaited_once_with(APPLICATION)


async def test_names_the_command_as_text_while_discord_cannot_be_asked(caplog: pytest.LogCaptureFixture) -> None:
    rest = discord(slash("privacy", 1502))
    rest.fetch_application_commands.side_effect = [
        hikari.InternalServerError(
            url="https://discord.com/api/v10/applications/1500/commands",
            status=HTTPStatus.INTERNAL_SERVER_ERROR,
            headers={},
            raw_body=b"",
        ),
        [slash("privacy", 1502)],
    ]
    mentions = CommandMentions(rest)

    with caplog.at_level(logging.WARNING, logger=mentions_module.__name__):
        assert await mentions.mention("privacy") == "/privacy"
    assert await mentions.mention("privacy") == "</privacy:1502>"
    assert "could not be looked up" in caplog.text


async def test_asks_again_about_an_unknown_name_after_a_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    now = 1000.0
    monkeypatch.setattr(mentions_module, "monotonic", lambda: now)
    rest = discord(slash("privacy", 1502))
    mentions = CommandMentions(rest)

    assert await mentions.mention("starboard setup") == "/starboard setup"
    now += 59
    assert await mentions.mention("starboard setup") == "/starboard setup"
    assert rest.fetch_application_commands.await_count == 1

    rest.fetch_application_commands.return_value = [slash("privacy", 1502), slash("starboard", 1503)]
    now += 1
    assert await mentions.mention("starboard setup") == "</starboard setup:1503>"
    assert rest.fetch_application_commands.await_count == 2
