"""Making post-game stats easier: the form says AB + H is enough (blank = 0) and
jumps between boxes; a manager can make a private scorekeeper link that opens
ONLY that team's stats forms (replaceable, switchable off, nobody else's games);
the board tracker shows who still owes stats and the reminder email goes only to
managers who set a lineup but didn't enter stats. Fake data only."""
import os, sys, datetime
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["SECRET_KEY"] = "test"
import sheets, lineups
import app as appmod
import manager_portal as mp

today = datetime.datetime.now(sheets._EASTERN).date()
fmt = lambda d: d.strftime("%m/%d/%Y")
D1, D2, D3 = fmt(today - datetime.timedelta(days=2)), fmt(today - datetime.timedelta(days=5)), fmt(today - datetime.timedelta(days=30))
def P(*names, mgr=()):
    return [{"name": n, "slug": n, "position": "", "last": n.split(" ", 1)[1], "is_manager": n in mgr} for n in names]
def G(date, home, away, sh="5", sa="3"):
    return {"division": "RED", "date": date, "dow": "", "time": "9:00 AM", "field": "F1", "home": home, "away": away,
            "score_home": sh, "score_away": sa, "status": "Final", "called_off": False}
SEASON = {"rosters": {"RED": [
    {"team": "Aces",  "manager": "Al Aces", "players": P("Al Aces", "Bob Bat", "Cal Cox", mgr=("Al Aces",))},
    {"team": "Bolts", "manager": "Ed Elm",  "players": P("Ed Elm", "Fred Fox", mgr=("Ed Elm",))}]},
  "schedule": [G(D1, "Aces", "Bolts"), G(D2, "Bolts", "Aces"), G(D3, "Aces", "Bolts")]}
sheets.league_season = lambda: SEASON
lineups.configured = lambda: True
sheets.player_directory = lambda: {"players": [{"name": "Al Aces", "email": "al@example.com"}, {"name": "Ed Elm", "email": "ed@example.com"}]}

lstore, sstore, scorers = [], [], []
lineups._read_lineup_rows = lambda: [lineups.LINEUP_HEADERS] + lstore
lineups._read_stat_rows = lambda: [lineups.STAT_HEADERS] + sstore
def wl(key, team, rows): lstore[:] = [r for r in lstore if not (r[0] == key and lineups._same_team(r[2], team))] + rows
def ws(key, team, rows): sstore[:] = [r for r in sstore if not (r[0] == key and lineups._same_team(r[2], team))] + [[str(c) for c in r] for r in rows]
lineups._write_lineup_rows, lineups._write_stat_rows = wl, ws
def rs(tab, headers, key, team, rows):
    assert tab == lineups.SCORER_TAB
    scorers[:] = [r for r in scorers if not (r[0] == key and lineups._same_team(r[2], team))] + [[str(c) for c in r] for r in rows]
lineups._replace_rows = rs
_orig_rows = sheets._control_tab_rows
sheets._control_tab_rows = lambda tab, h, d: ([lineups.SCORER_HEADERS] + scorers) if tab == lineups.SCORER_TAB else _orig_rows(tab, h, d)
def fresh(): lineups._scorer_cache["ts"] = 0.0

g = {(t, d): lineups.find_game("RED", t, tok) for t in ("Aces", "Bolts") for d, tok in
     [(x["date"], x["token"]) for x in lineups.team_games("RED", t, earlier=True)]}
aces = {x["date"]: x["token"] for x in lineups.team_games("RED", "Aces", earlier=True)}
bolts = {x["date"]: x["token"] for x in lineups.team_games("RED", "Bolts", earlier=True)}
def key(team, date): return lineups.game_key("RED", g[(team, date)])
def lineup(team, date, names):
    opp = "Bolts" if team == "Aces" else "Aces"
    lstore.extend([[key(team, date), "RED", team, date, "9:00 AM", opp, str(i + 1), n, "P", "IN", "", "t"] for i, n in enumerate(names)])

def check(label, ok):
    print(("PASS " if ok else "FAIL ") + label)
    if not ok: sys.exit(1)

# D1: both teams set a lineup; D2: only Aces; D3 (too old to nag): Aces lineup, no stats
lineup("Aces", D1, ["Al Aces", "Bob Bat", "Cal Cox"]); lineup("Bolts", D1, ["Ed Elm", "Fred Fox"])
lineup("Aces", D2, ["Al Aces", "Bob Bat"]); lineup("Aces", D3, ["Al Aces"])

c = appmod.app.test_client(); mp._misses.clear()
assert c.post("/manager", data={"last_name": "Aces", "team": "RED|Aces", "email": "al@example.com"}).status_code == 302
form = c.get("/manager/game/%s/stats" % aces[D1]).get_data(as_text=True)
check("form tells managers AB and H are enough", "Just fill in AB and H" in form and "blank box counts as 0" in form)
check("form jumps to the next box", "boxes[i+1].focus()" in form)
check("manager form still carries its CSRF token", 'name="csrf"' in form)

# --- Scorekeeper link ---------------------------------------------------------
page = c.get("/manager/stats").get_data(as_text=True)
check("team page offers to make a scorekeeper link", "Make a scorekeeper link" in page and "aria-label=\"Scorekeeper link\"" not in page)
tok = page.split('name="csrf" value="')[1].split('"')[0]
check("making a link needs the CSRF token", c.post("/manager/scorekeeper/make", data={}).status_code == 400)
r = c.post("/manager/scorekeeper/make", data={"csrf": tok})
check("link is created", r.status_code == 302 and len(scorers) == 1 and scorers[0][2] == "Aces")
fresh(); stoken = scorers[0][3]
check("token is long and random", len(stoken) >= 16)
check("manager sees the link", "/scorekeeper/" + stoken in c.get("/manager/stats?scorer=made").get_data(as_text=True))

sc = appmod.app.test_client()                     # a different person, no sign-in
r = sc.get("/scorekeeper/" + stoken); html = r.get_data(as_text=True)
check("scorekeeper sees the team's games with lineups", r.status_code == 200 and html.count("Enter game stats") == 3)
check("page is kept out of search engines and not cached", "noindex" in r.headers.get("X-Robots-Tag", "") and r.headers.get("Cache-Control") == "no-store")
check("shows nothing about other teams or sign-in", "Bolts" in html and "Ed Elm" not in html and "csrf" not in html)
check("a wrong token is not found", sc.get("/scorekeeper/not-a-real-token").status_code == 404)

url = "/scorekeeper/%s/game/%s" % (stoken, aces[D1])
f = sc.get(url).get_data(as_text=True)
check("scorekeeper form has no CSRF cookie token and posts back to itself", 'name="csrf"' not in f and 'action="%s"' % url in f)
d = {"name": ["Al Aces", "Bob Bat", "Cal Cox"], "ab": ["3", "4", ""], "h": ["2", "1", ""]}
for k in ("r", "b2", "b3", "hr", "rbi", "bb"): d[k] = ["", "", ""]
r = sc.post(url, data=d)
check("scorekeeper can save stats with only AB and H", r.status_code == 200 and "Stats saved" in r.get_data(as_text=True))
rows = {x[5]: x for x in sstore}
check("saved under the right team, blanks as 0", len(sstore) == 3 and rows["Al Aces"][2] == "Aces" and rows["Al Aces"][6:8] == ["3", "0"] and rows["Al Aces"][8] == "2" and rows["Cal Cox"][6] == "0")
bad = dict(d, h=["9", "1", ""])
check("bad numbers are still refused", "more than at-bats" in sc.post(url, data=bad).get_data(as_text=True))
check("scorekeeper cannot open a game that isn't this team's", sc.get("/scorekeeper/%s/game/%s" % (stoken, "deadbeef0000")).status_code == 404)
check("the shared game saves only for THEIR team", all(x[2] == "Aces" for x in sstore))
check("scorekeeper cannot reach manager pages", sc.get("/manager/team").status_code == 302 and "/manager" in sc.get("/manager/team").headers["Location"])
check("a game with no lineup sends the helper back to the list", sc.get("/scorekeeper/%s/game/%s" % (stoken, aces[D2])).status_code == 200)

r = c.post("/manager/scorekeeper/make", data={"csrf": tok}); fresh()
check("a new link replaces the old one", len(scorers) == 1 and scorers[0][3] != stoken and sc.get("/scorekeeper/" + stoken).status_code == 404)
new = scorers[0][3]; check("new link works", sc.get("/scorekeeper/" + new).status_code == 200)
c.post("/manager/scorekeeper/off", data={"csrf": tok}); fresh()
check("turning it off kills the link", not scorers and sc.get("/scorekeeper/" + new).status_code == 404)

# --- Board tracker + reminders -----------------------------------------------
tr = {t["team"]: t for t in lineups.stats_tracker()}
st = lambda team: {g["label"].split(" vs.")[0]: g["status"] for g in tr[team]["games"]}
check("old games (30 days) are left out", len(tr["Aces"]["games"]) == 2)
check("Aces: D1 stats in, D2 stats missing", sorted(g["status"] for g in tr["Aces"]["games"]) == ["lineup", "stats"])
check("Bolts: lineup but no stats yet; D2 not used", sorted(g["status"] for g in tr["Bolts"]["games"]) == ["lineup", "none"])
check("manager emails come from the master roster", tr["Aces"]["email"] == "al@example.com" and tr["Bolts"]["email"] == "ed@example.com")
t = {x["team"]: x for x in lineups.reminder_targets()}
check("both teams owe one game", len(t["Aces"]["owed"]) == 1 and len(t["Bolts"]["owed"]) == 1)
subj, body = lineups.reminder_message(t["Aces"], "https://example.org/")
check("email names only that team's game and the way in", "Aces" in subj and D2 in body and D3 not in body and "https://example.org/manager" in body and "AB and H" in body)

sent = []
sheets.cancellation_settings = lambda: {"sender_url": "https://x/exec", "emails_enabled": True, "test_mode": False, "test_address": ""}
sheets._post_to_sender = lambda url, subject, body, rec, test_to="", **k: (sent.append((rec, test_to)) or {"ok": True, "sent": len(rec)})
res = lineups.send_reminders("https://example.org")
check("each manager is emailed only their own address", res["sent"] == 2 and sorted(x[0][0] for x in sent) == ["al@example.com", "ed@example.com"])
sent.clear(); sheets.cancellation_settings = lambda: {"sender_url": "https://x/exec", "emails_enabled": True, "test_mode": True, "test_address": "tom@example.com"}
lineups.send_reminders("https://example.org")
check("test mode routes everything to the test address", all(x[1] == "tom@example.com" for x in sent) and sent)
sent.clear(); sheets.cancellation_settings = lambda: {"sender_url": "", "emails_enabled": True}
res = lineups.send_reminders("https://example.org")
check("no sender set up -> nothing sent, says why", res["sent"] == 0 and not sent and "sender" in res["note"])
sheets.cancellation_settings = lambda: {"sender_url": "https://x/exec", "emails_enabled": False}
check("emails switched off -> nothing sent", lineups.send_reminders("x")["sent"] == 0 and not sent)

# Stats entered -> no reminder for that game
ws(key("Bolts", D1), "Bolts", [[key("Bolts", D1), "RED", "Bolts", D1, "Aces", "Ed Elm"] + ["3", "0", "1", "0", "0", "0", "0", "0"] + ["t"]])
check("entering stats removes the nag", all(x["team"] != "Bolts" for x in lineups.reminder_targets()))

# Admin pages
ac = appmod.app.test_client()
check("tracker needs the admin sign-in", ac.get("/admin/stats-tracker").status_code == 302 and ac.post("/admin/stats-tracker/remind").status_code == 302)
with ac.session_transaction() as s: s["admin"] = True
page = ac.get("/admin/stats-tracker").get_data(as_text=True)
check("tracker page lists teams and who gets a reminder", "Manager: Al Aces" in page and "Email these reminders" in page and "Stats missing" in page)
sheets.get_portal_links = lambda: []; sheets.is_configured = lambda: True; sheets.list_notices = lambda: []
check("dashboard links to the tracker", "/admin/stats-tracker" in ac.get("/admin").get_data(as_text=True))
print("ALL PASSED")
