"""Manager, scorekeeper and player pages are a separate area: no site menu, no
Board Portal link, no way into /admin, and a manager sign-in never opens the
admin area. Fake data only."""
import os, sys, datetime
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["SECRET_KEY"] = "test"
import sheets, lineups
import app as appmod
import manager_portal as mp

today = datetime.datetime.now(sheets._EASTERN).date()
d = today.strftime("%m/%d/%Y")
P = lambda *n, mgr=(): [{"name": x, "slug": x, "position": "", "last": x.split(" ", 1)[1], "is_manager": x in mgr} for x in n]
SEASON = {"rosters": {"RED": [{"team": "Aces", "manager": "Al Aces", "players": P("Al Aces", "Bob Bat", mgr=("Al Aces",))}]},
          "schedule": [{"division": "RED", "date": d, "dow": "", "time": "9:00 AM", "field": "F1", "home": "Aces", "away": "Bolts",
                        "score_home": "", "score_away": "", "status": "Scheduled", "called_off": False}]}
sheets.league_season = lambda: SEASON
lineups.configured = lambda: True
lineups.log_activity = lambda *a, **k: None
sheets.player_directory = lambda: {"players": [{"name": "Al Aces", "email": "al@example.com"}]}
lineups._read_lineup_rows = lambda: [lineups.LINEUP_HEADERS]
lineups._read_stat_rows = lambda: [lineups.STAT_HEADERS]
lineups.scorer_owner = lambda t: {"division": "RED", "team": "Aces"} if t == "tok" else None
lineups.player_card = lambda n: ({"g": 0, "ab": 0, "r": 0, "h": 0, "b2": 0, "b3": 0, "hr": 0, "rbi": 0, "bb": 0, "avg": ".000"}, [])
lineups.link_owner = lambda t: {"division": "RED", "team": "Aces", "name": "Bob Bat"} if t == "playertoken123" else None

def check(label, ok):
    print(("PASS " if ok else "FAIL ") + label)
    if not ok: sys.exit(1)

LEAKS = ('href="/admin', "Board Portal", 'class="menubar"', 'href="/"')
c = appmod.app.test_client(); mp._misses.clear()
pages = {"sign-in": c.get("/manager").get_data(as_text=True)}
c.post("/manager", data={"last_name": "Aces", "team": "RED|Aces", "email": "al@example.com"})
tok = lineups.team_games("RED", "Aces")[0]["token"]
for name, url in [("team home", "/manager/team"), ("lineup", "/manager/game/" + tok), ("team stats", "/manager/stats"),
                  ("scorekeeper list", "/scorekeeper/tok"), ("player page", "/my-stats/playertoken123")]:
    r = c.get(url); pages[name] = r.get_data(as_text=True); assert r.status_code == 200, (url, r.status_code)
for name, html in pages.items():
    check("%s has no menu, home or admin link" % name, not any(x in html for x in LEAKS))
check("a manager sign-in does not open the admin area", c.get("/admin").status_code == 302 and "/admin/login" in c.get("/admin").headers["Location"])
check("nor the tracker", c.get("/admin/stats-tracker").status_code == 302)
check("the public site still has its menu", 'class="menubar"' in appmod.app.test_client().get("/league/leaders/sample").get_data(as_text=True))
print("ALL PASSED")
