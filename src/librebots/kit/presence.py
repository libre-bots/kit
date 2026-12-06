from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping

import hikari
import msgspec

__all__ = ["Presence", "PresenceLine"]

_ACTIVITIES = frozenset(
    {
        hikari.ActivityType.PLAYING,
        hikari.ActivityType.WATCHING,
        hikari.ActivityType.LISTENING,
        hikari.ActivityType.COMPETING,
    }
)


class PresenceLine(msgspec.Struct, frozen=True, kw_only=True):
    """One line of the rotating status, such as "Watching 1,234 starred messages".

    `key` is a text in the bot's files, always read in English (`en-US`); Discord puts the activity in front of it.
    `figures` returns the text's arguments when the line comes up, or `None` to skip the line this round; an exception
    counts as `None`. Raises `ValueError` for `STREAMING` and `CUSTOM`.
    """

    activity: hikari.ActivityType
    key: str
    figures: Callable[[], Awaitable[Mapping[str, int | str] | None]] | None = None

    def __post_init__(self) -> None:
        if self.activity not in _ACTIVITIES:
            raise ValueError(
                f"A presence line cannot be {self.activity.name}; use PLAYING, WATCHING, LISTENING or COMPETING"
            )


class Presence(msgspec.Struct, frozen=True, kw_only=True):
    """The bot's own lines of the rotating status, shown in order after kit's server count and version."""

    lines: tuple[PresenceLine, ...]
