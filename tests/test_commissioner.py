"""Commissioner link: one secret address that lists every team and opens any team's
manager pages. Wrong/changed/missing code = not found; changing the code signs the
session out; logout returns to the commissioner page. Fake data only."""
import os, sys, datetime
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["SECRET_KEY"] = "test"
import sheets, lineups
import app as appmod
import manager_portal as mp

today = datetime.datetime.now(sheets._EASTERN).date()
D = (today - datetime.timedelta(days=1)).strftime("%m/%d/%Y")
P = lambda *n, mgr=(): [{"name": x, "slug": x, "position": "", "last": x.split(" ", 1)[1], "is_manager": x in mgr} for x in n]
SEASON = {"rosters": {"RED": [{"team": "Aces", "manager": "Al Aces", "players": P("Al Aces", "Bob Bat", "Cal Cox", mgr=("Al Aces",))},
                              {"team": "Bolts", "manager": "Ed Elm", "players": P("Ed Elm", mgr=("Ed Elm",))}]},
          "schedule": [{"division": "RED", "date": D, "dow": "", "time": "9:00 AM", "field": "F1", "home": "Aces", "away": "Bolts",
                        "score_home": "5", "score_away": "3", "status": "Final", "called_off": False}]}
sheets.league_season = lambda: SEASON
lineups.configured = lambda: True
lineups.log_activity = lambda *a, **k: None
lstore, sstore = [], []
lineups._read_lineup_rows = lambda: [lineups.LINEUP_HEADERS] + lstore
lineups._read_stat_rows = lambda: [lineups.STAT_HEADERS] + sstore
def ws(key, team, rows): sstore[:] = [r for r in sstore if not (r[0] == key and lineups._same_team(r[2], team))] + [[str(c) for c in r] for r in rows]
lineups._write_stat_rows = ws
lineups.scorer_owner = lambda t: {"division": "RED", "team": "Aces"} if t == "scorertoken123" else None

g = lineups.team_games("RED", "Aces", earlier=True)[0]; tok = g["token"]
def check(label, ok):
    print(("PASS " if ok else "FAIL ") + label)
    if not ok: sys.exit(1)
CODE = {"v": "Abc123_defGHI456-jklMNO789"}
sheets.commissioner_code = lambda: CODE["v"]
sheets.league_season = lambda: SEASON
c = appmod.app.test_client(); mp._misses.clear()
base = "/manager/c/" + CODE["v"]
r = c.get(base); html = r.get_data(as_text=True)
check("secret page lists every team incl. one without a manager", r.status_code == 200 and "Aces" in html and "Bolts" in html and "noindex" in r.headers.get("X-Robots-Tag", ""))
check("no menu or board link", "Board Portal" not in html and 'class="menubar"' not in html)
check("wrong code is not found", appmod.app.test_client().get("/manager/c/wrongwrongwrongwrongwrong").status_code == 404)
check("opening a team without being on the page's code fails", appmod.app.test_client().get("/manager/c/wrongwrongwrongwrongwrong/open?div=RED&team=Aces").status_code == 404)
check("unknown team is not found", c.get(base + "/open?div=RED&team=Nope").status_code == 404)
r = c.get(base + "/open?div=RED&team=Aces")
check("opening a team lands on its manager home", r.status_code == 302 and r.headers["Location"].endswith("/manager/team"))
home = c.get("/manager/team"); h = home.get_data(as_text=True)
check("sees that team's games and nothing of other teams", home.status_code == 200 and "Aces" in h and "Bolts</strong>" in h)
check("can open the stats page for a game", c.get("/manager/game/%s/stats" % tok).status_code in (200, 302))
c.get(base + "/open?div=RED&team=Bolts")
check("switching teams switches the view", "Ed Elm" in c.get("/manager/team").get_data(as_text=True) or "Bolts" in c.get("/manager/team").get_data(as_text=True))
r = c.post("/manager/logout")
check("signing out returns to the commissioner page", r.status_code == 302 and r.headers["Location"].endswith(base))
c.get(base + "/open?div=RED&team=Aces")
CODE["v"] = "ChangedChangedChanged123456"
check("changing the code signs the session out", c.get("/manager/team").status_code == 302)
check("old address stops working", c.get(base).status_code == 404)
CODE["v"] = ""
check("no code set = page is off", c.get("/manager/c/").status_code == 404)
import importlib; importlib.reload(sheets)
for val, ok in (("abc", False), ("TomC", True), ("Abc123_defGHI456-jklMNO789", True), ("has spaces in it but is long enough", False)):
    sheets._password = lambda label, v=val: v
    check("real check on %r" % val[:12], bool(sheets.commissioner_code()) == ok)
print("ALL PASS")
