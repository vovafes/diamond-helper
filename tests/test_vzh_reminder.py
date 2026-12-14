"""Run: venv/bin/python -m tests.test_vzh_reminder
The VZH reminder DM goes out once per person: two loop passes = one DM, and reloading
event_lists from disk in the middle of the mailing (on_ready after a reconnect) can't repeat it."""
import asyncio, os, tempfile
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.chdir(tempfile.mkdtemp())            # save_data() writes data.json relative to the cwd
import sys; sys.path.insert(0, str(ROOT))

import main  # noqa  (registers legacy modules)
import legacy.state as st
from legacy import timers

NOW = datetime(2026, 1, 1, 20, 0)
MID = 777
sent = []
reload_during_send = []


class User:
    def __init__(self, uid): self.id = uid
    async def send(self, **kw):
        sent.append(self.id)
        if reload_during_send:                 # simulates on_ready -> load_data() while we are mailing
            reload_during_send.pop()
            st.load_data()
            await asyncio.sleep(0)


class FakeBot:
    async def fetch_user(self, uid): return User(uid)


timers.bot = FakeBot()
timers.now_msk = lambda: NOW


def fresh_event():
    st.event_lists.clear(); sent.clear()
    st.event_lists[MID] = {"cmd": "vzh", "title": "ВЗХ", "event_time": "20:30", "closed": False, "reminded": False,
                           "event_datetime": (NOW + timedelta(minutes=20)).isoformat(),
                           "slots": {1: 10, 2: 11, 3: 10, 4: None}, "reserve": []}
    st.save_data()


async def main_():
    run = timers.vzh_reminder_loop.coro
    # two passes -> one DM per person (slots 1 and 3 hold the same user)
    fresh_event()
    await run(); await run()
    assert sorted(sent) == [10, 11], sent
    assert st.event_lists[MID]["reminded"] is True and sorted(st.event_lists[MID]["reminded_users"]) == [10, 11]

    # the event list is reloaded from disk mid-mailing: no repeat, even for a stale-flag copy
    fresh_event(); reload_during_send.append(1)
    await run(); await run()
    assert sorted(sent) == [10, 11], sent

    # a pass over a copy without the flag (old object replaced) still skips people who already got the DM
    fresh_event()
    st.event_lists[MID]["reminded_users"] = [10]
    await run()
    assert sent == [11], sent

    # the event has already started: nothing is sent
    fresh_event(); st.event_lists[MID]["event_datetime"] = (NOW - timedelta(minutes=1)).isoformat()
    await run()
    assert sent == []

    # a repeated on_ready does not overwrite in-memory event_lists with the disk copy
    fresh_event(); st.event_lists[MID]["title"] = "изменён в памяти"
    st.load_data()
    assert st.event_lists[MID]["title"] == "изменён в памяти"

asyncio.run(main_())
print("vzh reminder tests OK")
