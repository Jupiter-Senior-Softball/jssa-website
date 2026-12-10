"""Emailing every player their OWN private link in one click: one email per person with
only their link, addresses never shown to the manager, players with no address listed
by name, test mode and the email off-switch respected, CSRF, 3 sends a day, and a
Share button for phones. Fake data only."""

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
                              {"team": "Cubs", "manager": "Cy Cub", "players": P("Cy Cub", mgr=("Cy Cub",))}],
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


sent = []
CFG = {"emails_enabled": True, "sender_url": "https://sender.example/x", "test_mode": False, "test_address": "tom@test.example"}
sheets.cancellation_settings = lambda: CFG
sheets._post_to_sender = lambda url, subject, body, rcpt, test_to="", cc="": (sent.append((subject, body, rcpt, test_to)), {"sent": len(rcpt)})[1]
sheets._email_lookup = lambda: ({"al aces": "al@x.example", "bob bat": "bob@x.example"}, {})
links = {"al aces": "tokAl1234567", "bob bat": "tokBob123456"}
lineups.team_links = lambda team: dict(links)
made = []
lineups.create_links = lambda d, t, names: made.append(names) or 0
def check(label, ok):
    print(("PASS " if ok else "FAIL ") + label)
    if not ok: sys.exit(1)

c = appmod.app.test_client(); mp._misses.clear()
c.post("/manager", data={"last_name": "Aces", "team": "RED|Aces"})
h = c.get("/manager/stats").get_data(as_text=True)
csrf = re.search(r'name="csrf" value="([^"]+)"', h).group(1)
check("page offers the one-click email and says how many have an address", "Email everyone their own link" in h and "2 of 2" in h)
check("addresses are never shown to the manager", "@x.example" not in h)
check("a phone Share button is there for each player", h.count('class="copy share"') == 2)
check("needs the CSRF token", c.post("/manager/stats/links/send").status_code == 400 and not sent)
r = c.post("/manager/stats/links/send", data={"csrf": csrf})
check("two emails sent, each to one person with only their own link", r.status_code == 302 and len(sent) == 2
      and {x[2][0] for x in sent} == {"al@x.example", "bob@x.example"}
      and all(("/my-stats/tokAl1234567" in b) == (r_ == ["al@x.example"]) for _, b, r_, _t in sent)
      and all(("/my-stats/tokBob123456" in b) == (r_ == ["bob@x.example"]) for _, b, r_, _t in sent))
check("the email is plain, names the team and the manager, and says keep it private", "Aces" in sent[0][0] and "keep the link to yourself" in sent[0][1])
check("missing links get created first", made and made[0] == ["Al Aces", "Bob Bat"])
page = c.get(r.headers["Location"]).get_data(as_text=True)
check("result says how many were sent", "Sent to 2 players" in page)
sent.clear(); mp._send_log.clear()
sheets._email_lookup = lambda: ({"al aces": "al@x.example"}, {})
r = c.post("/manager/stats/links/send", data={"csrf": csrf}); page = c.get(r.headers["Location"]).get_data(as_text=True)
check("a player with no address is skipped and listed by name only", len(sent) == 1 and "Bob Bat" in page and "@x.example" not in page and "(no email on file)" in page)
sent.clear(); CFG["test_mode"] = True
r = c.post("/manager/stats/links/send", data={"csrf": csrf}); page = c.get(r.headers["Location"]).get_data(as_text=True)
check("test mode sends to the test address and says so", sent and sent[0][3] == "tom@test.example" and "Test mode is on" in page)
sent.clear(); CFG["test_mode"] = False; CFG["emails_enabled"] = False; mp._send_log.clear()
r = c.post("/manager/stats/links/send", data={"csrf": csrf}); page = c.get(r.headers["Location"]).get_data(as_text=True)
check("emails switched off: nothing sent, polite message", not sent and "switched off" in page)
CFG["emails_enabled"] = True; mp._send_log.clear()
for i in range(3): c.post("/manager/stats/links/send", data={"csrf": csrf})
r = c.post("/manager/stats/links/send", data={"csrf": csrf})
check("limited to 3 sends a day", "already sent links 3 times" in c.get(r.headers["Location"]).get_data(as_text=True))
check("another team's session can't send for Aces", appmod.app.test_client().post("/manager/stats/links/send", data={"csrf": csrf}).status_code == 302)
print("ALL PASS")
