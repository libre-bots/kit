from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import Iterable
from pathlib import Path

import hikari

__all__ = ["ApplicationEmojis", "EmojiFolderError"]

_LOGGER = logging.getLogger(__name__)

_FILE_STEM = re.compile(r"[a-z0-9_]{2,23}")
_DISCORD_NAME = re.compile(r"([a-z0-9_]{2,23})_[0-9a-f]{8}")
_SUFFIXES = frozenset({".png", ".gif"})
_MAX_SIZE = 256 * 1024


class EmojiFolderError(Exception):
    """The emoji folder holds something that cannot become an application emoji."""


class ApplicationEmojis:
    """The application's own emojis, made from the PNG and GIF files in one folder and found by file stem.

    On Discord each emoji is named `<stem>_<hash>`, such as `star_1a2b3c4d` for `star.png`, after the first 8 hex
    characters of the file's SHA-256, so a changed file gets a new name and the bot never needs an emoji's id. The
    set-up step calls `sync`; the running bot calls `load` once at start and then `emoji` and `markup`.
    """

    def __init__(self, rest: hikari.api.RESTClient) -> None:
        self._rest = rest
        self._emojis: dict[str, hikari.KnownCustomEmoji] = {}

    async def sync(self, application: hikari.SnowflakeishOr[hikari.PartialApplication], folder: Path) -> None:
        """Make the application's emojis match `folder`: create new and changed ones, then delete all others.

        Raises `EmojiFolderError` before any change if the folder holds anything but PNG and GIF files of at most
        256 KiB with stems of 2 to 23 of `a-z`, `0-9` and `_`, and `hikari.HTTPError` if Discord fails. A sync that
        stops midway leaves extra emojis, never missing ones; the next sync removes them.
        """
        wanted: dict[str, hikari.Bytes] = {}
        for stem, path in (await asyncio.to_thread(_emoji_files_by_stem, folder)).items():
            data = await asyncio.to_thread(path.read_bytes)
            wanted[f"{stem}_{hashlib.sha256(data).hexdigest()[:8]}"] = hikari.Bytes(data, path.name)
        kept: dict[str, hikari.KnownCustomEmoji] = {}
        stale: list[hikari.KnownCustomEmoji] = []
        for emoji in await self._rest.fetch_application_emojis(application):
            if emoji.name in wanted and emoji.name not in kept:
                kept[emoji.name] = emoji
            else:
                stale.append(emoji)
        created: list[hikari.KnownCustomEmoji] = []
        for name, image in wanted.items():
            if name not in kept:
                created.append(await self._rest.create_application_emoji(application, name, image))
        for emoji in stale:
            await self._rest.delete_application_emoji(application, emoji)
        self._emojis = _index_by_stem([*kept.values(), *created])
        _LOGGER.info(
            "Synced the application emojis with %s: created %s; deleted %s",
            folder,
            ", ".join(emoji.name for emoji in created) or "none",
            ", ".join(emoji.name for emoji in stale) or "none",
        )

    async def load(
        self, application: hikari.SnowflakeishOr[hikari.PartialApplication], folder: Path | None = None
    ) -> None:
        """Read the application's emojis for `emoji` and `markup`.

        Given the folder, logs a warning naming its files the application has no emoji for. Raises `hikari.HTTPError`
        when Discord cannot be asked, keeping the emojis known so far, and `EmojiFolderError` as `sync` does.
        """
        stems: frozenset[str] = (
            frozenset() if folder is None else frozenset(await asyncio.to_thread(_emoji_files_by_stem, folder))
        )
        self._emojis = _index_by_stem(await self._rest.fetch_application_emojis(application))
        if missing := sorted(stems - self._emojis.keys()):
            _LOGGER.warning(
                "The application has no emojis for %s, so replies leave them out until a sync adds them",
                ", ".join(missing),
            )

    def emoji(self, stem: str) -> hikari.KnownCustomEmoji | None:
        """Return the emoji made from the file `stem`, such as `star` for `star.png`, or `None` if there is none.

        Buttons and select options take the emoji itself; message text takes its `markup`.
        """
        return self._emojis.get(stem)

    def markup(self, stem: str) -> str:
        """Return the message markup of the emoji made from the file `stem`, such as `<:star_1a2b3c4d:123>`.

        Gives `""` if there is no such emoji, so a reply still reads well without it.
        """
        emoji = self._emojis.get(stem)
        return "" if emoji is None else emoji.mention


def _emoji_files_by_stem(folder: Path) -> dict[str, Path]:
    files: dict[str, Path] = {}
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.suffix not in _SUFFIXES:
            raise EmojiFolderError(f"{path} is not a .png or .gif file")
        if not _FILE_STEM.fullmatch(path.stem):
            raise EmojiFolderError(f"{path} must be named with 2 to 23 of a-z, 0-9 and _ before its suffix")
        if path.stat().st_size > _MAX_SIZE:
            raise EmojiFolderError(f"{path} is larger than the 256 KiB Discord takes for an emoji")
        if (other := files.get(path.stem)) is not None:
            raise EmojiFolderError(f"{other} and {path} would both be the emoji {path.stem}")
        files[path.stem] = path
    return files


def _index_by_stem(emojis: Iterable[hikari.KnownCustomEmoji]) -> dict[str, hikari.KnownCustomEmoji]:
    by_stem: dict[str, hikari.KnownCustomEmoji] = {}
    # The newest emoji of a stem wins: sync creates a changed file's emoji before it deletes the old one.
    for emoji in sorted(emojis, key=lambda emoji: emoji.id):
        if (match := _DISCORD_NAME.fullmatch(emoji.name)) is not None:
            by_stem[match[1]] = emoji
    return by_stem
