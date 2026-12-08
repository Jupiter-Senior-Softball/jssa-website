"""Private player links: a manager creates one unguessable link per roster
player, a player sees ONLY their own stats through it (no sign-in), the page is
kept out of search engines, a manager can replace one link (the old one stops
working), and no manager can touch another team's links. Fake data only."""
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
def G(date, home, away):
    return {"division": "RED", "date": date, "dow": "", "time": "9:00 AM", "field": "F1", "home": home, "away": away,
            "score_home": "5", "score_away": "3", "status": "Final", "called_off": False}
g1, g2 = G(d(14), "Aces", "Bolts"), G(d(7), "Bolts", "Aces")
SEASON = {"rosters": {"RED": [
    {"team": "Aces",  "manager": "Al Aces", "players": P("Al Aces", "Bob Bat", "Cal Cox", mgr=("Al Aces",))},
    {"team": "Bolts", "manager": "Ed Elm",  "players": P("Ed Elm", "Fred Fox", mgr=("Ed Elm",))}]},
  "schedule": [g1, g2], "results": [], "standings": {"RED": [], "WHITE": [], "BLUE": []}, "teams": {"RED": [], "WHITE": [], "BLUE": []}}
sheets.league_season = lambda: SEASON
lineups.configured = lambda: True
sheets.player_directory = lambda: {"players": [{"name": "Al Aces", "email": "al@example.com"}, {"name": "Ed Elm", "email": "ed@example.com"}]}

def S(g, team, who, *n, key=None):
    opp = g["away"] if g["home"] == team else g["home"]
    return [key or lineups.game_key("RED", g), "RED", team, g["date"], opp, who] + [str(x) for x in n] + ["t"]
stat_rows = [
    S(g1, "Aces", "Bob Bat", 4, 2, 3, 1, 0, 1, 3, 0), S(g2, "Aces", "Bob Bat", 3, 0, 1, 0, 0, 0, 0, 1),
    S(g1, "Aces", "Al Aces", 3, 1, 1, 0, 0, 0, 0, 0), S(g1, "Bolts", "Fred Fox", 3, 0, 0, 0, 0, 0, 0, 0),
    S(g1, "Aces", "Bob Bat", 30, 9, 30, 0, 0, 9, 9, 0, key="RED|01/01/2020|9:00 AM|Aces|Bolts"),     # an old season
]
lineups._read_stat_rows = lambda: [lineups.STAT_HEADERS] + stat_rows
links = []
lineups._read_link_rows = lambda: [lineups.LINK_HEADERS] + links
lineups._append_link_rows = lambda rows: links.extend([[str(c) for c in r] for r in rows])
def rep(key, team, rows): links[:] = [r for r in links if not (r[0] == key and lineups._same_team(r[2], team))] + [[str(c) for c in r] for r in rows]
lineups._replace_link_rows = rep
def fresh_cache(): lineups._links_cache["ts"] = 0.0

mp._misses.clear()
c = appmod.app.test_client()
assert c.post("/manager/stats/links/create", data={}).status_code == 302          # signed-in only
assert c.post("/manager", data={"last_name": "Aces", "team": "RED|Aces", "email": "al@example.com"}).status_code == 302
page = c.get("/manager/stats").get_data(as_text=True)
assert "Private links for your players" in page and "Create private links" in page and "/my-stats/" not in page
tok = page.split('name="csrf" value="')[1].split('"')[0]
assert c.post("/manager/stats/links/create", data={}).status_code == 400            # no CSRF token

# --- Create: one link for each roster player, and only theirs -------------------
r = c.post("/manager/stats/links/create", data={"csrf": tok})
assert r.status_code == 302 and "links=made3" in r.headers["Location"]
assert [x[3] for x in links] == ["Al Aces", "Bob Bat", "Cal Cox"] and all(x[2] == "Aces" for x in links)
toks = [x[4] for x in links]
assert len(set(toks)) == 3 and all(len(t) >= 16 for t in toks), "long, random and all different"
fresh_cache()
page = c.get("/manager/stats?links=made3").get_data(as_text=True)
for t in toks: assert "/my-stats/" + t in page
assert "Links are ready" in page and "Copy link" in page and "Make a new link" in page
# A second Create changes nothing that already exists
c.post("/manager/stats/links/create", data={"csrf": tok}); assert [x[4] for x in links] == toks

# --- A player opens their own link (no sign-in) ----------------------------------
pc = appmod.app.test_client()
bob_tok = links[1][4]
r = pc.get("/my-stats/" + bob_tok)
html = r.get_data(as_text=True)
assert r.status_code == 200 and "Bob Bat" in html and "Aces" in html
assert "noindex" in r.headers["X-Robots-Tag"] and r.headers["Cache-Control"] == "no-store"
assert ".571" in html                                        # 4 hits in 7 at-bats (the 2020 game is ignored)
assert "Al Aces" not in html and "Fred Fox" not in html and "Cal Cox" not in html, "only their own numbers"
assert html.index(d(7)) < html.index(d(14)), "newest game first"
assert "2 games" in html and "Season" in html
# A player with no stats yet gets a friendly note, not an error
r = pc.get("/my-stats/" + links[2][4]); assert r.status_code == 200 and "No stats have been entered for you yet" in r.get_data(as_text=True)
# Bad / made-up / malformed links are just 'not found'
for bad in ("nope1234", "x" * 22, "../etc/passwd", "a", bob_tok[:-1] + ("A" if bob_tok[-1] != "A" else "B")):
    assert pc.get("/my-stats/" + bad).status_code == 404, bad
assert pc.get("/my-stats/").status_code == 404

# --- Replace one link --------------------------------------------------------------
r = c.post("/manager/stats/links/reset", data={"csrf": tok, "player": "Bob Bat"})
assert r.status_code == 302 and "links=reset" in r.headers["Location"]
fresh_cache()
new_tok = [x[4] for x in links if x[3] == "Bob Bat"][0]
assert new_tok != bob_tok and len(links) == 3 and [x[4] for x in links if x[3] != "Bob Bat"] == [toks[0], toks[2]]
assert pc.get("/my-stats/" + bob_tok).status_code == 404, "old link stops working at once"
assert pc.get("/my-stats/" + new_tok).status_code == 200
assert pc.get("/my-stats/" + toks[0]).status_code == 200                   # everyone else's link untouched
assert c.post("/manager/stats/links/reset", data={"player": "Bob Bat"}).status_code == 400      # no token
r = c.post("/manager/stats/links/reset", data={"csrf": tok, "player": "Fred Fox"})              # not on Aces
assert "links=failed" in r.headers["Location"] and len(links) == 3

# --- Another team's manager can't see or change Aces' links ----------------------------
mp._misses.clear()
bc = appmod.app.test_client()
assert bc.post("/manager", data={"last_name": "Elm", "team": "RED|Bolts", "email": "ed@example.com"}).status_code == 302
bpage = bc.get("/manager/stats").get_data(as_text=True)
assert "/my-stats/" not in bpage and new_tok not in bpage and toks[0] not in bpage
btok = bpage.split('name="csrf" value="')[1].split('"')[0]
bc.post("/manager/stats/links/reset", data={"csrf": btok, "player": "Al Aces"})            # Al isn't on Bolts
assert [x[4] for x in links if x[3] == "Al Aces"] == [toks[0]]
bc.post("/manager/stats/links/create", data={"csrf": btok})
assert sorted(x[3] for x in links if x[2] == "Bolts") == ["Ed Elm", "Fred Fox"] and len(links) == 5
print("player links: all checks passed")
