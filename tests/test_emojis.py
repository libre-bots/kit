from __future__ import annotations

import logging
from http import HTTPStatus
from itertools import count
from pathlib import Path
from unittest.mock import NonCallableMagicMock, create_autospec

import hikari
import pytest

from librebots.kit import ApplicationEmojis, EmojiFolderError

APPLICATION = hikari.Snowflake(1500)
STAR = "star_525eca1d"
HEART = "heart_3cb968a9"
REDRAWN_STAR = "star_021edeaf"
SPARK = "spark_92f47380"


def known(name: str, emoji_id: int, *, animated: bool = False) -> hikari.KnownCustomEmoji:
    return hikari.KnownCustomEmoji(
        app=create_autospec(hikari.RESTAware, instance=True),
        id=hikari.Snowflake(emoji_id),
        name=name,
        is_animated=animated,
        guild_id=None,
        role_ids=[],
        user=None,
        is_colons_required=True,
        is_managed=False,
        is_available=True,
    )


def discord(*emojis: hikari.KnownCustomEmoji) -> NonCallableMagicMock:
    rest = create_autospec(hikari.api.RESTClient, instance=True)
    rest.fetch_application_emojis.return_value = list(emojis)
    ids = count(2000)

    async def create(application: hikari.Snowflake, name: str, image: hikari.Resourceish) -> hikari.KnownCustomEmoji:
        return known(name, next(ids))

    rest.create_application_emoji.side_effect = create
    return rest


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    emojis = tmp_path / "emojis"
    emojis.mkdir()
    (emojis / "star.png").write_bytes(b"star")
    (emojis / "heart.png").write_bytes(b"heart")
    return emojis


def uploads(rest: NonCallableMagicMock) -> list[tuple[hikari.Snowflake, str, str, bytes]]:
    return [
        (call.args[0], call.args[1], call.args[2].filename, call.args[2].data)
        for call in rest.create_application_emoji.await_args_list
    ]


async def test_the_first_sync_uploads_every_file(folder: Path) -> None:
    rest = discord()
    emojis = ApplicationEmojis(rest)

    await emojis.sync(APPLICATION, folder)

    rest.fetch_application_emojis.assert_awaited_once_with(APPLICATION)
    assert uploads(rest) == [
        (APPLICATION, HEART, "heart.png", b"heart"),
        (APPLICATION, STAR, "star.png", b"star"),
    ]
    rest.delete_application_emoji.assert_not_awaited()
    assert emojis.markup("star") == f"<:{STAR}:2001>"


async def test_a_sync_does_nothing_when_everything_matches(folder: Path) -> None:
    rest = discord(known(STAR, 1), known(HEART, 2))

    await ApplicationEmojis(rest).sync(APPLICATION, folder)

    rest.create_application_emoji.assert_not_awaited()
    rest.delete_application_emoji.assert_not_awaited()


async def test_a_changed_file_is_created_under_its_new_name_before_the_old_one_is_deleted(folder: Path) -> None:
    old_star = known(STAR, 1)
    rest = discord(old_star, known(HEART, 2))
    (folder / "star.png").write_bytes(b"star, redrawn")
    emojis = ApplicationEmojis(rest)

    await emojis.sync(APPLICATION, folder)

    assert uploads(rest) == [(APPLICATION, REDRAWN_STAR, "star.png", b"star, redrawn")]
    rest.delete_application_emoji.assert_awaited_once_with(APPLICATION, old_star)
    assert [name for name, _, _ in rest.mock_calls] == [
        "fetch_application_emojis",
        "create_application_emoji",
        "delete_application_emoji",
    ]
    assert emojis.markup("star") == f"<:{REDRAWN_STAR}:2000>"


async def test_a_sync_uploads_the_bytes_it_named_the_emoji_after(folder: Path) -> None:
    rest = discord()

    def redraw_the_star(application: hikari.Snowflake) -> list[hikari.KnownCustomEmoji]:
        (folder / "star.png").write_bytes(b"star, redrawn")
        return []

    rest.fetch_application_emojis.side_effect = redraw_the_star

    await ApplicationEmojis(rest).sync(APPLICATION, folder)

    assert (APPLICATION, STAR, "star.png", b"star") in uploads(rest)


async def test_a_sync_deletes_every_emoji_the_folder_does_not_hold(folder: Path) -> None:
    gone = known("moon_0badc0de", 3)
    by_hand = known("wave", 4)
    rest = discord(known(STAR, 1), known(HEART, 2), gone, by_hand)

    await ApplicationEmojis(rest).sync(APPLICATION, folder)

    rest.create_application_emoji.assert_not_awaited()
    assert [call.args for call in rest.delete_application_emoji.await_args_list] == [
        (APPLICATION, gone),
        (APPLICATION, by_hand),
    ]


async def test_a_sync_logs_what_it_created_and_deleted(folder: Path, caplog: pytest.LogCaptureFixture) -> None:
    rest = discord(known(STAR, 1), known("moon_0badc0de", 3))

    with caplog.at_level(logging.INFO, logger="librebots.kit.emojis"):
        await ApplicationEmojis(rest).sync(APPLICATION, folder)

    assert len(caplog.records) == 1
    assert caplog.records[0].getMessage().endswith(f"created {HEART}; deleted moon_0badc0de")


@pytest.mark.parametrize(
    "name",
    ["Moon.png", "x.png", "a_name_of_twenty_four_ch.png", "moon-big.png", "moon.jpg", "moon.PNG", "notes", ".DS_Store"],
)
async def test_a_bad_file_name_raises_before_any_call_to_discord(folder: Path, name: str) -> None:
    (folder / name).write_bytes(b"image")
    rest = discord()

    with pytest.raises(EmojiFolderError, match=name):
        await ApplicationEmojis(rest).sync(APPLICATION, folder)

    assert rest.mock_calls == []


async def test_a_folder_inside_the_emoji_folder_raises(folder: Path) -> None:
    (folder / "more").mkdir()
    rest = discord()

    with pytest.raises(EmojiFolderError, match="more"):
        await ApplicationEmojis(rest).sync(APPLICATION, folder)

    assert rest.mock_calls == []


async def test_two_files_with_the_same_stem_raise(folder: Path) -> None:
    (folder / "star.gif").write_bytes(b"star")
    rest = discord()

    with pytest.raises(EmojiFolderError, match=r"star\.gif and .*star\.png"):
        await ApplicationEmojis(rest).sync(APPLICATION, folder)

    assert rest.mock_calls == []


async def test_a_file_larger_than_discord_takes_raises(folder: Path) -> None:
    (folder / "huge.png").write_bytes(bytes(256 * 1024 + 1))
    rest = discord()

    with pytest.raises(EmojiFolderError, match="huge.png"):
        await ApplicationEmojis(rest).sync(APPLICATION, folder)

    assert rest.mock_calls == []


async def test_finds_emojis_by_stem_once_loaded() -> None:
    star = known(STAR, 1)
    spark = known(SPARK, 2, animated=True)
    emojis = ApplicationEmojis(discord(star, spark))

    assert emojis.emoji("star") is None
    await emojis.load(APPLICATION)

    assert emojis.emoji("star") is star
    assert emojis.emoji("spark") is spark
    assert emojis.markup("star") == f"<:{STAR}:1>"
    assert emojis.markup("spark") == f"<a:{SPARK}:2>"


async def test_a_missing_stem_gives_nothing_and_loading_names_it(
    folder: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (folder / "spark.gif").write_bytes(b"spark")
    emojis = ApplicationEmojis(discord(known(STAR, 1), known("wave", 4)))

    with caplog.at_level(logging.WARNING, logger="librebots.kit.emojis"):
        await emojis.load(APPLICATION, folder)

    assert emojis.emoji("heart") is None
    assert emojis.markup("heart") == ""
    assert emojis.emoji("wave") is None
    assert len(caplog.records) == 1
    assert "no emojis for heart, spark," in caplog.records[0].getMessage()


async def test_loading_without_the_folder_warns_about_nothing(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="librebots.kit.emojis"):
        await ApplicationEmojis(discord()).load(APPLICATION)

    assert caplog.records == []


async def test_the_newest_emoji_of_a_stem_wins() -> None:
    emojis = ApplicationEmojis(discord(known(REDRAWN_STAR, 7), known(STAR, 1)))

    await emojis.load(APPLICATION)

    assert emojis.markup("star") == f"<:{REDRAWN_STAR}:7>"


async def test_a_failed_load_keeps_the_emojis_known_so_far() -> None:
    rest = discord(known(STAR, 1))
    emojis = ApplicationEmojis(rest)
    await emojis.load(APPLICATION)
    rest.fetch_application_emojis.side_effect = hikari.InternalServerError(
        url="https://discord.com/api/v10/applications/1500/emojis",
        status=HTTPStatus.INTERNAL_SERVER_ERROR,
        headers={},
        raw_body=b"",
    )

    with pytest.raises(hikari.InternalServerError):
        await emojis.load(APPLICATION)

    assert emojis.markup("star") == f"<:{STAR}:1>"
