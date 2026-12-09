"""Board view of portal use: sign-ins, visits, lineup saves, prints and stats saves
are logged (never blocking the manager if logging fails), and the tracker shows,
for today and the next week, who has been in, who saved a lineup and who printed
it. Fake data only."""
import os, sys, datetime
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["SECRET_KEY"] = "test"
import sheets, lineups
import app as appmod
import manager_portal as mp

today = datetime.datetime.now(sheets._EASTERN).date()
fmt = lambda d: d.strftime("%m/%d/%Y")
TODAY, LATER = fmt(today), fmt(today + datetime.timedelta(days=3))
def P(*names, mgr=()):
    return [{"name": n, "slug": n, "position": "", "last": n.split(" ", 1)[1], "is_manager": n in mgr} for n in names]
def G(date, home, away):
    return {"division": "RED", "date": date, "dow": "", "time": "9:00 AM", "field": "F1", "home": home, "away": away,
            "score_home": "", "score_away": "", "status": "Scheduled", "called_off": False}
SEASON = {"rosters": {"RED": [
    {"team": "Aces",  "manager": "Al Aces", "players": P("Al Aces", "Bob Bat", mgr=("Al Aces",))},
    {"team": "Bolts", "manager": "Ed Elm",  "players": P("Ed Elm", "Fred Fox", mgr=("Ed Elm",))}]},
  "schedule": [G(TODAY, "Aces", "Bolts"), G(LATER, "Bolts", "Aces")]}
sheets.league_season = lambda: SEASON
lineups.configured = lambda: True
sheets.player_directory = lambda: {"players": [{"name": "Al Aces", "email": "al@example.com"}, {"name": "Ed Elm", "email": "ed@example.com"}]}

log, lstore = [], []
def fake_log(div, team, who, event, detail=""):
    log.append([datetime.datetime.now(sheets._EASTERN).strftime("%Y-%m-%d %H:%M:%S"), div, team, who, event, detail])
    lineups._activity_cache["ts"] = 0.0
lineups.log_activity = fake_log
lineups._read_lineup_rows = lambda: [lineups.LINEUP_HEADERS] + lstore
def wl(key, team, rows): lstore[:] = [r for r in lstore if not (r[0] == key and lineups._same_team(r[2], team))] + rows
lineups._write_lineup_rows = wl
_orig = sheets._control_tab_rows
sheets._control_tab_rows = lambda tab, h, d: ([lineups.ACTIVITY_HEADERS] + log) if tab == lineups.ACTIVITY_TAB else _orig(tab, h, d)

def check(label, ok):
    print(("PASS " if ok else "FAIL ") + label)
    if not ok: sys.exit(1)

c = appmod.app.test_client(); mp._misses.clear()
check("a failed sign-in is not logged", (c.post("/manager", data={"last_name": "Aces", "team": "RED|Aces", "email": "bad@x.com"}), not log)[1])
c.post("/manager", data={"last_name": "Aces", "team": "RED|Aces", "email": "al@example.com"})
check("sign-in is logged with the manager's name", log and log[-1][2:5] == ["Aces", "Al Aces", "Signed in"])
tok = lineups.team_games("RED", "Aces")[0]["token"]
t = c.get("/manager/game/" + tok).get_data(as_text=True).split('name="csrf" value="')[1].split('"')[0]
c.post("/manager/game/" + tok, data={"csrf": t, "name": ["Al Aces", "Bob Bat"], "pos": ["P", "C"], "status": ["IN", "IN"]})
check("lineup save is logged", log[-1][4] == "Saved lineup")
c.get("/manager/game/%s/print" % tok)
check("print is logged", log[-1][4] == "Printed")

up = {u["team"]: u for u in lineups.upcoming_status()}
a, b = up["Aces"], up["Bolts"]
check("Aces: seen, lineup saved and printed for today", a["last_seen"] and a["games"][0]["lineup_at"] and a["games"][0]["printed_at"])
check("Aces' later game has no lineup or print yet", len(a["games"]) == 2 and not a["games"][1]["lineup_at"] and not a["games"][1]["printed_at"])
check("Bolts: never seen, nothing saved", not b["last_seen"] and not any(g["lineup_at"] or g["printed_at"] for g in b["games"]))

ac = appmod.app.test_client()
with ac.session_transaction() as s: s["admin"] = True
page = ac.get("/admin/stats-tracker").get_data(as_text=True)
check("board page shows it", "Last seen in the portal" in page and "not yet" in page and "No lineup yet" in page and "Printed" in page and "Not printed" in page)
print("ALL PASSED")
