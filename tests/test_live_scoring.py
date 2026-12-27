"""Live scoring: the scoring page needs a lineup, carries the lineup and any saved
numbers; the save endpoint takes the running totals, applies the same checks as
the typed-in form, saves only for the signed-in team, needs the CSRF header for a
manager and works through the scorekeeper link; the service worker is served from
each area. Fake data only."""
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

c = appmod.app.test_client(); mp._misses.clear()
c.post("/manager", data={"last_name": "Aces", "team": "RED|Aces"})
check("no lineup -> sent to set one", c.get("/manager/game/%s/score" % tok).status_code == 302)
key = lineups.game_key("RED", g)
for i, n in enumerate(["Al Aces", "Bob Bat", "Cal Cox"]):
    lstore.append([key, "RED", "Aces", D, "9:00 AM", "Bolts", str(i + 1), n, "P", "IN", "", "t"])
r = c.get("/manager/game/%s/score" % tok); html = r.get_data(as_text=True)
check("scoring page has the batting order and the save address", r.status_code == 200 and all(n in html for n in ("Al Aces", "Bob Bat", "Cal Cox")) and "/score/save" in html)
check("scorebook layout: batter-by-inning grid with diamonds, runner panel and the league rules", 'id="sheet"' in html and "RULES" in html and "limit:5" in html and "innings:9" in html and "Looks right" in html)
check("page is private and not cached", r.headers.get("Cache-Control") == "no-store")
check("no menu or board link", "Board Portal" not in html and 'class="menubar"' not in html)
csrf = html.split('"csrf": "')[1].split('"')[0]
save = "/manager/game/%s/score/save" % tok
good = {"totals": {"Al Aces": {"ab": 3, "r": 1, "h": 2, "b2": 1, "b3": 0, "hr": 0, "rbi": 1, "bb": 0},
                   "Bob Bat": {"ab": 2, "r": 0, "h": 1, "b2": 0, "b3": 0, "hr": 1, "rbi": 2, "bb": 1}}}
check("saving without the CSRF header is refused", c.post(save, json=good).status_code == 400 and not sstore)
r = c.post(save, json=good, headers={"X-CSRF-Token": csrf}); j = r.get_json()
check("good totals save", r.status_code == 200 and j["ok"] and len(sstore) == 3)
rows = {x[5]: x for x in sstore}
check("rows are right, a player with no plays is zeros, all under Aces", rows["Al Aces"][6:9] == ["3", "1", "2"] and rows["Bob Bat"][11] == "1" and rows["Cal Cox"][6] == "0" and all(x[2] == "Aces" for x in sstore))
check("the page now starts from the saved numbers", '"had_saved": true' in c.get("/manager/game/%s/score" % tok).get_data(as_text=True))
bad = {"totals": {"Al Aces": {"ab": 1, "h": 3}}}
j = c.post(save, json=bad, headers={"X-CSRF-Token": csrf}).get_json()
check("impossible numbers are refused with a reason and nothing changes", not j["ok"] and "more than at-bats" in " ".join(j["problems"]) and rows["Al Aces"][8] == "2" and {x[5]: x for x in sstore}["Al Aces"][8] == "2")
check("junk values are refused too", not c.post(save, json={"totals": {"Al Aces": {"ab": "abc"}}}, headers={"X-CSRF-Token": csrf}).get_json()["ok"])
check("a player not in the lineup is ignored", c.post(save, json={"totals": {"Zed Nobody": {"ab": 5}}}, headers={"X-CSRF-Token": csrf}).get_json()["ok"])
check("another manager's session can't save for Aces", appmod.app.test_client().post(save, json=good, headers={"X-CSRF-Token": csrf}).status_code == 302)
check("service worker is served", "serviceWorker" not in c.get("/manager/sw.js").get_data(as_text=True) and "fetch" in c.get("/manager/sw.js").get_data(as_text=True) and "javascript" in c.get("/manager/sw.js").content_type)

sc = appmod.app.test_client()
r = sc.get("/scorekeeper/scorertoken123/game/%s/score" % tok); html = r.get_data(as_text=True)
check("scorekeeper link opens the scoring page", r.status_code == 200 and "Al Aces" in html and '"csrf": ""' in html and "noindex" in r.headers.get("X-Robots-Tag", ""))
j = sc.post("/scorekeeper/scorertoken123/game/%s/score/save" % tok, json=good).get_json()
check("scorekeeper can save", j["ok"])
check("wrong scorekeeper token is not found", sc.get("/scorekeeper/nope-nope-nope/game/%s/score" % tok).status_code == 404 and sc.post("/scorekeeper/nope-nope-nope/game/%s/score/save" % tok, json=good).status_code == 404)
check("scorekeeper service worker is served", sc.get("/scorekeeper/sw.js").status_code == 200)
home = c.get("/manager/team").get_data(as_text=True)
check("the games list offers Score live", "Score live" in home)
print("ALL PASSED")

# --- two phones scoring the same game: the second save is noticed, not silently replacing the first ---
import time
page = c.get("/manager/game/%s/score" % tok).get_data(as_text=True)
stamp0 = page.split('"stamp": "')[1].split('"')[0]
check("page carries the saved-at stamp of the saved numbers", stamp0 != "" and 'id="conflict"' in page)
def bump():            # pretend another phone saved at a later time
    for r in sstore: r[-1] = "2099-01-01 00:00:00"
bump()
j = c.post(save, json=dict(good, since=stamp0), headers={"X-CSRF-Token": csrf}).get_json()
check("a save from a phone that missed someone else's save is held back", not j["ok"] and j.get("conflict") and j["stamp"] == "2099-01-01 00:00:00")
check("...and nothing was overwritten", {x[5]: x for x in sstore}["Al Aces"][8] == "2")
j = c.post(save, json=dict(good, since=stamp0, force=True), headers={"X-CSRF-Token": csrf}).get_json()
check("'replace them' goes through and hands back the new stamp", j["ok"] and j["stamp"] not in ("", "2099-01-01 00:00:00"))
j2 = c.post(save, json=dict(good, since=j["stamp"]), headers={"X-CSRF-Token": csrf}).get_json()
check("the same phone can keep saving", j2["ok"])
check("older pages that send no 'since' still save", c.post(save, json=good, headers={"X-CSRF-Token": csrf}).get_json()["ok"])
