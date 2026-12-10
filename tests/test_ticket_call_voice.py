"""Run: venv/bin/python -m tests.test_ticket_call_voice
The "обзвон" voice channel of a recruitment ticket is deleted on every close path
(approve, reject, delete-channel button, manual ticket deletion, startup sweep), and a
failing Discord call never breaks the close. Runs in a temp cwd so save_data() never
touches the real data.json."""
import asyncio, json, os, tempfile
from pathlib import Path
from types import SimpleNamespace as NS

ROOT = Path(__file__).resolve().parents[1]
os.chdir(tempfile.mkdtemp())            # legacy save_data() writes data.json relative to the cwd
import sys; sys.path.insert(0, str(ROOT))

import discord
from core import db
db.close(); db.init(Path(tempfile.mkdtemp()) / "t.sqlite")
import main  # noqa  (registers legacy modules)
import legacy.state as st
from legacy import tickets as tk

tk.is_ticket_manager = lambda interaction: True
G, TICKET, VOICE, SHARED = 1, 100, 200, 300


def http_error(cls, status):
    return cls(NS(status=status, reason="x"), "x")


class FakeVoice(discord.VoiceChannel):
    """Passes the isinstance(VoiceChannel) check; delete() is recorded or raises."""
    def __init__(self, cid, fail=None):
        self.id, self.fail, self.deleted = cid, fail, False
    async def delete(self, reason=None):
        if self.fail:
            raise self.fail
        self.deleted = True


class FakeGuild:
    def __init__(self, *channels):
        self.id = G
        self.channels = {c.id: c for c in channels}
    def get_channel(self, cid):
        return self.channels.get(cid)
    async def fetch_channel(self, cid):
        raise http_error(discord.NotFound, 404)


class Sink:
    def __init__(self): self.sent = []
    async def send(self, *a, **kw): self.sent.append(kw)
    async def defer(self, **kw): pass
    async def edit(self, **kw): pass
    def is_done(self): return True


def interaction(guild, channel_id):
    embed = discord.Embed(title="📋 Новая заявка")
    embed.set_footer(text="DIAMOND • 42")
    async def fetch_user(uid): raise http_error(discord.Forbidden, 403)      # closed DMs
    msg = NS(embeds=[embed], edit=Sink().edit)
    return NS(guild=guild, guild_id=G, channel=NS(id=channel_id, send=Sink().send), message=msg,
              user=NS(id=7, mention="<@7>"), client=NS(fetch_user=fetch_user, get_channel=lambda c: None),
              response=Sink(), followup=Sink())


def link(ticket=TICKET, voice=VOICE):
    st.ticket_voice_channels.clear()
    st.ticket_voice_channels[ticket] = voice


def persisted_links():
    with open("data.json", encoding="utf-8") as f:
        return json.load(f).get("ticket_voice_channels", {})


async def main_async():
    # 1. approve deletes the obzvon voice and forgets the link (also on disk)
    vc = FakeVoice(VOICE); guild = FakeGuild(vc); link()
    view = tk.ApplicationReviewView(42)
    await tk.ApplicationReviewView.approve(view, interaction(guild, TICKET), None)
    assert vc.deleted, "approve left the obzvon voice channel behind"
    assert TICKET not in st.ticket_voice_channels and persisted_links() == {}

    # 2. reject (modal submit) deletes it too
    vc = FakeVoice(VOICE); guild = FakeGuild(vc); link()
    inter = interaction(guild, TICKET)
    modal = tk.RejectModal(42, inter.message, inter.channel)
    modal.reason._value = "нет"
    await modal.on_submit(inter)
    assert vc.deleted, "reject left the obzvon voice channel behind"
    assert TICKET not in st.ticket_voice_channels

    # 3. the delete-channel button still deletes it
    vc = FakeVoice(VOICE); guild = FakeGuild(vc); link()
    inter = interaction(guild, TICKET)
    async def ch_delete(reason=None): inter.channel.gone = True
    inter.channel.delete = ch_delete
    real_sleep = tk.asyncio.sleep; tk.asyncio.sleep = lambda s: real_sleep(0)
    await tk.PostCloseView.delete_channel(tk.PostCloseView(), inter, None)
    tk.asyncio.sleep = real_sleep
    assert vc.deleted and inter.channel.gone

    # 4. robustness: already gone / no permission / not cached -> logged, close still completes
    for fail in (http_error(discord.NotFound, 404), http_error(discord.Forbidden, 403), RuntimeError("boom")):
        guild = FakeGuild(FakeVoice(VOICE, fail=fail)); link()
        await tk.ApplicationReviewView.approve(tk.ApplicationReviewView(42), interaction(guild, TICKET), None)
        assert TICKET not in st.ticket_voice_channels
    link(); await tk._delete_ticket_call_voice(FakeGuild(), TICKET)          # not cached, fetch -> NotFound
    assert TICKET not in st.ticket_voice_channels
    await tk._delete_ticket_call_voice(FakeGuild(), 999)                     # no link at all: no-op

    # 5. the guild's shared interview channel is never deleted, only unlinked
    shared = FakeVoice(SHARED); st.interview_channels[G] = SHARED; link(voice=SHARED)
    await tk._delete_ticket_call_voice(FakeGuild(shared), TICKET)
    assert not shared.deleted and TICKET not in st.ticket_voice_channels
    st.interview_channels.pop(G)

    # 6. ticket channel deleted by hand -> its voice goes too; voice deleted by hand -> link dropped
    vc = FakeVoice(VOICE); guild = FakeGuild(vc); link()
    await tk._ticket_channel_deleted(NS(id=TICKET, guild=guild))
    assert vc.deleted and TICKET not in st.ticket_voice_channels
    link(); await tk._ticket_channel_deleted(NS(id=VOICE, guild=FakeGuild()))
    assert TICKET not in st.ticket_voice_channels

    # 7. startup sweep: ticket vanished while the bot was down -> voice deleted; live ticket kept
    vc = FakeVoice(VOICE); guild = FakeGuild(vc); vc.guild = guild; link()
    await tk.sweep_ticket_call_voices(NS(get_channel=lambda c: vc if c == VOICE else None))
    assert vc.deleted and TICKET not in st.ticket_voice_channels
    vc = FakeVoice(VOICE); guild = FakeGuild(vc, NS(id=TICKET)); vc.guild = guild; link()
    await tk.sweep_ticket_call_voices(NS(get_channel=lambda c: vc if c == VOICE else None))
    assert not vc.deleted and st.ticket_voice_channels == {TICKET: VOICE}

    # 8. the link survives a restart (save -> load)
    st.save_data(); st.ticket_voice_channels.clear(); st.load_data()
    assert st.ticket_voice_channels == {TICKET: VOICE}


asyncio.run(main_async())
print("ticket call-voice tests OK")
