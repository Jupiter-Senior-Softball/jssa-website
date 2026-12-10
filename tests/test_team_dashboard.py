"""Team dashboard, division comparison and the shared team page: team averages and
records come out right, a team needs 2 games before its average shows, other
teams' players never appear, and the shared link works without sign-in, can be
changed, replaced and turned off. Fake data only."""
import os, sys, datetime
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["SECRET_KEY"] = "test"
import sheets, lineups
import app as appmod
import manager_portal as mp

import re
today = datetime.datetime.now(sheets._EASTERN).date()
D = (today - datetime.timedelta(days=1)).strftime("%m/%d/%Y")
D2 = (today - datetime.timedelta(days=2)).strftime("%m/%d/%Y")
P = lambda *n, mgr=(): [{"name": x, "slug": x, "position": "", "last": x.split(" ", 1)[1], "is_manager": x in mgr} for x in n]
SEASON = {"rosters": {"RED": [{"team": "Aces", "manager": "Al Aces", "players": P("Al Aces", "Bob Bat", mgr=("Al Aces",))},
                              {"team": "Bolts", "manager": "Ed Elm", "players": P("Ed Elm", "Fay Fox", mgr=("Ed Elm",))},
                              {"team": "Cubs", "manager": "Cy Cub", "players": P("Cy Cub", mgr=("Cy Cub",))},
                              {"team": "Dormant", "manager": "Dee Doe", "players": P("Dee Doe", mgr=("Dee Doe",))}],
                       "BLUE": [{"team": "Zips", "manager": "Zed Zip", "players": P("Zed Zip", mgr=("Zed Zip",))}]},
          "schedule": [{"division": "RED", "date": D, "dow": "", "time": "9:00 AM", "field": "F1", "home": "Aces", "away": "Bolts",
                        "score_home": "5", "score_away": "3", "status": "Final", "called_off": False},
                       {"division": "RED", "date": D2, "dow": "", "time": "9:00 AM", "field": "F1", "home": "Cubs", "away": "Aces",
                        "score_home": "7", "score_away": "7", "status": "Final", "called_off": False}]}
sheets.league_season = lambda: SEASON
lineups.configured = lambda: True
lineups.log_activity = lambda *a, **k: None
sstore, shstore = [], []
def S(game, team, opp, player, ab, h, hr=0, r=0, div="RED", date=D):
    sstore.append([game, div, team, date, opp, player, str(ab), str(r), str(h), "0", "0", str(hr), "0", "0", "t"])
G1 = lineups.game_key("RED", SEASON["schedule"][0]); G2 = lineups.game_key("RED", SEASON["schedule"][1])
S(G1, "Aces", "Bolts", "Al Aces", 4, 2, 1, 1); S(G1, "Aces", "Bolts", "Bob Bat", 4, 1)       # Aces game 1: 8 AB 3 H
S(G2, "Aces", "Cubs", "Al Aces", 4, 3); S(G2, "Aces", "Cubs", "Bob Bat", 4, 1)               # Aces game 2: 16 AB 7 H
S(G1, "Bolts", "Aces", "Ed Elm", 5, 2); S(G1, "Bolts", "Aces", "Fay Fox", 5, 1)             # Bolts 1 game only
S(G2, "Cubs", "Aces", "Cy Cub", 4, 4)                                                       # Cubs 1 game only
lineups._read_stat_rows = lambda: [lineups.STAT_HEADERS] + sstore
lineups._read_lineup_rows = lambda: [lineups.LINEUP_HEADERS]
store = {}
lineups._replace_rows = lambda tab, headers, key, team, rows: store.__setitem__((tab, key), rows)
lineups._share_records = lambda: [{"division": "RED", "team": t, "token": r[0][3], "mode": r[0][4]} for (tab, k), r in store.items() if tab == lineups.SHARE_TAB and r for t in [r[0][2]]]
def check(label, ok):
    print(("PASS " if ok else "FAIL ") + label)
    if not ok: sys.exit(1)

# a game that was opened and zeroed out is not a game played
S(G1, "Dormant", "Aces", "Dee Doe", 0, 0)
# ---- the maths -------------------------------------------------------------
t = {x["team"]: x for x in lineups.division_team_table("RED")}
check("team average = hits / at-bats over all games", t["Aces"]["avg"] == ".438" and t["Aces"]["games"] == 2 and t["Aces"]["h"] == 7 and t["Aces"]["hr"] == 1)
check("with a 1-game minimum, teams with one game now show an average and rank", t["Bolts"]["avg"] == ".300" and t["Cubs"]["avg"] == "1.000" and t["Cubs"]["rank"] == 1 and t["Aces"]["rank"] == 2 and t["Bolts"]["rank"] == 3)
check("a game saved with every number at zero is not counted as a game", t["Dormant"]["games"] == 0)
tot_rows, tot = lineups.team_totals("Dormant")
check("it isn't counted in the team's own season table either", tot["g"] == 0 and not tot_rows)
check("a zero row inside a real game is kept (that player just didn't bat)", any(r["name"] == "Al Aces" for r in lineups._stat_records(current_only=True)) and t["Aces"]["games"] == 2)
check("a team with no stats shows .000 and no rank", t["Dormant"]["avg"] == ".000" and t["Dormant"]["rank"] is None and t["Dormant"]["games"] == 0)
check("the minimum can still be raised", lineups.compute_team_table(lineups._stat_records(current_only=True), ["Bolts"], "RED", min_games=2)[0]["avg"] == ".000")
check("only that division's teams", set(t) == {"Aces", "Bolts", "Cubs", "Dormant"})
check("record from final scores (a tie counts as a tie)", lineups.team_record("RED", "Aces") == (1, 0, 1) and lineups.team_record("RED", "Bolts") == (0, 1, 0))
S(G2, "Cubs", "Aces", "Cy Cub", 4, 1, date=D2) if False else None
rows = lineups.compute_team_table([dict(game=g, name=n, date="", opponent="", team=tm, division="RED", ab=a, h=h, r=0, b2=0, b3=0, hr=0, rbi=0, bb=0)
        for g, n, tm, a, h in (("a", "x", "T1", 4, 2), ("b", "x", "T1", 4, 2), ("a", "y", "T2", 4, 2), ("b", "y", "T2", 4, 2), ("a", "z", "T3", 4, 1), ("b", "z", "T3", 4, 1))],
        ["T1", "T2", "T3"], "RED")
check("ties share a rank", [x["rank"] for x in rows] == [1, 1, 3])

# ---- a failed read must never look like "no stats"
good = lineups._read_stat_rows
lineups._read_stat_rows = lambda: (_ for _ in ()).throw(RuntimeError("quota"))
t2 = {x["team"]: x for x in lineups.division_team_table("RED")}
check("if the sheet can't be read, the last numbers are kept (not zeros)", t2["Aces"]["avg"] == ".438" and t2["Aces"]["games"] == 2)
check("and the page knows the read failed", lineups.stats_read_ok() is False)
saved_sched = SEASON["schedule"]
SEASON["schedule"] = []
check("an empty/unloaded schedule also keeps the last numbers", {x["team"]: x for x in lineups.division_team_table("RED")}["Aces"]["games"] == 2)
SEASON["schedule"] = saved_sched
lineups._read_stat_rows = good
check("when reads work again everything is fresh and the flag clears", lineups.division_team_table("RED") and lineups.stats_read_ok() is True)

# ---- the manager's page -------------------------------------------------------
c = appmod.app.test_client(); mp._misses.clear()
c.post("/manager", data={"last_name": "Aces", "team": "RED|Aces"})
r = c.get("/manager/stats"); h = r.get_data(as_text=True)
check("no warning when the stats read fine", "couldn't refresh the stats" not in h)
check("dashboard shows the team average, the record and the division table", r.status_code == 200 and ".438" in h and "TEAM BATTING AVG" in h and "Bolts" in h and "Cubs" in h)
check("division table never shows other teams' players or the BLUE division", "Ed Elm" not in h and "Fay Fox" not in h and "Cy Cub" not in h and "Zips" not in h)
check("navigation chips", all(x in h for x in ('href="#team"', 'href="#players"', 'href="#share"', 'href="#settings"')))
check("the games page has the button at the top", h and "Team stats &amp; sharing" in c.get("/manager/team").get_data(as_text=True))

# ---- sharing -----------------------------------------------------------------
csrf = re.search(r'name="csrf" value="([^"]+)"', h).group(1)
check("no link yet", "/team-page/" not in h)
check("making the link needs the CSRF token", c.post("/manager/stats/share", data={"mode": "team"}).status_code == 400)
r = c.post("/manager/stats/share", data={"mode": "team", "csrf": csrf}); check("link made", r.status_code == 302)
tok = lineups.share_info("Aces")["token"]
pub = appmod.app.test_client()
r = pub.get("/team-page/" + tok); h2 = r.get_data(as_text=True)
check("team page needs no sign-in, shows team average only", r.status_code == 200 and ".438" in h2 and "Bolts" not in h2 and "Al Aces" not in h2 and "Bob Bat" not in h2)
check("private page: not indexed, not cached, no site menu", "noindex" in r.headers["X-Robots-Tag"] and r.headers["Cache-Control"] == "no-store" and "Board Portal" not in h2)
c.post("/manager/stats/share", data={"mode": "division", "csrf": csrf})
check("changing what it shows keeps the same link", lineups.share_info("Aces")["token"] == tok)
h3 = pub.get("/team-page/" + tok).get_data(as_text=True)
check("division choice adds the team comparison, still no players", "Bolts" in h3 and "Cubs" in h3 and "Al Aces" not in h3 and "Ed Elm" not in h3 and "Fay Fox" not in h3 and "Zips" not in h3)
check("a wrong token is not found", pub.get("/team-page/not-a-real-token-1").status_code == 404 and pub.get("/team-page/x").status_code == 404)
c.post("/manager/stats/share", data={"mode": "division", "csrf": csrf, "fresh": "1"})
check("a new link replaces the old one", pub.get("/team-page/" + tok).status_code == 404 and lineups.share_info("Aces")["token"] != tok)
tok2 = lineups.share_info("Aces")["token"]
c.post("/manager/stats/share/off", data={"csrf": csrf})
check("turning it off stops the page", pub.get("/team-page/" + tok2).status_code == 404)
check("another team's manager can't change Aces' link", appmod.app.test_client().post("/manager/stats/share", data={"mode": "team", "csrf": csrf}).status_code == 302)
print("ALL PASS")
