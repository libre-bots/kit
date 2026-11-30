"""Loads the command ids for `CommandMentions` once the bot has started and every ten minutes after.

A lookup that fails is tried again on the next run, and commands registered later are picked up. Needs
`CommandMentions` in lightbulb's dependency injection.
"""

from __future__ import annotations

import logging

import hikari
import lightbulb

from librebots.kit.mentions import CommandMentions

__all__ = ["load_command_mentions", "loader"]

_LOGGER = logging.getLogger(__name__)

loader = lightbulb.Loader()


@lightbulb.di.with_di
async def load_command_mentions(mentions: CommandMentions = lightbulb.di.INJECTED) -> None:
    """Load the command ids, as the extension does on start and every ten minutes.

    Takes its argument from lightbulb's dependency injection, so call it from a command, listener or task.
    """
    try:
        await mentions.load()
    except hikari.HTTPError as exc:
        _LOGGER.warning("Naming commands without mentions until the next try: %s", exc)


# With lightbulb's default of one failure, a single unexpected error would stop the loading until the next restart.
loader.task(lightbulb.uniformtrigger(minutes=10, wait_first=False), max_failures=-1)(load_command_mentions)
