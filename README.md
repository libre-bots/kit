# Libre Bots kit

The functions and lightbulb extensions every Libre Bot shares: configuration, the hub connection, translations,
guild reporting, languages, privacy, command mentions and application emojis. It is a toolbox, not a framework. A bot
calls it from its own start-up code, and nothing in it runs unless the bot names it.

```sh
pip install librebots-kit
```

## Application emojis

A bot's own emojis are PNG or GIF files in one folder of its package, such as `src/starboard/assets/emojis/`, each
named with 2 to 23 of `a-z`, `0-9` and `_`, such as `star.png`. `ApplicationEmojis` finds an emoji by that file stem,
so the bot never names an id, which differs between the test bot and the real one.

The set-up step makes the application's emojis match the folder. It creates new and changed ones and then deletes
every other application emoji, including any added by hand in the developer portal:

```python
EMOJIS = Path(__file__).parent / "assets" / "emojis"

await ApplicationEmojis(rest).sync(await rest.fetch_application(), EMOJIS)
```

The running bot registers it for lightbulb's dependency injection and loads the emojis once at start, before the
shards connect. Given the folder, `load` logs a warning naming each file the application has no emoji for:

```python
emojis = ApplicationEmojis(bot.rest)
registry.register_value(ApplicationEmojis, emojis)


async def load_emojis(_: hikari.StartingEvent) -> None:
    await emojis.load(await bot.rest.fetch_application(), EMOJIS)


bot.subscribe(hikari.StartingEvent, load_emojis)
```

`emojis.markup("star")` gives the emoji for message text and `emojis.emoji("star")` the `hikari.KnownCustomEmoji` for
buttons and select options. Without such an emoji they give `""` and `None`, so a reply still goes out.

## Presence

The extension `librebots.kit.ext.presence` gives the bot a status that changes every minute. Each line is a normal
activity, so Discord writes "Playing", "Watching", "Listening to" or "Competing in" before its text. kit shows two lines
first, "Watching over 1,234 servers" with the server count from the hub and "Playing on v0.6.0" with the bot's
version, and then the bot's own lines in order. The status is the same in every server, so it is always the English
(`en-US`) text.

A `PresenceLine` names its activity (`PLAYING`, `WATCHING`, `LISTENING` or `COMPETING`; `STREAMING` and `CUSTOM` raise
`ValueError`) and the key of its text. A line with live figures also gets `figures`, an async function that returns the
text's Fluent arguments when the line comes up, or `None` when it has none. Such a line is skipped for that round and
the next line shows at once; an exception from `figures` is logged and skips the line too, and so does a hub that fails
or does not know the bot for the server count. When every line is skipped, the rotation tries again a minute later.

The bot registers its lines as `Presence` for lightbulb's dependency injection, next to `BotInfo`, `Hub` and `Catalog`:

```python
async def count_stars() -> dict[str, int] | None:
    try:
        return {"stars": await board.count_starred()}
    except HubError:
        return None


registry.register_value(
    Presence,
    Presence(
        lines=(
            PresenceLine(activity=hikari.ActivityType.WATCHING, key="bot-presence-stars", figures=count_stars),
            PresenceLine(activity=hikari.ActivityType.LISTENING, key="bot-presence-reactions"),
        )
    ),
)
```

```ftl
bot-presence-stars = { $stars ->
        [one] { $stars } starred message
       *[other] { $stars } starred messages
    }
bot-presence-reactions = star reactions
```

A bot without lines of its own registers `Presence(lines=())`.

## Development

You need [mise](https://mise.jdx.dev).

```sh
mise install
```

- `make lint`: ruff, pyright and `actionlint`
- `make test`: the tests

## Releases

Every pull request except Renovate's and the release pull requests adds a changelog fragment to `changes/`, as the
[contributing guide](https://github.com/libre-bots/.github/blob/main/CONTRIBUTING.md#changelog-fragments) describes;
CI fails without one. A maintainer runs `release` in the Actions tab on `main` and chooses `patch`, `minor` or
`major`, optionally as a release candidate. The run opens a release pull request that turns the fragments into a
section of `CHANGELOG.md`. Merging it publishes the GitHub release and the package `librebots-kit` on PyPI, and
announces the release on Discord unless it is a release candidate.
