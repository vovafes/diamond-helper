"""Run: venv/bin/python -m tests.test_private_vc
A private (temporary) voice room is always deleted together with its control-panel
message: on disconnect, on being moved out, on manual deletion, in the startup sweep and
when the creator leaves before the room is ready. Discord errors never stop the cleanup.
Runs in a temp cwd so save_data() never touches the real data.json."""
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
from legacy import core_events as ce, private_vc as pv

G, TRIGGER, CATEGORY, PANEL_CH, OTHER = 1, 10, 11, 12, 13


def http_error(cls, status):
    return cls(NS(status=status, reason="x"), "x")


class Chan:
    """Voice channel (room / trigger / other). Identity equality, like discord.py channels."""
    def __init__(self, cid, members=None, fail=None):
        self.id, self.members, self.fail, self.deleted = cid, members or [], fail, False
        self.user_limit, self.mention = 10, f"<#{cid}>"
    async def delete(self, reason=None):
        if self.fail:
            raise self.fail
        self.deleted = True


class PanelChannel:
    def __init__(self, fail=None):
        self.id, self.fail, self.deleted, self.sent = PANEL_CH, fail, [], []
        self.next_id = 500
    async def send(self, **kw):
        self.next_id += 1
        self.sent.append(self.next_id)
        if self.on_send:
            await self.on_send()
        return NS(id=self.next_id)
    on_send = None
    async def fetch_message(self, mid):       # the old code path: needs Read Message History
        raise http_error(discord.Forbidden, 403)
    def get_partial_message(self, mid):
        async def delete():
            if self.fail:
                raise self.fail
            self.deleted.append(mid)
        return NS(delete=delete)


class Guild:
    def __init__(self, panel):
        self.id = G
        self.chans = {PANEL_CH: panel, TRIGGER: Chan(TRIGGER), OTHER: Chan(OTHER)}
        self.default_role, self.me, self.next_id = object(), object(), 1000
        self.room_fail = None
    def get_channel(self, cid):
        return self.chans.get(cid)
    async def create_voice_channel(self, name, **kw):
        self.next_id += 1
        room = Chan(self.next_id, fail=self.room_fail)
        self.chans[room.id] = room
        return room


class Member:
    def __init__(self, guild, move_fail=None):
        self.id, self.bot, self.guild, self.display_name = 7, False, guild, "Вова"
        self.move_fail, self.channel, self.mention = move_fail, None, "<@7>"
    async def move_to(self, ch, reason=None):
        if self.move_fail:
            raise self.move_fail
        if self.channel is not None and self in self.channel.members:
            self.channel.members.remove(self)
        ch.members.append(self); self.channel = ch


def setup(panel_fail=None, move_fail=None):
    st.private_vcs.clear()
    st.private_vc_settings[G] = {"create_channel_id": TRIGGER, "category_id": CATEGORY, "panel_channel_id": PANEL_CH}
    panel = PanelChannel(fail=panel_fail)
    guild = Guild(panel)
    return guild, panel, Member(guild, move_fail)


async def join_trigger(guild, member):
    trigger = guild.chans[TRIGGER]
    trigger.members.append(member); member.channel = trigger
    await ce.on_voice_state_update(member, NS(channel=None), NS(channel=trigger))
    return member.channel


async def leave(member, to=None):
    room = member.channel
    room.members.remove(member); member.channel = to
    if to is not None:
        to.members.append(member)
    await ce.on_voice_state_update(member, NS(channel=room), NS(channel=to))


def on_disk():
    with open("data.json", encoding="utf-8") as f:
        return json.load(f).get("private_vcs", {})


async def main_async():
    # 1. joining the trigger creates a room with a panel, and the link is persisted
    guild, panel, m = setup()
    room = await join_trigger(guild, m)
    data = st.private_vcs[room.id]
    assert data["panel_msg_id"] == panel.sent[-1] and data["panel_channel_id"] == PANEL_CH
    assert on_disk()[str(room.id)]["panel_msg_id"] == panel.sent[-1], "room link not persisted"

    # 2. disconnect from the room -> room AND its control panel are deleted
    await leave(m)
    assert room.deleted and panel.deleted == [data["panel_msg_id"]], "control panel outlived its room"
    assert room.id not in st.private_vcs and on_disk() == {}

    # 3. moved out into another channel -> same
    guild, panel, m = setup()
    room = await join_trigger(guild, m)
    await leave(m, to=guild.chans[OTHER])
    assert room.deleted and panel.deleted == [panel.sent[-1]]

    # 4. not empty yet (someone stays) -> nothing is deleted; mute toggle inside the room -> nothing
    guild, panel, m = setup()
    room = await join_trigger(guild, m)
    room.members.append(NS(id=8))
    await leave(m)
    assert not room.deleted and panel.deleted == [] and room.id in st.private_vcs
    await ce.on_voice_state_update(NS(id=8, bot=False, guild=guild), NS(channel=room), NS(channel=room))
    assert not room.deleted

    # 5. robustness: panel already gone / no permission; room delete forbidden -> cleanup completes
    for fail in (http_error(discord.NotFound, 404), http_error(discord.Forbidden, 403), RuntimeError("boom")):
        guild, panel, m = setup(panel_fail=fail)
        room = await join_trigger(guild, m)
        await leave(m)
        assert room.deleted and room.id not in st.private_vcs
    guild, panel, m = setup()
    guild.room_fail = http_error(discord.Forbidden, 403)
    room = await join_trigger(guild, m)
    await leave(m)
    assert panel.deleted == [panel.sent[-1]] and room.id not in st.private_vcs

    # 6. private rooms are cleaned up even after the system is switched off in settings
    guild, panel, m = setup()
    room = await join_trigger(guild, m)
    st.private_vc_settings.pop(G)
    await leave(m)
    assert room.deleted and panel.deleted

    # 7. room deleted by hand (owner has manage_channels) -> its panel goes too
    guild, panel, m = setup()
    room = await join_trigger(guild, m)
    guild.chans.pop(room.id)
    await pv._pvc_channel_deleted(NS(id=room.id, guild=guild))
    assert panel.deleted == [panel.sent[-1]] and room.id not in st.private_vcs

    # 8. creator left the trigger before being moved -> the empty room is removed, no panel sent
    guild, panel, m = setup(move_fail=http_error(discord.HTTPException, 400))
    await join_trigger(guild, m)
    rooms = [c for c in guild.chans.values() if isinstance(c, Chan) and c.id > 1000]
    assert rooms and rooms[0].deleted and st.private_vcs == {} and panel.sent == []

    # 9. creator left while the panel was being sent -> the late panel is deleted, not orphaned
    guild, panel, m = setup()
    async def creator_leaves(): await leave(m)
    panel.on_send = creator_leaves
    await join_trigger(guild, m)
    room = guild.chans[guild.next_id]
    assert room.deleted and panel.sent and panel.deleted == panel.sent and st.private_vcs == {}

    # 10. survives a restart, and the startup sweep removes empty/vanished rooms with their panels
    guild, panel, m = setup()
    empty = await join_trigger(guild, m); empty.members.clear()
    m2 = Member(guild); busy = await join_trigger(guild, m2)
    m3 = Member(guild); gone = await join_trigger(guild, m3); guild.chans.pop(gone.id)
    saved = dict(st.private_vcs)
    st.private_vcs.clear(); st.load_data()
    assert st.private_vcs == saved, "private rooms not restored after restart"
    await pv.sweep_private_vcs(NS(get_guild=lambda gid: guild if gid == G else None))
    assert empty.deleted and not busy.deleted and set(st.private_vcs) == {busy.id}
    assert sorted(panel.deleted) == sorted([saved[empty.id]["panel_msg_id"], saved[gone.id]["panel_msg_id"]])


asyncio.run(main_async())
print("private voice room tests OK")
