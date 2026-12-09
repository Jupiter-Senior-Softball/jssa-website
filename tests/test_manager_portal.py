"""Manager portal: sign-in needs the last name + team of the player marked manager (X in the Manager column), a manager sees only their own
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

def P(*names, mgr=()):
    return [{"name": n, "slug": n.lower().replace(" ", "-"), "position": "",
             "last": n.split(" ", 1)[1],
             "is_manager": n in mgr} for n in names]
SEASON = {
    "rosters": {"RED": [
        {"team": "Aces", "manager": "Al Aces", "players": P("Al Aces", "Bob Bat", "Cal Cox", "Dan Dee", mgr=("Al Aces",))},
        {"team": "Bolts", "manager": "Ed Elm", "players": P("Ed Elm", "Fred Fox", "Gus Gray", mgr=("Ed Elm",))},
    ], "BLUE": [{"team": "Cubs", "manager": "", "players": P("Hal Hay", "Ivan Ivy")},          # nobody marked manager
             {"team": "Comets", "manager": "Gary De Luca", "players": P("Gary De Luca", "Jo Jay", mgr=("Gary De Luca",))}]},
    "schedule": [
        {"division": "RED", "date": D1, "dow": "", "time": "9:00 AM", "field": "JCP - Field 1", "home": "Aces", "away": "Bolts", "score_home": "", "score_away": "", "status": "Scheduled", "called_off": False},
        {"division": "RED", "date": D2, "dow": "", "time": "10:30 AM", "field": "JCP - Field 2", "home": "Bolts", "away": "Aces", "score_home": "", "score_away": "", "status": "Scheduled", "called_off": False},
        {"division": "RED", "date": DPAST, "dow": "", "time": "9:00 AM", "field": "JCP - Field 1", "home": "Aces", "away": "Bolts", "score_home": "5", "score_away": "3", "status": "Final", "called_off": False},
        {"division": "BLUE", "date": D1, "dow": "", "time": "9:00 AM", "field": "JCP - Field 3", "home": "Cubs", "away": "Cubs2", "score_home": "", "score_away": "", "status": "Scheduled", "called_off": False},
    ],
}
sheets.league_season = lambda: SEASON
lineups.configured = lambda: True

# The master JSSA Players tab: each manager's email address on file
sheets.player_directory = lambda: {"players": [
    {"name": "Al Aces", "email": "al@example.com"}, {"name": "Ed Elm", "email": "ED@Example.com"},
    {"name": "Gary De Luca", "email": "gary@example.com, gary.work@example.com"},
    {"name": "Hal Hay", "email": "hal@example.com"}, {"name": "Bob Bat", "email": "bob@example.com"}]}
EMAIL = {"Aces": "al@example.com", "Elm": "ed@example.com", "de luca": "gary@example.com", "DeLuca": "gary@example.com", "Bat": "bob@example.com"}

store = []
lineups._read_lineup_rows = lambda: [lineups.LINEUP_HEADERS] + store
def fake_write(key, team, rows):
    store[:] = [r for r in store if not (r[0] == key and lineups._same_team(r[2], team))] + rows
lineups._write_lineup_rows = fake_write

def fresh():
    return appmod.app.test_client()

def login(c, last="Aces", team="RED|Aces", email=None):
    if email is None:
        email = EMAIL.get(last.strip(), EMAIL.get(last.strip().lower(), "al@example.com"))
    return c.post("/manager", data={"last_name": last, "team": team, "email": email})

# --- Sign-in: last name + team must match the player marked as manager -------
c = fresh()
page = c.get("/manager").get_data(as_text=True)
assert 'name="last_name"' in page and 'name="team"' in page
assert "Aces (RED)" in page and "Bolts (RED)" in page and "Comets (BLUE)" in page
assert "Cubs" not in page, "a team with no manager marked can't sign in, so isn't offered"
assert c.get("/manager/team").status_code == 302                       # not signed in
for bad in (dict(last="Elm"),                       # right name, wrong team
            dict(last="Bat"),                       # on the team but NOT the manager
            dict(last="Nobody"),
            dict(last=""),                          # blank name
            dict(last="Hay", team="BLUE|Cubs"),     # team with no manager marked
            dict(last="Aces", team=""),             # no team picked
            dict(last="Aces", team="RED|Nope")):
    r = login(c, **bad)
    assert r.status_code == 200 and "match those details" in r.get_data(as_text=True), bad
    assert c.get("/manager/team").status_code == 302, bad
# Capitals and spaces don't matter; a two-word last name works with or without the space
r = login(c, last="  aCES "); assert r.status_code == 302 and r.headers["Location"].endswith("/manager/team")
c4 = fresh()
assert login(c4, last="de luca", team="BLUE|Comets").status_code == 302
assert fresh().post("/manager", data={"last_name": "DeLuca", "team": "BLUE|Comets", "email": "Gary.Work@example.com"}).status_code == 302
assert "Comets" in c4.get("/manager/team").get_data(as_text=True)

# --- Second check: the email must be the one on file for THAT manager -----------
import manager_portal as mp
mp._misses.clear()
for bad_email in ("ed@example.com",              # another manager's address (the exact hole this closes)
                  "wrong@example.com", "", "al@example.org", "al@example"):
    cx = fresh()
    r = login(cx, last="Aces", email=bad_email)
    assert r.status_code == 200 and "match those details" in r.get_data(as_text=True), bad_email
    assert cx.get("/manager/team").status_code == 302, bad_email
    mp._misses.clear()
# Right email but wrong team / not the manager
assert login(fresh(), last="Aces", team="RED|Bolts", email="al@example.com").status_code == 200
assert login(fresh(), last="Bat", email="bob@example.com").status_code == 200  # Bob is on the team but not marked manager
# Capitals and spaces in the email don't matter; a second address in the cell works
assert login(fresh(), last="Aces", email="  AL@Example.com ").status_code == 302
assert login(fresh(), last="Elm", team="RED|Bolts", email="ed@example.com").status_code == 302   # on file as ED@Example.com
assert login(fresh(), last="de luca", team="BLUE|Comets", email="gary.work@example.com").status_code == 302
# Nobody's email is ever shown back on the page
assert "al@example.com" not in c.get("/manager/team").get_data(as_text=True)      # (c is signed in as Aces)
# A manager with no email on file can't get in (fails closed), and neither can a blank guess
saved_dir = sheets.player_directory
sheets.player_directory = lambda: {"players": []}
assert login(fresh(), last="Aces", email="al@example.com").status_code == 200
assert login(fresh(), last="Aces", email="").status_code == 200
# ...unless the board switches the check OFF (the fallback): then last name + team is enough again
sheets.manager_email_check_on = lambda: False
assert login(fresh(), last="Aces", email="").status_code == 302
sheets.manager_email_check_on = lambda: True
sheets.player_directory = saved_dir
# An email change on the sheet signs an already-signed-in manager out
cc = fresh(); assert login(cc).status_code == 302 and cc.get("/manager/team").status_code == 200
sheets.player_directory = lambda: {"players": [{"name": "Al Aces", "email": "new@example.com"}]}
assert cc.get("/manager/team").status_code == 302
sheets.player_directory = saved_dir
mp._misses.clear()

import manager_portal as mp
mp._misses.clear()          # the wrong guesses above used up this test address's tries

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
assert all(code in html for code in ("LCF", "RCF", "MF", "SS")) and "Position…" in html and (chr(34)+"EH"+chr(34)) not in html and "Extra hitter" not in html and "Midfielder" in html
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

# Home page now shows it saved; two players at the same position (SS twice) saves fine, with no warning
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
r = login(c2, last="Elm", team="RED|Bolts"); assert r.status_code == 302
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

# --- Taking the X off the manager signs them out ----------------------------
mp._misses.clear()
aces_roster = SEASON["rosters"]["RED"][0]["players"]
aces_roster[0]["is_manager"] = False
assert c.get("/manager/team").status_code == 302
assert login(c).status_code == 200                                    # and can't sign back in
aces_roster[0]["is_manager"] = True
assert login(c).status_code == 302 and c.get("/manager/team").status_code == 200
# A different person with the X (a co-manager) also gets in, to that team only
aces_roster[1]["is_manager"] = True                                   # Bob Bat now also manager
assert login(fresh(), last="Bat").status_code == 302
aces_roster[1]["is_manager"] = False

# --- Sign out and guess limit -------------------------------------------------
assert c.post("/manager/logout").status_code == 302 and c.get("/manager/team").status_code == 302
mp._misses.clear()
c3 = fresh()
for _ in range(mp._MAX_MISSES): login(c3, last="nope")
r = login(c3)                                                         # even a right answer is refused now
assert "Too many tries" in r.get_data(as_text=True)
mp._misses.clear()
print("manager portal: all checks passed")
