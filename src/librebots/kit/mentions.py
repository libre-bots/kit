from __future__ import annotations

import hikari

__all__ = ["CommandMentions"]


class CommandMentions:
    """Turns slash command names into mentions such as `</privacy:123>`, which fill in the command when clicked.

    `load` looks up the ids of the application's global slash commands; the extension `librebots.kit.ext.mentions`
    calls it once the bot has started and every ten minutes after. Until then, and for a name Discord does not list,
    `mention` names the command as plain text, such as `/privacy`.
    """

    def __init__(self, rest: hikari.api.RESTClient) -> None:
        self._rest = rest
        self._application: hikari.Snowflake | None = None
        self._ids: dict[str, hikari.Snowflake] = {}

    async def load(self) -> None:
        """Look up the command ids. Raises `hikari.HTTPError` when Discord cannot be asked; known ids stay."""
        if self._application is None:
            self._application = (await self._rest.fetch_application()).id
        commands = await self._rest.fetch_application_commands(self._application)
        self._ids = {command.name: command.id for command in commands if isinstance(command, hikari.SlashCommand)}

    def mention(self, command: str) -> str:
        """Mention `command`, a name such as `privacy` or `starboard setup`, or name it as `/command` without an id."""
        command_id = self._ids.get(command.split(" ", 1)[0])
        return f"/{command}" if command_id is None else f"</{command}:{command_id}>"
