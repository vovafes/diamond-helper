"""Run: venv/bin/python -m tests.test_cabinet_academy   (the "Баллы академии" button of the personal cabinet)"""
import asyncio, os, tempfile
from pathlib import Path
from types import SimpleNamespace as NS

ROOT = Path(__file__).resolve().parents[1]
os.chdir(tempfile.mkdtemp())
import sys; sys.path.insert(0, str(ROOT))

from core import db, modules
db.close(); db.init(Path(tempfile.mkdtemp()) / "t.sqlite")
import main  # noqa
import legacy.state as st
from legacy.cabinet import PersonalCabinetView
from modules import academy as ac

G = 1
class Member:
    def __init__(self, uid, role_ids=()):
        self.id = uid; self.roles = [NS(id=r) for r in role_ids]
        self.guild = NS(id=G); self.guild_permissions = NS(administrator=False)

cadet, outsider = Member(1, [10]), Member(2)
st.roster_settings[G] = {"academy_role_id": 10}

def inter(user):
    out = []
    async def send_message(text=None, **kw): out.append(kw.get("embed") or text)
    return NS(guild_id=G, user=user, response=NS(send_message=send_message)), out

async def main_():
    view = PersonalCabinetView()
    btn = next(c for c in view.children if c.custom_id == "cabinet_academy")
    assert btn.row == 1 and sum(1 for c in view.children if c.row == 1) == 3
    modules.set_config(G, "academy", {"enabled": False})
    i, out = inter(cadet); await btn.callback(i)
    assert "выключена" in out[0]
    modules.set_config(G, "academy", {"enabled": True, "threshold": 10})
    ac.reset_user(G, 1); ac.add_points(G, 1, 7)
    i, out = inter(outsider); await btn.callback(i)
    assert "только для участников академии" in out[0]
    i, out = inter(cadet); await btn.callback(i)
    assert "**Баллы академии:** 7" in out[0].description and "7 / 10" in out[0].description

asyncio.run(main_())
print("cabinet academy tests OK")
