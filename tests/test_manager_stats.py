"""Manager portal, after the game: stats are entered from the score sheet, bad
numbers are refused, good ones are saved one row per player, a played game can
still have stats entered, runs that don't match the final score only warn, and
the team's season totals add the saved games up. Fake data only."""
import os, sys, datetime
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["SECRET_KEY"] = "test"
import sheets, lineups
import app as appmod
import manager_portal as mp

today = datetime.datetime.now(sheets._EASTERN).date()
fmt = lambda d: d.strftime("%m/%d/%Y")
TOMORROW, LAST, OLDER = fmt(today + datetime.timedelta(days=1)), fmt(today - datetime.timedelta(days=4)), fmt(today - datetime.timedelta(days=11))

def P(*names, mgr=()):
    return [{"name": n, "slug": n, "position": "", "last": n.split(" ", 1)[1], "is_manager": n in mgr} for n in names]
def G(date, home, away, sh="", sa="", div="RED"):
    return {"division": div, "date": date, "dow": "", "time": "9:00 AM", "field": "JCP - Field 1", "home": home,
            "away": away, "score_home": sh, "score_away": sa, "status": "Final" if sh != "" else "Scheduled", "called_off": False}
SEASON = {"rosters": {"RED": [
    {"team": "Aces", "manager": "Al Aces", "players": P("Al Aces", "Bob Bat", "Cal Cox", "Dan Dee", mgr=("Al Aces",))},
    {"team": "Bolts", "manager": "Ed Elm", "players": P("Ed Elm", "Fred Fox", mgr=("Ed Elm",))}]},
  "schedule": [G(TOMORROW, "Aces", "Bolts"),                 # tomorrow's game
               G(LAST, "Aces", "Bolts", "5", "3"),           # played, final 5-3 (Aces at home)
               G(OLDER, "Bolts", "Aces", "2", "2"),          # played, lineup never saved
               G(TOMORROW, "Cubs", "Cubs2", div="BLUE")]}
sheets.league_season = lambda: SEASON
lineups.configured = lambda: True
sheets.player_directory = lambda: {"players": [{"name": "Al Aces", "email": "al@example.com"}, {"name": "Ed Elm", "email": "ed@example.com"}]}

lstore, sstore = [], []
lineups._read_lineup_rows = lambda: [lineups.LINEUP_HEADERS] + lstore
lineups._read_stat_rows = lambda: [lineups.STAT_HEADERS] + sstore
def wl(key, team, rows): lstore[:] = [r for r in lstore if not (r[0] == key and lineups._same_team(r[2], team))] + rows
def ws(key, team, rows):   # a real sheet hands every cell back as text
    sstore[:] = [r for r in sstore if not (r[0] == key and lineups._same_team(r[2], team))] + [[str(c) for c in r] for r in rows]
lineups._write_lineup_rows, lineups._write_stat_rows = wl, ws

c = appmod.app.test_client()
mp._misses.clear()
assert c.get("/manager/stats").status_code == 302                      # signed-in only
assert c.post("/manager", data={"last_name": "Aces", "team": "RED|Aces", "email": "al@example.com"}).status_code == 302
toks = {g["date"] + g["opponent"]: g["token"] for g in lineups.team_games("RED", "Aces")}
tom = lineups.team_games("RED", "Aces")[0]["token"]
earlier = lineups.team_games("RED", "Aces", earlier=True)
assert [g["date"] for g in earlier] == [LAST, OLDER], "most recent earlier game first"
last_tok, older_tok = earlier[0]["token"], earlier[1]["token"]
assert lineups.find_game("RED", "Aces", last_tok) is not None           # played games can still be found

def csrf(url):
    return c.get(url).get_data(as_text=True).split('name="csrf" value="')[1].split('"')[0]
def save_lineup(tok, names):
    t = csrf("/manager/game/" + tok)
    r = c.post("/manager/game/" + tok, data={"csrf": t, "name": names, "pos": ["P", "C", "1B", "SS"][:len(names)], "status": ["IN"] * len(names)})
    assert r.status_code == 302, r.get_data(as_text=True)[:300]

# No lineup yet -> the stats page sends them to set one first
assert c.get("/manager/game/%s/stats" % tom).headers["Location"].endswith("/manager/game/" + tom)

save_lineup(tom, ["Cal Cox", "Al Aces", "Bob Bat", "Dan Dee"])
save_lineup(last_tok, ["Al Aces", "Bob Bat", "Cal Cox", "Dan Dee"])

# Home page: tomorrow's game offers stats; the played game with a lineup is listed under Earlier games; the one without is not
home = c.get("/manager/team").get_data(as_text=True)
assert "Enter game stats" in home and "Earlier games" in home and "Stats not entered yet" in home
assert home.count('class="game done"') == 2, "every played game is listed, with or without a lineup"
assert "No lineup was set for this game" in home and "Set lineup, then enter stats" in home, "a game played without a lineup can still get one afterwards"
assert home.count("Change lineup") >= 1
assert "Final 5–3" in home or "Final 5-3" in home
assert "Change lineup" in home.split("Earlier games")[1], "played games can still have the lineup corrected (a late arrival)"
assert "See my team" in home

# The form: batting order, 8 boxes each, zeros
url = "/manager/game/%s/stats" % last_tok
html = c.get(url).get_data(as_text=True)
assert html.index('value="Al Aces"') < html.index('value="Bob Bat"') < html.index('value="Dan Dee"')
assert html.count('data-k="ab"') == 4 and all('name="%s"' % k in html for k in ("ab", "r", "h", "b2", "b3", "hr", "rbi", "bb"))
t = csrf(url)
def post(rows, tok=t, u=url):
    d = {"csrf": tok, "name": [r[0] for r in rows]}
    for i, k in enumerate(("ab", "r", "h", "b2", "b3", "hr", "rbi", "bb")):
        d[k] = [r[1][i] for r in rows]
    return c.post(u, data=d)
good = [("Al Aces",  ["3", "1", "2", "1", "0", "0", "1", "1"]),
        ("Bob Bat",  ["4", "2", "3", "0", "0", "1", "3", "0"]),
        ("Cal Cox",  ["3", "1", "1", "0", "0", "0", "0", "1"]),
        ("Dan Dee",  ["",  "",  "",  "",  "",  "",  "",  ""])]            # blanks count as zero

# Refusals: nothing is written
for rows, why in [
    ([("Al Aces", ["2", "0", "3", "0", "0", "0", "0", "0"])],               "hits (3) can't be more than at-bats (2)"),
    ([("Al Aces", ["4", "0", "2", "1", "1", "1", "0", "0"])],               "doubles + triples + home runs"),
    ([("Al Aces", ["x", "0", "0", "0", "0", "0", "0", "0"])],               "must be a whole number"),
    ([("Al Aces", ["-1", "0", "0", "0", "0", "0", "0", "0"])],              "must be a whole number"),
    ([("Al Aces", ["100", "0", "0", "0", "0", "0", "0", "0"])],             "from 0 to 99"),
    ([("Zed Nobody", ["1", "0", "0", "0", "0", "0", "0", "0"])],            "isn&#39;t in this game&#39;s lineup" if False else "in this game"),
]:
    r = post(rows)
    assert r.status_code == 200 and why in r.get_data(as_text=True).replace("&#39;", "'"), (why, r.get_data(as_text=True)[:200])
    assert sstore == [], why
assert post(good, tok="bad").status_code == 400                         # no CSRF token

# A good save: one row per player in batting order, columns in the sheet's order
r = post(good)
page = r.get_data(as_text=True)
assert r.status_code == 200 and "Stats saved" in page
assert [row[5] for row in sstore] == ["Al Aces", "Bob Bat", "Cal Cox", "Dan Dee"]
assert sstore[1][:3] == [lineups.game_key("RED", earlier[0]), "RED", "Aces"]
assert dict(zip(lineups.STAT_HEADERS, sstore[1]))["AB"] == "4" and dict(zip(lineups.STAT_HEADERS, sstore[1]))["HR"] == "1"
assert [int(x) for x in sstore[3][6:14]] == [0] * 8
# Runs add to 4 but the website says Aces scored 5: a warning, still saved
assert "add up to 4" in page and "shows 5" in page and len(sstore) == 4

# Re-opening shows what was saved; editing replaces, never duplicates
assert 'value="4"' in c.get(url).get_data(as_text=True)
good[2] = ("Cal Cox", ["3", "2", "1", "0", "0", "0", "0", "1"])         # now runs = 5
r = post(good, tok=csrf(url))
assert "add up to" not in r.get_data(as_text=True) and len(sstore) == 4 and sstore[2][7] == "2"

# Tomorrow's game works too (the stats form can be tried before the game)
r = post([("Cal Cox", ["2", "1", "1", "0", "0", "0", "1", "0"]), ("Al Aces", ["2", "0", "0", "0", "0", "0", "0", "1"])],
         tok=csrf("/manager/game/%s/stats" % tom), u="/manager/game/%s/stats" % tom)
assert r.status_code == 200 and "Stats saved" in r.get_data(as_text=True)
assert sum(1 for x in sstore if x[0].endswith("Aces|Bolts") and x[3] == TOMORROW) == 4      # missing players saved as zeros
home = c.get("/manager/team").get_data(as_text=True)
assert "Stats saved · 4 players" in home and "Edit game stats" in home

# Not someone else's game
cubs = lineups.game_token("BLUE", SEASON["schedule"][3])
assert c.get("/manager/game/%s/stats" % cubs).status_code == 404
assert c.get("/manager/game/000000000000/stats").status_code == 404

# --- Team totals ---------------------------------------------------------------
rows, tot = lineups.team_totals("Aces")
by = {r["name"]: r for r in rows}
assert by["Bob Bat"]["avg"] == ".750" and by["Bob Bat"]["ab"] == 4 and by["Bob Bat"]["g"] == 2 and by["Bob Bat"]["rbi"] == 3
assert by["Al Aces"]["g"] == 2 and by["Al Aces"]["ab"] == 5 and by["Al Aces"]["h"] == 2 and by["Al Aces"]["avg"] == ".400"
assert by["Dan Dee"]["avg"] == "—"
assert rows[0]["name"] == "Bob Bat" and rows[-1]["name"] == "Dan Dee"       # best average first, no at-bats last
assert tot["g"] == 2 and tot["ab"] == sum(r["ab"] for r in rows) and tot["h"] == sum(r["h"] for r in rows)
assert lineups._avg(4, 4) == "1.000" and lineups._avg(1, 3) == ".333" and lineups._avg(0, 5) == ".000"
html = c.get("/manager/stats").get_data(as_text=True)
assert "Bob Bat" in html and ".750" in html and "Unofficial" in html
# Another team's numbers never show up here
sstore.append(["x|Bolts", "RED", "Bolts", LAST, "Aces", "Fred Fox", "9", "9", "9", "0", "0", "0", "9", "0", "t"])
assert "Fred Fox" not in c.get("/manager/stats").get_data(as_text=True)
print("manager stats: all checks passed")
