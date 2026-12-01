"""`/settings language`: shows or changes the language the bot writes in on a server.

A bot adds it to its own `/settings` group, which must be guild-only, with `settings.register(LanguageSetting)`. The
group's `default_member_permissions` decide who may use it, as the command checks no permission itself. Needs
`GuildLanguages`, `GuildReporter`, `BotInfo`, `hikari.GatewayBot` and a `Catalog` with kit's texts in lightbulb's
dependency injection.
"""

from __future__ import annotations

import hikari
import lightbulb
from risa import ui

from librebots.kit.bot import BotInfo
from librebots.kit.guilds import GuildReporter
from librebots.kit.hub import HubRequestError
from librebots.kit.i18n import Catalog
from librebots.kit.languages import GuildLanguages

__all__ = ["LanguageSetting"]

_RED = 0xE24B4A
_MAX_CHOICES = 25


def _languages_by_name(catalog: Catalog) -> list[tuple[str, str]]:
    named = [(catalog.text(locale, "kit-language-name"), str(locale)) for locale in catalog.locales]
    return sorted(named, key=lambda language: language[0].casefold())


async def _offer_languages(ctx: lightbulb.AutocompleteContext[str], catalog: Catalog = lightbulb.di.INJECTED) -> None:
    typed = str(ctx.focused.value).casefold()
    matching = [
        (name, code)
        for name, code in _languages_by_name(catalog)
        if typed in name.casefold() or typed in code.casefold()
    ]
    await ctx.respond(matching[:_MAX_CHOICES])


class LanguageSetting(
    lightbulb.SlashCommand,
    name="kit-cmd-language.name",
    description="kit-cmd-language.description",
    localize=True,
):
    """Shows the server's language, or changes it to one the bot has texts in."""

    language = lightbulb.string(
        "kit-cmd-language-option.name",
        "kit-cmd-language-option.description",
        localize=True,
        default=None,
        autocomplete=_offer_languages,
    )

    @lightbulb.invoke
    async def show_or_change_language(
        self,
        ctx: lightbulb.Context,
        languages: GuildLanguages = lightbulb.di.INJECTED,
        reporter: GuildReporter = lightbulb.di.INJECTED,
        catalog: Catalog = lightbulb.di.INJECTED,
        bot: BotInfo = lightbulb.di.INJECTED,
        app: hikari.GatewayBot = lightbulb.di.INJECTED,
    ) -> None:
        guild_id = ctx.guild_id
        if guild_id is None:
            raise RuntimeError("/settings language works only in servers; make the bot's /settings group guild-only")
        # Discord fails a command that gets no answer within three seconds, and the hub may take longer.
        await ctx.defer(ephemeral=True)
        locale = ctx.interaction.locale
        known = _languages_by_name(catalog)
        typed = (self.language or "").casefold()
        chosen = next((code for name, code in known if typed in {name.casefold(), code.casefold()}), None)

        if self.language is None:
            stored = await languages.locale(guild_id)
            key, accent = "kit-language-current", bot.accent_color
            text = catalog.text(locale, key, bot=bot.name, language=catalog.text(stored, "kit-language-name"))
        elif chosen is None:
            key, accent = "kit-language-unknown", _RED
            text = catalog.text(locale, key, bot=bot.name, languages=", ".join(name for name, _ in known))
        else:
            try:
                await languages.set_locale(guild_id, chosen)
            except HubRequestError as exc:
                if exc.reason != "REASON_GUILD_NOT_REGISTERED":
                    raise
                # A guild the bot joined while the hub was down stays unknown to the hub until the next sync.
                guild = app.cache.get_guild(guild_id)
                if guild is None:
                    preferred_locale, member_count = str(ctx.interaction.guild_locale or "en-US"), None
                else:
                    preferred_locale, member_count = str(guild.preferred_locale), guild.member_count
                await reporter.joined(guild_id, preferred_locale=preferred_locale, member_count=member_count)
                await languages.set_locale(guild_id, chosen)
            key, accent = "kit-language-changed", bot.accent_color
            text = catalog.text(locale, key, bot=bot.name, language=catalog.text(chosen, "kit-language-name"))

        layout = ui.Container(
            ui.TextDisplay(f"### {catalog.text(locale, f'{key}.title')}"),
            ui.TextDisplay(text),
            accent_color=accent,
        )
        await ctx.respond(**ui.render(layout), ephemeral=True)
