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

The extension `librebots.kit.ext.presence` gives the bot a custom status that changes every minute: its server count
from the hub, such as "In 1,234 servers", its version, such as "v0.3.0", and a line of its own, the text
`bot-presence` in the bot's files. The status is the same in every server, so it is always the English text. When the
hub fails, the server count is left out until it answers again.

## Development

You need [mise](https://mise.jdx.dev).

```sh
mise install
```

- `make lint`: ruff, pyright and `actionlint`
- `make test`: the tests

## Releases

A maintainer runs `release` in the Actions tab on `main` and chooses `patch`, `minor` or `major`, optionally as a
release candidate. The run publishes the package to PyPI.
