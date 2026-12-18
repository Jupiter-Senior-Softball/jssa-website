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

# the real pages still need a sign-in
check(c.get("/manager/team").status_code in (302, 401, 403), "real team page still needs sign-in")
print("FAILURES:", fails)
sys.exit(1 if fails else 0)
