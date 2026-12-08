"""Manager portal: sign-in needs email AND code, a manager sees only their own
team, the lineup is checked and saved, subs come from the division's other
teams, and the print sheet appears only after a lineup is saved. Fake data only."""
import os, sys, datetime
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["SECRET_KEY"] = "test"
import sheets
import lineups
import app as appmod

today = datetime.datetime.now(sheets._EASTERN).date()
fmt = lambda d: d.strftime("%m/%d/%Y")
D1, D2, DPAST = fmt(today + datetime.timedelta(days=3)), fmt(today + datetime.timedelta(days=10)), fmt(today - datetime.timedelta(days=9))

def P(*names): return [{"name": n, "slug": n.lower().replace(" ", "-"), "position": ""} for n in names]
SEASON = {
    "rosters": {"RED": [
        {"team": "Aces", "manager": "Al Aces", "players": P("Al Aces", "Bob Bat", "Cal Cox", "Dan Dee")},
        {"team": "Bolts", "manager": "Ed Elm", "players": P("Ed Elm", "Fred Fox", "Gus Gray")},
    ], "BLUE": [{"team": "Cubs", "manager": "Hal Hay", "players": P("Hal Hay", "Ivan Ivy")}]},
    "schedule": [
        {"division": "RED", "date": D1, "dow": "", "time": "9:00 AM", "field": "JCP - Field 1", "home": "Aces", "away": "Bolts", "score_home": "", "score_away": "", "status": "Scheduled", "called_off": False},
        {"division": "RED", "date": D2, "dow": "", "time": "10:30 AM", "field": "JCP - Field 2", "home": "Bolts", "away": "Aces", "score_home": "", "score_away": "", "status": "Scheduled", "called_off": False},
        {"division": "RED", "date": DPAST, "dow": "", "time": "9:00 AM", "field": "JCP - Field 1", "home": "Aces", "away": "Bolts", "score_home": "5", "score_away": "3", "status": "Final", "called_off": False},
        {"division": "BLUE", "date": D1, "dow": "", "time": "9:00 AM", "field": "JCP - Field 3", "home": "Cubs", "away": "Cubs2", "score_home": "", "score_away": "", "status": "Scheduled", "called_off": False},
    ],
}
sheets.league_season = lambda: SEASON
lineups.configured = lambda: True

access = [lineups.ACCESS_HEADERS,
    ["RED", "Aces", "Al Aces", "Al@Example.com", "Ace 42"],
    ["RED", "Bolts", "Ed Elm", "ed@example.com", "bolt7"],
    ["BLUE", "Cubs", "Hal Hay", "", ""],            # blank email + code: must never match
]
lineups._read_access_rows = lambda: access
store = []
lineups._read_lineup_rows = lambda: [lineups.LINEUP_HEADERS] + store
def fake_write(key, team, rows):
    store[:] = [r for r in store if not (r[0] == key and lineups._same_team(r[2], team))] + rows
lineups._write_lineup_rows = fake_write

def fresh():
    lineups._access_cache["rows"] = None
    return appmod.app.test_client()

def login(c, email="al@example.com", code="ace42"):
    return c.post("/manager", data={"email": email, "code": code})

# --- Sign-in -----------------------------------------------------------------
c = fresh()
assert c.get("/manager").status_code == 200
assert c.get("/manager/team").status_code == 302                       # not signed in
r = login(c, code="wrong");            assert r.status_code == 200 and "match. Please check" in r.get_data(as_text=True)
r = login(c, email="nobody@x.com");    assert "match. Please check" in r.get_data(as_text=True)
r = login(c, email="", code="");       assert "match. Please check" in r.get_data(as_text=True)
r = login(c, email="", code="");       assert c.get("/manager/team").status_code == 302
# Blank row on the sheet: empty email + empty code is not a way in
r = login(c, email="", code=""); assert "match. Please check" in r.get_data(as_text=True)
# Right email, someone else's code
r = login(c, email="al@example.com", code="bolt7"); assert "match. Please check" in r.get_data(as_text=True)
# Capitals and spaces don't matter
r = login(c, email=" AL@example.COM ", code="ACE  42")
assert r.status_code == 302 and r.headers["Location"].endswith("/manager/team"), r.status_code

# --- Home: only Aces' own upcoming games -------------------------------------
html = c.get("/manager/team").get_data(as_text=True)
assert "Aces" in html and html.count('class="game"') == 2, html.count('class="game"')
assert "vs." in html and "Bolts" in html and "Field 3" not in html and "Cubs" not in html
assert DPAST not in html                                               # played game not offered
assert "Lineup not set yet" in html and "Print score sheet" not in html

games = lineups.team_games("RED", "Aces")
tok1, tok2 = games[0]["token"], games[1]["token"]
assert len(games) == 2 and games[0]["is_home"] and not games[1]["is_home"]

# --- Lineup page: roster + subs from OTHER teams only ------------------------
html = c.get("/manager/game/" + tok1).get_data(as_text=True)
for n in ("Al Aces", "Bob Bat", "Cal Cox", "Dan Dee"): assert 'value="%s"' % n in html
assert '<optgroup label="Bolts">' in html and "Fred Fox" in html and "Hal Hay" not in html
assert html.count('<option value="Fred Fox">') == 1
assert all(code in html for code in ("LCF", "RCF", "SF", "EH", "SS")) and "Position…" in html
csrf = html.split('name="csrf" value="')[1].split('"')[0]

def post(token, names, pos, st, tok=csrf):
    return c.post("/manager/game/" + token, data={"csrf": tok, "name": names, "pos": pos, "status": st})

# --- Save checks -------------------------------------------------------------
assert post(tok1, ["Al Aces"], ["P"], ["IN"], tok="bad").status_code == 400          # no CSRF token
r = post(tok1, ["Al Aces", "Zed Nobody"], ["P", "C"], ["IN", "IN"])
assert r.status_code == 200 and "on this team or in the division" in r.get_data(as_text=True) and store == []
r = post(tok1, ["Al Aces", "Al Aces"], ["P", "C"], ["IN", "IN"])
assert "listed twice" in r.get_data(as_text=True) and store == []
r = post(tok1, ["Al Aces"], ["XX"], ["IN"]);   assert "unknown position" in r.get_data(as_text=True) and store == []
r = post(tok1, ["Al Aces"], ["P"], ["OUT"]);   assert "at least one player" in r.get_data(as_text=True) and store == []
# print before any save sends the manager to the lineup page
assert c.get("/manager/game/%s/print" % tok1).headers["Location"].endswith("/manager/game/" + tok1)

# A real lineup: order = order submitted; a sub from Bolts; one player out
r = post(tok1, ["Cal Cox", "Al Aces", "Fred Fox", "Bob Bat", "Dan Dee"],
               ["SS",      "P",       "RF",       "SS",      "LF"],
               ["IN",      "IN",      "IN",       "IN",      "OUT"])
assert r.status_code == 302 and "saved=" in r.headers["Location"], r.get_data(as_text=True)[:400]
assert [(x[6], x[7], x[8], x[9], x[10]) for x in store] == [
    (1, "Cal Cox", "SS", "IN", ""), (2, "Al Aces", "P", "IN", ""),
    (3, "Fred Fox", "RF", "IN", "Yes"), (4, "Bob Bat", "SS", "IN", ""),
    ("", "Dan Dee", "", "OUT", "")], store
assert all(x[1] == "RED" and x[2] == "Aces" and x[5] == "Bolts" for x in store)

# Home page now shows it saved; page reload shows duplicate-SS warning on re-save
home = c.get("/manager/team?saved=" + tok1).get_data(as_text=True)
assert "Lineup saved · 4 playing" in home and "Print score sheet" in home and "✓ Lineup saved." in home
r = post(tok1, ["Cal Cox", "Bob Bat"], ["SS", "SS"], ["IN", "IN"])
assert r.status_code == 302                                           # warnings never block a save
assert "Cal Cox" in [x[7] for x in store] and len(store) == 2 and "Fred Fox" not in [x[7] for x in store]

# Re-opening shows what was saved (batting order kept)
html = c.get("/manager/game/" + tok1).get_data(as_text=True)
assert html.index('value="Cal Cox"') < html.index('value="Bob Bat"')

# The next game starts from the last saved lineup, minus subs
post(tok1, ["Cal Cox", "Fred Fox", "Al Aces"], ["SS", "RF", "P"], ["IN", "IN", "IN"])
html2 = c.get("/manager/game/" + tok2).get_data(as_text=True)
assert 'value="Fred Fox"' not in html2.split('id="subpick"')[0], "a sub must not carry over"
assert html2.index('value="Cal Cox"') < html2.index('value="Al Aces"')

# --- Print sheet --------------------------------------------------------------
html = c.get("/manager/game/%s/print" % tok1).get_data(as_text=True)
assert "Cal Cox" in html and "(sub)" in html and "Aces" in html and "Bolts" in html
assert html.count('class="b"') == 12 and "RUNS BY INNING" in html
assert html.index("Cal Cox") < html.index("Al Aces")

# --- Isolation: another manager, another team --------------------------------
c2 = fresh()
r = login(c2, email="ed@example.com", code="bolt7"); assert r.status_code == 302
# A game between OTHER teams (Cubs) or a made-up id is "not found" for them
cubs_tok = lineups.game_token("BLUE", SEASON["schedule"][3])
for bad in (cubs_tok, "000000000000"):
    assert c2.get("/manager/game/" + bad).status_code == 404
    assert c2.get("/manager/game/%s/print" % bad).status_code == 404
    assert c2.post("/manager/game/" + bad, data={"csrf": "x"}).status_code in (400, 404)
html = c2.get("/manager/team").get_data(as_text=True)
assert "Bolts" in html and "Al Aces" not in html
# Bolts plays that same game too, but sees only THEIR roster and THEIR lineup:
html = c2.get("/manager/game/" + tok1).get_data(as_text=True)
assert 'value="Fred Fox"' in html and 'value="Cal Cox"' not in html.split('id="subpick"')[0]

# --- A changed code signs the manager out ------------------------------------
access[1][4] = "newcode"
lineups._access_cache["rows"] = None
assert c.get("/manager/team").status_code == 302
access[1][4] = "Ace 42"; lineups._access_cache["rows"] = None
assert c.get("/manager/team").status_code == 302                      # old sign-in stays dead
assert login(c).status_code == 302 and c.get("/manager/team").status_code == 200

# --- Sign out and guess limit -------------------------------------------------
assert c.post("/manager/logout").status_code == 302 and c.get("/manager/team").status_code == 302
import manager_portal as mp
mp._misses.clear()
c3 = fresh()
for _ in range(mp._MAX_MISSES): login(c3, code="nope")
r = login(c3, email="al@example.com", code="ace42")                  # even the right code is refused now
assert "Too many tries" in r.get_data(as_text=True)
mp._misses.clear()
print("manager portal: all checks passed")
