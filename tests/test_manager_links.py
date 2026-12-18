"""Private manager sign-in links: each team's sign-in lives at its own secret
address and still needs the manager's last name; wrong/unknown links are not
found; a link only opens its own team; making a new link kills the old one and
signs that manager out; the board can email each manager ONLY their own link
(test mode, off-switch, missing email honored); the general sign-in page can be
turned off. Fake data only."""
import os, sys, datetime
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["SECRET_KEY"] = "test"
import sheets, lineups
import app as appmod
import manager_portal as mp

today = datetime.datetime.now(sheets._EASTERN).date()
d = today.strftime("%m/%d/%Y")
P = lambda *n, mgr=(): [{"name": x, "slug": x, "position": "", "last": x.split(" ", 1)[1], "is_manager": x in mgr} for x in n]
SEASON = {"rosters": {"RED": [
    {"team": "Aces", "manager": "Al Aces", "players": P("Al Aces", "Bob Bat", mgr=("Al Aces",))},
    {"team": "Bolts", "manager": "Ed Elm", "players": P("Ed Elm", "Fred Fox", mgr=("Ed Elm",))},
    {"team": "Cubs", "manager": "Cy Cox", "players": P("Cy Cox", mgr=("Cy Cox",))}]},
  "schedule": [{"division": "RED", "date": d, "dow": "", "time": "9:00 AM", "field": "F1", "home": "Aces", "away": "Bolts",
                "score_home": "", "score_away": "", "status": "Scheduled", "called_off": False}]}
sheets.league_season = lambda: SEASON
lineups.configured = lambda: True
lineups.log_activity = lambda *a, **k: None
sheets.player_directory = lambda: {"players": [{"name": "Al Aces", "email": "al@example.com"}, {"name": "Ed Elm", "email": "ed@example.com"}]}  # Cy has none
lineups._read_lineup_rows = lambda: [lineups.LINEUP_HEADERS]
lineups._read_stat_rows = lambda: [lineups.STAT_HEADERS]

rows = []
def rs(tab, headers, key, team, new):
    assert tab == lineups.MGRLINK_TAB
    rows[:] = [r for r in rows if not (r[0] == key and lineups._same_team(r[2], team))] + [[str(c) for c in r] for r in new]
lineups._replace_rows = rs
elog = []                      # the Manager Email Log tab
def _append(tab, h, new):
    (rows if tab == lineups.MGRLINK_TAB else elog).extend([[str(c) for c in r] for r in new])
    appends.append(len(new))
lineups._append_rows = _append
appends = []
_orig = sheets._control_tab_rows
sheets._control_tab_rows = lambda tab, h, dflt: (([lineups.MGRLINK_HEADERS] + rows) if tab == lineups.MGRLINK_TAB else
                                                 ([lineups.EMAILLOG_HEADERS] + elog) if tab == lineups.EMAILLOG_TAB else _orig(tab, h, dflt))
def fresh(): lineups._mgrlink_cache["ts"] = 0.0

def check(label, ok):
    print(("PASS " if ok else "FAIL ") + label)
    if not ok: sys.exit(1)

# --- Creating links -------------------------------------------------------------
check("no links yet", lineups.team_link_token("Aces") == "")
n = lineups.ensure_team_links(); fresh()
toks = {r[2]: r[3] for r in rows}
check("one long random link per team with a manager", n == 3 and len(set(toks.values())) == 3 and all(len(t) >= 20 for t in toks.values()))
check("all the links were saved in a single write", appends == [3])
check("running it again changes nothing", lineups.ensure_team_links() == 0 and {r[2]: r[3] for r in rows} == toks)

# --- Signing in through a link --------------------------------------------------
mp._misses.clear()
c = appmod.app.test_client()
page = c.get("/manager/t/" + toks["Aces"]).get_data(as_text=True)
r0 = c.get("/manager/t/" + toks["Aces"])
check("opening the link signs in with no name: straight to their team", r0.status_code == 302 and "Aces" in c.get("/manager/team").get_data(as_text=True))
check("unknown link is not found", c.get("/manager/t/nope-nope-nope-nope").status_code == 404)
check("revisiting the link signs in again", c.get("/manager/t/" + toks["Aces"]).status_code == 302)
c2 = appmod.app.test_client()
c2.get("/manager/t/" + toks["Bolts"])
with c2.session_transaction() as _s: _mine = (_s["mgr"]["team"], _s["mgr"]["div"])
check("a link opens only its own team", _mine == ("Bolts", "RED") and c2.get("/manager/team").status_code == 200)
lo = c.post("/manager/logout")
check("sign-out shows a signed-out page (not an instant re-login)", lo.headers["Location"].endswith("/manager/t/" + toks["Aces"] + "?out=1") and c.get("/manager/team").status_code == 302 and c.get(lo.headers["Location"]).status_code == 200 and c.get("/manager/team").status_code == 302)

# --- Replacing a link signs the old session out ---------------------------------
c.get("/manager/t/" + toks["Aces"])
check("signed in", c.get("/manager/team").status_code == 200)
new = lineups.make_team_link("RED", "Aces"); fresh()
check("new link differs; old link is dead", new != toks["Aces"] and c2.get("/manager/t/" + toks["Aces"]).status_code == 404)
check("the manager who used the old link is signed out", c.get("/manager/team").status_code == 302)
toks["Aces"] = new
check("new link works", appmod.app.test_client().get("/manager/t/" + new).status_code == 302)

# --- General sign-in page on/off -------------------------------------------------
check("general page is ON by default", lineups.open_signin_on() and 'name="team"' in appmod.app.test_client().get("/manager").get_data(as_text=True))
legacy = appmod.app.test_client(); legacy.post("/manager", data={"last_name": "Elm", "team": "RED|Bolts"})
check("general sign-in works while ON", legacy.get("/manager/team").status_code == 200)
lineups.set_open_signin(False); fresh()
g = appmod.app.test_client()
page = g.get("/manager").get_data(as_text=True)
check("OFF: general page just points to the private link", 'name="team"' not in page and "private link" in page)
check("OFF: posting to the general page signs nobody in", g.post("/manager", data={"last_name": "Elm", "team": "RED|Bolts"}).status_code == 200 and g.get("/manager/team").status_code == 302)
check("OFF: someone who signed in the old way is asked to use their link", legacy.get("/manager/team").status_code == 302)
linked = appmod.app.test_client(); linked.get("/manager/t/" + toks["Bolts"])
check("OFF: private links still work", linked.get("/manager/team").status_code == 200)
lineups.set_open_signin(True); fresh()
check("back ON again", lineups.open_signin_on())

# --- Emailing the links ----------------------------------------------------------
sent = []
sheets.cancellation_settings = lambda: {"sender_url": "https://x/exec", "emails_enabled": True, "test_mode": False, "test_address": ""}
sheets._post_to_sender = lambda url, subject, body, rec, test_to="", **k: (sent.append((rec, test_to, subject, body)) or {"ok": True, "sent": len(rec)})
res = lineups.send_manager_links("https://example.org/")
by = {x[0][0]: x for x in sent}
check("two managers emailed, the one with no address is reported", res["sent"] == 2 and res["no_email"] == ["Cubs"] and not res["failed"])
check("each email has ONLY that team's link", "/manager/t/" + toks["Aces"] in by["al@example.com"][3] and toks["Bolts"] not in by["al@example.com"][3]
      and "/manager/t/" + toks["Bolts"] in by["ed@example.com"][3] and toks["Cubs"] not in by["ed@example.com"][3] + by["al@example.com"][3])
# --- Remembering who has been emailed ---------------------------------------------
check("the two real sends were recorded in the email log", len(elog) == 2 and {r[2] for r in elog} == {"Aces", "Bolts"})
sent.clear(); again = lineups.send_manager_links("https://example.org/")
check("pressing again skips managers already emailed (no duplicates)", again["sent"] == 0 and sorted(again["skipped"]) == ["Aces", "Bolts"] and not sent)
sent.clear(); ra = lineups.send_manager_links("https://example.org/", resend=True)
check("'email everyone again' does resend to everyone", ra["sent"] == 2 and len(sent) == 2)
elog.clear(); lineups.mark_emailed("RED", "Aces")
check("'mark as already emailed' records the team's current link", len(elog) == 1 and elog[0][3] == toks["Aces"][:8])
sent.clear(); rm = lineups.send_manager_links("https://example.org/")
check("only the team not yet emailed is sent", rm["sent"] == 1 and rm["skipped"] == ["Aces"] and [x[0][0] for x in sent] == ["ed@example.com"])
elog.clear(); elog.append(["mgr:aces", "RED", "Aces", "oldcode0", "2026-12-18 10:00:00"])
sent.clear(); rr = lineups.send_manager_links("https://example.org/")
check("a team whose link was replaced since the email counts as not emailed", rr["sent"] == 2 and not rr["skipped"])
page = lineups.manager_link_status("https://example.org", lineups._read_email_log())
check("the board page knows who is emailed", {x["team"]: x["emailed"] for x in page} == {"Aces": True, "Bolts": True, "Cubs": False})
# Gmail's daily limit: stop cleanly, record what went out, leave the rest waiting
elog.clear(); calls = []
def limited(url, subject, body, rec, test_to="", **k):
    calls.append(rec[0])
    return {"ok": True, "sent": 1} if len(calls) == 1 else {"ok": False, "sent": 0, "error": "daily email limit too low - needed 2, only 1 left on this account"}
sheets._post_to_sender = limited
rl = lineups.send_manager_links("https://example.org/")
check("daily limit: first goes out, the next is left waiting (not 'failed')", rl["sent"] == 1 and rl["waiting"] == ["Bolts"] and not rl["failed"] and "daily email limit" in rl["error"])
check("daily limit: only the one that went out is recorded", [r[2] for r in elog] == ["Aces"])
sheets._post_to_sender = lambda url, subject, body, rec, test_to="", **k: (sent.append((rec, test_to, subject, body)) or {"ok": True, "sent": len(rec)})
sent.clear(); rn = lineups.send_manager_links("https://example.org/")
check("next day: only the waiting manager is emailed", rn["sent"] == 1 and rn["skipped"] == ["Aces"] and [x[0][0] for x in sent] == ["ed@example.com"])
# If the log can't be read, send nothing rather than risk duplicates
_real_read = lineups._read_email_log
def _unreadable(): raise RuntimeError("sheet unreadable")
lineups._read_email_log = _unreadable
sent.clear()
try:
    lineups.send_manager_links("https://example.org/"); refused = False
except RuntimeError:
    refused = True
check("log unreadable -> nothing sent", refused and not sent)
lineups._read_email_log = _real_read
elog.clear()
# Test mode: the sender really sends the practice email but answers "sent: 0, test: true".
# That is a success, not a failure. A real failure (error) still counts as one.
sheets.cancellation_settings = lambda: {"sender_url": "https://x/exec", "emails_enabled": True, "test_mode": True, "test_address": "me@example.com"}
sheets._post_to_sender = lambda url, subject, body, rec, test_to="", **k: {"ok": True, "sent": 0, "test": True, "would_send": len(rec)}
rt = lineups.send_manager_links("https://example.org/")
check("test mode: practice emails count as sent, not as failures", rt["sent"] == 2 and not rt["failed"] and rt["no_email"] == ["Cubs"])
sheets._post_to_sender = lambda url, subject, body, rec, test_to="", **k: {"ok": False, "sent": 0, "error": "unauthorized"}
rf = lineups.send_manager_links("https://example.org/")
check("a real sender error is still reported as a failure", rf["sent"] == 0 and sorted(rf["failed"]) == ["Aces", "Bolts"])
check("and the sender's reason is passed along", rf.get("error") == "unauthorized")
sheets.cancellation_settings = lambda: {"sender_url": "https://x/exec", "emails_enabled": True, "test_mode": False, "test_address": ""}
sheets._post_to_sender = lambda url, subject, body, rec, test_to="", **k: (sent.append((rec, test_to, subject, body)) or {"ok": True, "sent": len(rec)})
check("email has the short steps and the guide link", "HOW IT WORKS" in by["al@example.com"][3] and "Set lineup" in by["al@example.com"][3] and "https://example.org/manager/guide" in by["al@example.com"][3])
check("the guide opens without signing in and covers each step", all(x in appmod.app.test_client().get("/manager/guide").get_data(as_text=True) for x in ("Getting in", "Lineups and printed score sheets", "Score the game on your phone", "Typing in the numbers", "scorekeeper link", "Hand it off", "Practice Area")))
check("the guide shows no menu or board link", all(x not in appmod.app.test_client().get("/manager/guide").get_data(as_text=True) for x in ("Board Portal", 'class="menubar"')))
check("sign-in pages and the games list link to the guide", "/manager/guide" in appmod.app.test_client().get("/manager/t/" + toks["Aces"], follow_redirects=True).get_data(as_text=True))
check("email says to keep it private", "last name" not in by["al@example.com"][3] and "keep it to yourself" in by["al@example.com"][3] and "https://example.org/manager/t/" in by["al@example.com"][3])
sent.clear(); sheets.cancellation_settings = lambda: {"sender_url": "https://x/exec", "emails_enabled": True, "test_mode": True, "test_address": "tom@example.com"}
lineups.send_manager_links("https://example.org")
check("test mode sends everything to the test address", sent and all(x[1] == "tom@example.com" for x in sent))
check("a test-mode run is never recorded as 'emailed'", not elog)
sent.clear(); sheets.cancellation_settings = lambda: {"sender_url": "", "emails_enabled": True}
check("no sender -> nothing sent", lineups.send_manager_links("x")["sent"] == 0 and not sent)
sheets.cancellation_settings = lambda: {"sender_url": "https://x/exec", "emails_enabled": False}
check("emails off -> nothing sent", lineups.send_manager_links("x")["sent"] == 0 and not sent)

# --- Admin page (needs the board login AND its own password) -----------------------
PW = {"v": "Some Secret"}
sheets.manager_links_password = lambda: PW["v"]
ac = appmod.app.test_client()
check("board login required first", ac.get("/admin/manager-links").status_code == 302 and "/admin/login" in ac.get("/admin/manager-links").headers["Location"])
with ac.session_transaction() as s: s["admin"] = True
r = ac.get("/admin/manager-links")
check("a signed-in board member without the extra password is sent to the unlock page", r.status_code == 302 and r.headers["Location"].endswith("/admin/manager-links/unlock"))
for url in ("/admin/manager-links/create", "/admin/manager-links/send", "/admin/manager-links/open", "/admin/manager-links/new"):
    check("%s is locked too" % url, ac.post(url, data={"on": "0", "division": "RED", "team": "Aces"}).status_code == 302 and "unlock" in ac.post(url, data={}).headers["Location"])
page = ac.get("/admin/manager-links/unlock").get_data(as_text=True)
check("unlock page shows no links", "/manager/t/" not in page and 'type="password"' in page)
import app as _a
_a._links_misses.clear()
check("wrong password is refused", "Incorrect password" in ac.post("/admin/manager-links/unlock", data={"password": "nope"}).get_data(as_text=True) and ac.get("/admin/manager-links").status_code == 302)
r = ac.post("/admin/manager-links/unlock", data={"password": "  some SECRET "})
check("right password (case and spaces forgiven, like the board login) unlocks it", r.status_code == 302 and ac.get("/admin/manager-links").status_code == 200)
html = ac.get("/admin/manager-links").get_data(as_text=True)
check("admin page lists each team's link and the email buttons", "/manager/t/" + toks["Bolts"] in html and "not yet emailed" in html and "no email on file" in html and "general sign-in page is ON" in html)
check("admin page shows who is emailed, offers 'mark as emailed' and 'email everyone again'", "Not emailed yet" in html and "Mark as already emailed" in html and "Email everyone again" in html and "still to email" in html)
rmk = ac.post("/admin/manager-links/mark", data={"division": "RED", "team": "Aces"})
check("marking a team as emailed works from the board page", rmk.status_code == 302 and any(r[2] == "Aces" for r in elog) and "✓ Emailed" in ac.get("/admin/manager-links").get_data(as_text=True))
check("an unknown team can't be marked", ac.post("/admin/manager-links/mark", data={"division": "RED", "team": "Nope"}).status_code == 302 and not any(r[2] == "Nope" for r in elog))
ac.post("/admin/manager-links/open", data={"on": "0"}); fresh()
check("admin can turn the general page off", not lineups.open_signin_on())
ac.post("/admin/manager-links/open", data={"on": "1"}); fresh()
r = ac.post("/admin/manager-links/new", data={"division": "RED", "team": "Bolts"}); fresh()
check("admin can replace one team's link", lineups.team_link_token("Bolts") != toks["Bolts"])
ac.post("/admin/manager-links/new", data={"division": "RED", "team": "Nope"})
check("unknown team is refused", not any(r[2] == "Nope" for r in rows))
with ac.session_transaction() as s: s["links_ok_at"] = 1          # unlocked long ago
check("the unlock expires after a while", ac.get("/admin/manager-links").status_code == 302)
other = appmod.app.test_client()
with other.session_transaction() as s: s["admin"] = True
check("a different board member's browser is locked", other.get("/admin/manager-links").status_code == 302)
_a._links_misses.clear()
PW["v"] = ""
check("no password set -> locked for everyone, with instructions", "Manager Links Password" in other.get("/admin/manager-links/unlock").get_data(as_text=True)
      and other.post("/admin/manager-links/unlock", data={"password": ""}).status_code == 200 and other.get("/admin/manager-links").status_code == 302)
PW["v"] = "Some Secret"; _a._links_misses.clear()
for i in range(5): other.post("/admin/manager-links/unlock", data={"password": "bad%d" % i})
check("five wrong tries locks it briefly, even for the right password", "Too many tries" in other.post("/admin/manager-links/unlock", data={"password": "Some Secret"}).get_data(as_text=True) and other.get("/admin/manager-links").status_code == 302)
sheets.get_portal_links = lambda: []; sheets.is_configured = lambda: True; sheets.list_notices = lambda: []
dash = ac.get("/admin").get_data(as_text=True)
check("dashboard still has the tile (the page itself is locked)", "/admin/manager-links" in dash and "/manager/t/" not in dash)
print("ALL PASSED")
