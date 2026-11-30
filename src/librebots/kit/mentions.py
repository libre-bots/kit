from __future__ import annotations

import asyncio
import logging
from time import monotonic

import hikari

__all__ = ["CommandMentions"]

_LOGGER = logging.getLogger(__name__)
# Discord fails a command that gets no answer within three seconds, and a reply may wait for this lookup.
_LOOKUP_TIMEOUT = 1
# A name that is not registered yet may be soon, but a typo must not ask Discord on every reply.
_UNKNOWN_RETRY_AFTER = 60


class CommandMentions:
    """Turns slash command names into mentions such as `</privacy:123>`, which fill in the command when clicked.

    The ids of the application's global commands are looked up on first use and kept, since a command keeps its id
    while it stays registered. A name without an id is answered as plain text, such as `/privacy`.
    """

    def __init__(self, rest: hikari.api.RESTClient) -> None:
        self._rest = rest
        self._application: hikari.Snowflake | None = None
        self._ids: dict[str, hikari.Snowflake] = {}
        self._looked_up_at: float | None = None

    async def mention(self, command: str) -> str:
        """Mention `command`, a name such as `privacy` or `starboard setup`, or name it as `/command` without an id.

        A lookup that fails is tried again on the next call; a name Discord does not list, at most once a minute.
        """
        name = command.split(" ", 1)[0]
        stale = self._looked_up_at is None or monotonic() - self._looked_up_at >= _UNKNOWN_RETRY_AFTER
        if name not in self._ids and stale:
            try:
                async with asyncio.timeout(_LOOKUP_TIMEOUT):
                    if self._application is None:
                        self._application = (await self._rest.fetch_application()).id
                    commands = await self._rest.fetch_application_commands(self._application)
            except (hikari.HTTPError, TimeoutError) as exc:
                _LOGGER.warning(
                    "Naming /%s without a mention, because the commands could not be looked up: %r", command, exc
                )
            else:
                self._ids = {found.name: found.id for found in commands if isinstance(found, hikari.SlashCommand)}
                self._looked_up_at = monotonic()

        command_id = self._ids.get(name)
        return f"/{command}" if command_id is None else f"</{command}:{command_id}>"
