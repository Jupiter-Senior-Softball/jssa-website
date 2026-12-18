"""Practice area (/manager/practice): open without sign-in, pretend team only,
nothing read from or written to the Google Sheets."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["SECRET_KEY"] = "test"
import sheets, lineups
import app as appmod

fails = 0
def check(ok, msg):
    global fails
    print(("ok   " if ok else "FAIL ") + msg)
    fails += 0 if ok else 1

def boom(*a, **k): raise AssertionError("sheet touched")
lineups._replace_rows = boom
lineups._stat_records = boom
lineups.save_lineup = boom
lineups.save_stats = boom
sheets.league_season = boom

c = appmod.app.test_client()
for url, needle in (("/manager/practice", "Practice Area"), ("/manager/practice/lineup", "Sam Sample"),
                    ("/manager/practice/score", "Demo Dolphins")):
    r = c.get(url); t = r.get_data(as_text=True)
    check(r.status_code == 200, url + " opens without sign-in")
    check(needle in t, url + " has " + needle)
    check("noindex" in r.headers.get("X-Robots-Tag", ""), url + " is noindex")
    if url != "/manager/practice":
        check("PRACTICE" in t, url + " is marked as practice")

t = c.get("/manager/practice/score").get_data(as_text=True)
check('"save_url": ""' in t, "practice scorebook has no save address")
check("saveNow" not in t.split("<script>")[0], "no 'save to website' button in practice")

r = c.post("/manager/practice/lineup", data={"name": ["Sam Sample", "Pat Practice", "Hank Homer"],
                                             "status": ["IN", "OUT", "IN"], "pos": ["P", "C", "SS"]})
t = r.get_data(as_text=True)
check(r.status_code == 200, "posting a practice lineup works (nothing touches the sheets)")
check("Sam Sample" in t and "Hank Homer" in t, "print sheet lists the batters")
check("Not playing:" in t and "Pat Practice" in t, "print sheet lists who is out")
check("PRACTICE" in t, "print sheet is marked practice")

# --- "See what this game produced" ---------------------------------------------
import demo_data
n = len(demo_data.practice_rows())
arr = [[0] * 8 for _ in range(n)]
arr[0] = [4, 2, 3, 1, 0, 1, 3, 0]      # Sam Sample: 3-for-4
arr[1] = [3, 1, 1, 0, 0, 0, 0, 1]      # Pat Practice: 1-for-3 and a walk
tok = demo_data.practice_encode(arr, 7, 5)
r = c.get("/manager/practice/result/" + tok); t = r.get_data(as_text=True)
check(r.status_code == 200, "result page opens without sign-in")
check("PRACTICE RESULT" in t and "Final score: <strong>7&ndash;5</strong>" in t, "result page is marked and shows the final score")
check("Sam Sample" in t and "Pat Practice" in t and "Riley Trial" not in t, "only the players who batted are listed")
check(".750" in t, "Sam's average (3 for 4) is worked out from the game")
for team in ("Sample Sluggers", "Example Eagles", "Practice Panthers", "Trial Tigers"):
    check(team in t, "division table includes make-believe team " + team)
check("1&ndash;0" in t, "a win is recorded as 1-0")
check("noindex" in r.headers.get("X-Robots-Tag", ""), "result page is noindex")
tl = c.get("/manager/practice/result/" + demo_data.practice_encode(arr, 2, 5)).get_data(as_text=True)
check("0&ndash;1" in tl, "a loss is recorded as 0-1")
rp = c.get("/manager/practice/result/%s/my-stats/0" % tok); tp = rp.get_data(as_text=True)
check(rp.status_code == 200 and "Sam Sample" in tp and ".750" in tp, "a player's own page is built from the game")
check(c.get("/manager/practice/result/%s/my-stats/5" % tok).status_code == 302, "a player who didn't bat has no page")
for bad in ("garbage", "e30", demo_data.practice_encode([[0] * 8] * n, 0, 0)):
    check(c.get("/manager/practice/result/" + bad).status_code == 302, "bad or empty score goes back to the scorebook")
evil = demo_data.practice_encode([[999] * 8] * n, 999, 0)
check(c.get("/manager/practice/result/" + evil).status_code == 200, "huge numbers are clamped, not trusted")

# the real pages still need a sign-in
check(c.get("/manager/team").status_code in (302, 401, 403), "real team page still needs sign-in")
print("FAILURES:", fails)
sys.exit(1 if fails else 0)
