from __future__ import annotations

from http import HTTPStatus
from unittest.mock import NonCallableMagicMock, create_autospec

import hikari
import pytest

from librebots.kit import CommandMentions

APPLICATION = hikari.Snowflake(1500)


def slash(name: str, command_id: int) -> hikari.SlashCommand:
    command = create_autospec(hikari.SlashCommand, instance=True)
    command.name = name
    command.id = hikari.Snowflake(command_id)
    return command


def discord(*commands: hikari.PartialCommand) -> NonCallableMagicMock:
    rest = create_autospec(hikari.api.RESTClient, instance=True)
    application = create_autospec(hikari.Application, instance=True)
    application.id = APPLICATION
    rest.fetch_application.return_value = application
    rest.fetch_application_commands.return_value = list(commands)
    return rest


def server_error() -> hikari.InternalServerError:
    return hikari.InternalServerError(
        url="https://discord.com/api/v10/applications/1500/commands",
        status=HTTPStatus.INTERNAL_SERVER_ERROR,
        headers={},
        raw_body=b"",
    )


async def test_mentions_commands_and_subcommands_once_loaded() -> None:
    message_command = create_autospec(hikari.ContextMenuCommand, instance=True)
    message_command.name = "privacy"
    message_command.id = hikari.Snowflake(9)
    mentions = CommandMentions(discord(message_command, slash("privacy", 1502), slash("starboard", 1503)))

    assert mentions.mention("privacy") == "/privacy"
    await mentions.load()

    assert mentions.mention("privacy") == "</privacy:1502>"
    assert mentions.mention("starboard setup") == "</starboard setup:1503>"
    assert mentions.mention("tickets") == "/tickets"


async def test_asks_for_the_application_once_and_for_the_commands_on_every_load() -> None:
    rest = discord(slash("privacy", 1502))
    mentions = CommandMentions(rest)

    await mentions.load()
    rest.fetch_application_commands.return_value = [slash("privacy", 1502), slash("starboard", 1503)]
    await mentions.load()

    assert mentions.mention("starboard setup") == "</starboard setup:1503>"
    rest.fetch_application.assert_awaited_once_with()
    assert rest.fetch_application_commands.await_args_list == [((APPLICATION,),), ((APPLICATION,),)]


async def test_keeps_the_known_ids_when_a_load_fails() -> None:
    rest = discord(slash("privacy", 1502))
    mentions = CommandMentions(rest)
    await mentions.load()
    rest.fetch_application_commands.side_effect = server_error()

    with pytest.raises(hikari.InternalServerError):
        await mentions.load()

    assert mentions.mention("privacy") == "</privacy:1502>"
