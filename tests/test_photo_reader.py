"""Photo reader: reading a score-sheet photo into the stats form, using a fake AI
client (the real one is never called). Checks parsing, friendly errors, the button
appearing only when the key row exists, CSRF, the daily cap and the scorekeeper
path. A photo read never saves anything. Fake data only."""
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

import json, time, types, anthropic, photo_reader
key = lineups.game_key("RED", g)
for i, n in enumerate(["Al Aces", "Bob Bat", "Cal Cox"]):
    lstore.append([key, "RED", "Aces", D, "9:00 AM", "Bolts", str(i + 1), n, "P", "IN", "", "t"])

# --- the reader itself, with a fake AI client ------------------------------
class FakeClient:
    def __init__(self, text=None, stop="end_turn", exc=None):
        self.calls = []; self.text = text; self.stop = stop; self.exc = exc
        self.messages = self
    def create(self, **kw):
        self.calls.append(kw)
        if self.exc: raise self.exc
        return types.SimpleNamespace(stop_reason=self.stop, content=[types.SimpleNamespace(type="text", text=self.text)])
ROWS = {"rows": [
    {"name": "al aces", "ab": 3, "r": 1, "h": 2, "b2": 0, "b3": 0, "hr": 0, "rbi": 1, "bb": 0, "unsure": False},
    {"name": "Bob Bat", "ab": -1, "r": 0, "h": 150, "b2": 0, "b3": 0, "hr": 0, "rbi": 0, "bb": 1, "unsure": False},
    {"name": "Zed Nobody", "ab": 9, "r": 9, "h": 9, "b2": 0, "b3": 0, "hr": 0, "rbi": 0, "bb": 0, "unsure": False}], "notes": "ok"}
names = ["Al Aces", "Bob Bat", "Cal Cox"]
fc = FakeClient(json.dumps(ROWS))
res = photo_reader.read_sheet("k", names, b"\xff\xd8jpg", "image/jpeg", client=fc)
call = fc.calls[0]
check("asks the right model with the photo first and a JSON schema", call["model"] == "claude-opus-5-5" and call["messages"][0]["content"][0]["type"] == "image"
      and call["output_config"]["format"]["type"] == "json_schema" and "tool_choice" not in call and "thinking" not in call)
pt = call["messages"][0]["content"][1]["text"]
check("prompt tells it to read by header, treats empty as 0, and ignores team totals", "HEADER" in pt and "AB and H" in pt and "empty cell means 0" in pt and "EVERY row" in pt and "position" in pt and "team total" in pt)
check("prompt explains AB-H pairs and duplicate first names", "like 5-4" in pt and "AB 5 and H 4" in pt and "sharing a first name" in pt)
check("schema asks which header each number sits under, before the numbers", list(call["output_config"]["format"]["schema"]["properties"]["rows"]["items"]["properties"])[:2] == ["sheet_row", "sheet_name"])
check("lineup names are in the prompt", "1. Al Aces" in call["messages"][0]["content"][1]["text"])
r = {x["name"]: x for x in res["rows"]}
check("names are matched to the lineup, strangers dropped", set(r) == {"Al Aces", "Bob Bat"})
# a row whose name can't be matched takes the lineup player in that position, flagged
fc2 = FakeClient(json.dumps({"rows": [
    {"sheet_row": 1, "sheet_name": "Al", "written": "AB 3, H 2", "name": "Al Aces", "ab": 3, "r": 0, "h": 2, "b2": 0, "b3": 0, "hr": 0, "rbi": 0, "bb": 0, "unsure": False},
    {"sheet_row": 2, "sheet_name": "Bo?", "written": "AB 4, H 1", "name": "", "ab": 4, "r": 0, "h": 1, "b2": 0, "b3": 0, "hr": 0, "rbi": 0, "bb": 0, "unsure": False},
    {"sheet_row": 3, "sheet_name": "Cx", "written": "AB 5, H 3", "name": "Al Aces", "ab": 5, "r": 0, "h": 3, "b2": 0, "b3": 0, "hr": 0, "rbi": 0, "bb": 0, "unsure": False}], "notes": ""}))
rs = {x["name"]: x for x in photo_reader.read_sheet("k", names, b"x", "image/jpeg", client=fc2)["rows"]}
check("unmatched row falls back to its position and is flagged", rs["Bob Bat"]["ab"] == 4 and rs["Bob Bat"]["unsure"] and rs["Bob Bat"]["h"] == 1)
check("a row can't claim a player twice; its position fills the free player", rs["Cal Cox"]["ab"] == 5 and rs["Al Aces"]["ab"] == 3)
check("unreadable (-1) and absurd numbers become blank and flag the row", r["Bob Bat"]["ab"] is None and r["Bob Bat"]["h"] is None and r["Bob Bat"]["unsure"] and r["Bob Bat"]["bb"] == 1)
check("what was read off the sheet is passed on for the manager to see", "sheet_name" in r["Al Aces"] and "written" in r["Al Aces"])
check("good numbers pass through", r["Al Aces"]["ab"] == 3 and r["Al Aces"]["h"] == 2 and not r["Al Aces"]["unsure"])
def err(label, client, needle, **kw):
    try: photo_reader.read_sheet("k", names, b"x", kw.get("mt", "image/jpeg"), client=client)
    except photo_reader.ReadError as e: check(label, needle in str(e)); return
    check(label, False)
req = types.SimpleNamespace(method="POST", url="https://x")
resp = lambda code: types.SimpleNamespace(status_code=code, headers={}, request=req)
err("refusal gives a friendly message", FakeClient("{}", stop="refusal"), "type the numbers")
err("bad key says tell Tom", FakeClient(exc=anthropic.AuthenticationError("no", response=resp(401), body=None)), "tell Tom")
err("rate limit says wait", FakeClient(exc=anthropic.RateLimitError("slow", response=resp(429), body=None)), "busy")
err("connection problem is explained and tagged", FakeClient(exc=anthropic.APIConnectionError(request=req)), "couldn't reach the photo reader")
err("garbage answer is handled", FakeClient("not json"), "wasn't usable")
err("empty match is handled", FakeClient(json.dumps({"rows": [], "notes": ""})), "couldn't find")
err("wrong file type refused", FakeClient("{}"), "JPEG", mt="image/gif")

# --- the endpoints ------------------------------------------------------------
def result_of(client, resp, base):
    """Follow a started photo read: poll the result address until it finishes."""
    j = resp.get_json()
    if not j.get("job"): return j
    for _ in range(100):
        d = client.get(base + "/" + j["job"]).get_json()
        if not d.get("working"): return d
        time.sleep(0.05)
    return {"ok": False, "error": "timeout"}
KEY = {"v": ""}
sheets.photo_reader_key = lambda: KEY["v"]
fake = FakeClient(json.dumps(ROWS))
real = photo_reader.read_sheet
photo_reader.read_sheet = lambda k, n, b, m, client=None: real(k, n, b, m, client=fake)
c = appmod.app.test_client(); mp._misses.clear()
c.post("/manager", data={"last_name": "Aces", "team": "RED|Aces"})
stats_url = "/manager/game/%s/stats" % tok
check("no key -> no photo button", 'id="photofile"' not in c.get(stats_url).get_data(as_text=True))
KEY["v"] = "sk-test"
html = c.get(stats_url).get_data(as_text=True)
check("key set -> photo button with 'nothing is saved' wording", 'id="photofile"' in html and "nothing is saved until" in html)
csrf = html.split('"X-CSRF-Token":"')[1].split('"')[0] if '"X-CSRF-Token":"' in html else html.split("X-CSRF-Token':")[0]
import re
csrf = re.search(r"X-CSRF-Token['\"]?:\s*\"([^\"]+)\"", html).group(1)
url = stats_url + "/photo"
check("no CSRF header refused", c.post(url, data=b"x", content_type="image/jpeg").status_code == 400)
r = c.post(url, data=b"\xff\xd8img", content_type="image/jpeg", headers={"X-CSRF-Token": csrf})
check("a photo read starts in the background and answers at once", r.get_json().get("job") and r.get_json()["ok"])
r = c.post(url, data=b"\xff\xd8img", content_type="image/jpeg", headers={"X-CSRF-Token": csrf}); j = result_of(c, r, url)
check("photo read returns rows and saves nothing", j["ok"] and len(j["rows"]) == 2 and not sstore)
check("another team can't fetch that result", appmod.app.test_client().get(url + "/" + r.get_json()["job"]).status_code == 302)
check("an unknown result address is handled", not c.get(url + "/nope").get_json()["ok"])
KEY["v"] = ""
check("switched off -> polite refusal", not c.post(url, data=b"x", content_type="image/jpeg", headers={"X-CSRF-Token": csrf}).get_json()["ok"])
KEY["v"] = "sk-test"
photo_reader.read_sheet = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
check("unexpected crash is turned into a friendly message", "type the numbers" in result_of(c, c.post(url, data=b"x", content_type="image/jpeg", headers={"X-CSRF-Token": csrf}), url)["error"])
photo_reader.read_sheet = lambda k, n, b, m, client=None: real(k, n, b, m, client=fake)
mp._photo_log.clear()
for i in range(mp._PHOTO_PER_DAY):
    c.post(url, data=b"x", content_type="image/jpeg", headers={"X-CSRF-Token": csrf})
check("daily cap stops runaway use", "enough photo reads" in c.post(url, data=b"x", content_type="image/jpeg", headers={"X-CSRF-Token": csrf}).get_json()["error"])
mp._photo_log.clear()
check("another team's session can't use it", appmod.app.test_client().post(url, data=b"x", content_type="image/jpeg", headers={"X-CSRF-Token": csrf}).status_code == 302)
sc = appmod.app.test_client(); su = "/scorekeeper/scorertoken123/game/%s" % tok
check("scorekeeper page shows the button", 'id="photofile"' in sc.get(su).get_data(as_text=True))
check("scorekeeper can read a photo", result_of(sc, sc.post(su + "/stats/photo", data=b"x", content_type="image/jpeg"), su + "/stats/photo")["ok"])
check("wrong scorekeeper token not found", sc.post("/scorekeeper/nope-nope-nope/game/%s/stats/photo" % tok, data=b"x", content_type="image/jpeg").status_code == 404)
big = sc.post(su + "/stats/photo", data=b"x" * (photo_reader.MAX_BYTES + 1), content_type="image/jpeg").get_json()
check("oversize photo refused", not big["ok"] and "too large" in big["error"])
print("ALL PASS")
