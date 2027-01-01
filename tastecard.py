"""The private card with what the bot learned about someone, where they can take things off it."""
import discord
from discord import ui

import radiomenu
from phrases import MY_RADIO
from pressed import Menu
from style import MENU_SECONDS, card, err, escape, meta

ARTISTS_SHOWN = 8
SONGS_SHOWN = 8
AVOIDED_SHOWN = 4
SKIPPED_SHOWN = 5  # all of them fit in one menu, which holds 25
STORE_DOWN = "I can't reach the place where I keep what people like. Try again in a moment."


def shown(taste):
    """The artists and songs they like, and the artists and songs they skip."""
    return taste.top_artists()[:ARTISTS_SHOWN], taste.top_songs()[:SONGS_SHOWN], taste.avoided()[:AVOIDED_SHOWN], taste.skipped()[:SKIPPED_SHOWN]


def taste_card(music, taste, note=None):
    artists, songs, avoided, skipped = shown(taste)
    if not (artists or songs or avoided or skipped):
        return card('music', "What you like", note, "I don't know yet. Ask for songs, and let the ones you like play to the end.")
    return card('music', "What you like", note,
                artists and f"**Artists**\n{', '.join(escape(name) for name in artists)}",
                songs and "**Songs**\n" + '\n'.join(f"• {escape(music.name_of(song))}" for song in songs),
                avoided and f"**You keep skipping**\n{', '.join(escape(name) for name in avoided)}",
                skipped and "**Stays off your radio**\n" + '\n'.join(f"• {escape(music.name_of(song))}" for song in skipped),
                meta("Only you can see this", "Learned from what you ask for, replay, hear to the end and skip", "Fades over time"))


class TasteMenu(Menu):
    def __init__(self, music, user_id):
        super().__init__(timeout=MENU_SECONDS)
        self.music = music
        self.user_id = user_id
        self.fill()

    def fill(self, sure=False):
        """Put on the buttons that fit. sure: asking whether to really start over."""
        self.clear_items()
        artists, songs, avoided, skipped = shown(self.music.people.taste(self.user_id))
        self.offered = [*((name, "Artist", {'artist': name}) for name in artists),
                        *((self.music.name_of(song), "Song", {'song_id': song['id']}) for song in songs),
                        *((name, "You keep skipping", {'artist': name}) for name in avoided),
                        *((self.music.name_of(song), "Stays off your radio", {'song_id': song['id']}) for song in skipped)]
        if not self.offered:
            return
        if sure:
            self.add_item(self.forget_all)
            self.add_item(self.keep_it)
            return
        self.pick.options = [discord.SelectOption(label=label[:100], description=what, value=str(i))
                             for i, (label, what, _) in enumerate(self.offered)]
        self.add_item(self.pick)
        self.add_item(self.play)
        self.add_item(self.start_over)

    async def forget(self, interaction, done, **what):
        await interaction.response.defer()
        forgotten = await self.music.people.forget(self.user_id, **what)
        self.fill()
        await self.show(interaction.edit_original_response, done if forgotten else err(STORE_DOWN))

    async def show(self, edit, note=None):
        await edit(embed=taste_card(self.music, self.music.people.taste(self.user_id), note), view=self)

    @ui.select(placeholder="Take something off")
    async def pick(self, interaction, select):
        label, _, what = self.offered[int(select.values[0])]
        await self.forget(interaction, f"Forgot {escape(label)}.", **what)

    @ui.button(label="Play my radio", style=discord.ButtonStyle.blurple)
    async def play(self, interaction, button):
        await radiomenu.start(self.music, interaction, MY_RADIO)

    @ui.button(label="Start over", style=discord.ButtonStyle.gray)
    async def start_over(self, interaction, button):
        self.fill(sure=True)
        await self.show(interaction.response.edit_message, "**Forget everything I learned about you?** This can't be undone.")

    @ui.button(label="Forget it all", style=discord.ButtonStyle.red)
    async def forget_all(self, interaction, button):
        await self.forget(interaction, "Forgot everything.")

    @ui.button(label="Keep it", style=discord.ButtonStyle.gray)
    async def keep_it(self, interaction, button):
        self.fill()
        await self.show(interaction.response.edit_message)


async def show(music, interaction):
    user_id = interaction.user.id
    await interaction.response.defer(ephemeral=True)
    if not await music.people.load([user_id]):
        return await interaction.followup.send(err(STORE_DOWN), ephemeral=True)
    menu = TasteMenu(music, user_id)
    await interaction.followup.send(embed=taste_card(music, music.people.taste(user_id)), ephemeral=True,
                                    **({'view': menu} if menu.children else {}))
