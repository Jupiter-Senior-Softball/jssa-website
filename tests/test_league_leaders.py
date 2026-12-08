"""League leaders: only the current season's games count, a hitter needs enough
at-bats to lead in batting average, ties share a place, anyone a manager hid is
never listed (by name, anywhere), the page is dark until switched on (or
previewed with ?leaders=on), numbers can be turned off, and a manager can choose
who is shown. Fake data only."""
import os, sys, datetime
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["SECRET_KEY"] = "test"
import sheets, lineups
import app as appmod
import manager_portal as mp

today = datetime.datetime.now(sheets._EASTERN).date()
d = lambda n: (today - datetime.timedelta(days=n)).strftime("%m/%d/%Y")
def P(*names, mgr=()):
    return [{"name": n, "slug": n, "position": "", "last": n.split(" ", 1)[1], "is_manager": n in mgr} for n in names]
def G(date, home, away, sh, sa):
    return {"division": "RED", "date": date, "dow": "", "time": "9:00 AM", "field": "F1", "home": home, "away": away,
            "score_home": sh, "score_away": sa, "status": "Final", "called_off": False}
g1, g2, g3 = G(d(21), "Aces", "Bolts", "5", "3"), G(d(14), "Bolts", "Comets", "4", "6"), G(d(7), "Comets", "Aces", "2", "2")
SEASON = {"rosters": {"RED": [
    {"team": "Aces",   "manager": "Al Aces", "players": P("Al Aces", "Bob Bat", "Cal Cox", "Dan Dee", mgr=("Al Aces",))},
    {"team": "Bolts",  "manager": "Ed Elm",  "players": P("Ed Elm", "Fred Fox", "Gus Gray", mgr=("Ed Elm",))},
    {"team": "Comets", "manager": "Hal Hay", "players": P("Hal Hay", "Ivan Ivy", "Jo Jay", mgr=("Hal Hay",))}],
    "WHITE": [{"team": "Whites", "manager": "", "players": P("Wes White")}]},
  "schedule": [g1, g2, g3], "results": [], "standings": {"RED": [], "WHITE": [], "BLUE": []},
  "teams": {"RED": [], "WHITE": [], "BLUE": []}}
sheets.league_season = lambda: SEASON
lineups.configured = lambda: True
sheets.player_directory = lambda: {"players": [{"name": "Al Aces", "email": "al@example.com"}, {"name": "Ed Elm", "email": "ed@example.com"}]}

def S(g, team, who, *n, div="RED", key=None):      # ab r h 2b 3b hr rbi bb
    opp = g["away"] if g["home"] == team else g["home"]
    return [key or lineups.game_key(div, g), div, team, g["date"], opp, who] + [str(x) for x in n] + ["t"]
rows = [
 S(g1,"Aces","Al Aces",3,1,2,1,0,0,1,0), S(g1,"Aces","Bob Bat",3,0,3,0,0,1,2,0), S(g1,"Aces","Cal Cox",3,1,1,0,0,0,0,0), S(g1,"Aces","Dan Dee",2,0,0,0,0,0,0,1),
 S(g3,"Aces","Al Aces",3,2,1,0,0,0,0,0), S(g3,"Aces","Bob Bat",3,1,1,0,0,0,0,0), S(g3,"Aces","Cal Cox",3,0,3,0,0,0,0,0), S(g3,"Aces","Dan Dee",1,0,0,0,0,0,0,0),
 S(g1,"Bolts","Ed Elm",3,0,1,0,0,0,0,0), S(g1,"Bolts","Fred Fox",3,1,2,0,0,1,1,0), S(g1,"Bolts","Gus Gray",1,0,1,0,0,0,0,0),
 S(g2,"Bolts","Ed Elm",3,1,2,1,0,0,1,0), S(g2,"Bolts","Fred Fox",3,0,0,0,0,0,0,0),
 S(g2,"Comets","Hal Hay",3,2,2,0,0,0,0,0), S(g2,"Comets","Ivan Ivy",3,0,1,0,0,0,0,0), S(g2,"Comets","Jo Jay",3,1,1,0,0,0,0,0),
 S(g3,"Comets","Hal Hay",3,1,2,0,0,0,2,0), S(g3,"Comets","Ivan Ivy",3,0,0,0,0,0,0,0), S(g3,"Comets","Jo Jay",3,0,0,0,0,0,0,0),
 # an OLD season's game (not on the current schedule) must not count at all
 S(g1,"Aces","Al Aces",20,9,20,0,0,5,9,0, key="RED|01/01/2020|9:00 AM|Aces|Bolts"),
]
hidden_rows = []
lineups._read_stat_rows = lambda: [lineups.STAT_HEADERS] + rows
lineups._read_hidden_rows = lambda: [lineups.HIDDEN_HEADERS] + hidden_rows
def wh(team, new): hidden_rows[:] = [r for r in hidden_rows if not lineups._same_team(r[2], team)] + new
lineups._write_hidden_rows = wh

def fresh(): lineups._leaders_cache["ts"] = 0.0
def cat(L, key): return {c["key"]: c for c in L["RED"]["categories"]}[key]["rows"]
def names(rs): return [(r["rank"], r["name"]) for r in rs]

# --- The numbers --------------------------------------------------------------
fresh(); L = lineups.division_leaders()
R = L["RED"]
assert R["has_data"] and R["games"] == 2, R["games"]                    # 2 games per team; the 2020 game is ignored
assert L["WHITE"]["has_data"] is False and L["BLUE"]["has_data"] is False
# Batting average: Gus is 1-for-1 but needs 3 at-bats (1.5 x 2 games); Cal included (not hidden yet)
avg = cat(L, "avg")
assert (1, "Bob Bat") in names(avg) and "Gus Gray" not in [r["name"] for r in avg]
assert [r["value"] for r in avg][:3] == [".667", ".667", ".667"], avg       # Bob, Cal, Hal tie at the top
assert all(r["rank"] == 1 for r in avg[:3])
assert [r["rank"] for r in avg] == [1, 1, 1, 4, 4, 6][:len(avg)], names(avg)
assert max(r["rank"] for r in avg) <= 5, "ties at the last place stay listed but nothing past 5th does"
hr = cat(L, "hr");  assert names(hr) == [(1, "Bob Bat"), (1, "Fred Fox")], hr   # Al's 5 old-season HR don't count
assert [(r["name"], r["value"]) for r in cat(L, "rbi")][:2] == [("Bob Bat", 2), ("Hal Hay", 2)]
assert names(cat(L, "b2")) == [(1, "Al Aces"), (1, "Ed Elm")]
assert all(r["value"] > 0 for r in cat(L, "h"))                            # nobody with zero is listed
assert cat(L, "avg")[0]["team"] in ("Aces", "Comets")
best = {t["team"]: t for t in R["team_best"]}
assert set(best) == {"Aces", "Bolts", "Comets"} and best["Bolts"]["names"] == ["Ed Elm"] and best["Bolts"]["value"] == ".500"
assert best["Aces"]["names"] == ["Bob Bat", "Cal Cox"], "ties on a team are both named"

# --- Ties can't make a card endless --------------------------------------------
many = [(1, 1, "P%02d" % i, "Aces") for i in range(12)]
rows_, more_ = lineups._rank(many, 5)
assert rows_ == [] and more_ == {"count": 12, "rank": 1}, (rows_, more_)
mix = [(3, 3, "A", "x"), (2, 2, "B", "x")] + [(1, 1, "T%d" % i, "x") for i in range(9)]
rows_, more_ = lineups._rank(mix, 5)
assert [r["name"] for r in rows_] == ["A", "B"] and more_ == {"count": 9, "rank": 3}, (rows_, more_)
rows_, more_ = lineups._rank([(2, 2, "A", "x"), (2, 2, "B", "x"), (1, 1, "C", "x")], 5)
assert len(rows_) == 3 and more_ is None

# --- Hidden players are never listed, anywhere --------------------------------
hidden_rows.append([lineups.HIDDEN_KEY, "RED", "Aces", "Cal Cox", "t"]); fresh()
L = lineups.division_leaders()
every = [r["name"] for c in L["RED"]["categories"] for r in c["rows"]] + [n for t in L["RED"]["team_best"] for n in t["names"]]
assert "Cal Cox" not in every and "Bob Bat" in every
assert {t["team"]: t for t in L["RED"]["team_best"]}["Aces"]["names"] == ["Bob Bat"]
assert lineups.hidden_names() == {"cal cox"} and lineups.hidden_names("Aces") == {"cal cox"} and lineups.hidden_names("Bolts") == set()

# --- The page: dark by default, preview, switch, numbers ------------------------
c = appmod.app.test_client()
r = c.get("/league/leaders");              assert r.status_code == 302 and r.headers["Location"] == "/"
assert "League Leaders" not in c.get("/league/standings").get_data(as_text=True).split("</header>")[1].split("<main")[0]
html = c.get("/league/leaders?leaders=on").get_data(as_text=True)
assert "Division leaders" in html and "Top hitter on each team" in html and "Bob Bat" in html and "Cal Cox" not in html
assert ".667" in html and "Unofficial" in html and "1.5 at-bats per team game" in html
assert 'data-div="WHITE"' in html and "No game stats have been reported" in html
assert "/league/leaders" in c.get("/league/standings?leaders=on").get_data(as_text=True)      # menu link when on
sheets.leaders_page_on = lambda: True
assert c.get("/league/leaders").status_code == 200
assert c.get("/league/leaders?leaders=off").status_code == 302
sheets.leaders_show_numbers = lambda: False
html = c.get("/league/leaders").get_data(as_text=True)
assert "Bob Bat" in html and ".667" not in html and 'class="val"' not in html, "names only when numbers are off"
sheets.leaders_show_numbers = lambda: True

# --- A manager chooses who is shown --------------------------------------------
mp._misses.clear()
mc = appmod.app.test_client()
assert mc.post("/manager/stats/privacy", data={}).status_code == 302            # signed-in only
assert mc.post("/manager", data={"last_name": "Aces", "team": "RED|Aces", "email": "al@example.com"}).status_code == 302
page = mc.get("/manager/stats").get_data(as_text=True)
assert "Who shows on the League Leaders page?" in page
assert 'value="Cal Cox"' in page and 'value="Cal Cox" checked' not in page and 'value="Bob Bat" checked' in page
tok = page.split('name="csrf" value="')[1].split('"')[0]
assert mc.post("/manager/stats/privacy", data={"show": ["Al Aces"]}).status_code == 400          # no token
r = mc.post("/manager/stats/privacy", data={"csrf": tok, "show": ["Al Aces", "Dan Dee", "Fred Fox"]})   # Fred isn't Aces: ignored
assert r.status_code == 302 and r.headers["Location"].endswith("privacy=ok")
assert sorted(x[3] for x in hidden_rows if x[2] == "Aces") == ["Bob Bat", "Cal Cox"], hidden_rows
assert all(x[0] == "hidden" for x in hidden_rows)
html = c.get("/league/leaders").get_data(as_text=True)                          # cache was reset by the save
assert "Bob Bat" not in html and "Al Aces" in html
assert "Saved" in mc.get("/manager/stats?privacy=ok").get_data(as_text=True)
# Bolts' manager can't change Aces' choices
mp._misses.clear()
bc = appmod.app.test_client(); assert bc.post("/manager", data={"last_name": "Elm", "team": "RED|Bolts", "email": "ed@example.com"}).status_code == 302
btok = bc.get("/manager/stats").get_data(as_text=True).split('name="csrf" value="')[1].split('"')[0]
bc.post("/manager/stats/privacy", data={"csrf": btok, "show": ["Ed Elm", "Fred Fox", "Gus Gray"]})
assert sorted(x[3] for x in hidden_rows if x[2] == "Aces") == ["Bob Bat", "Cal Cox"] and not [x for x in hidden_rows if x[2] == "Bolts"]
# And the team's own page still shows hidden players' numbers
assert "Bob Bat" in mc.get("/manager/stats").get_data(as_text=True)
print("league leaders: all checks passed")
