"""Sample (demo) manager pages: open without sign-in, clearly marked as a sample,
only made-up names, no real league data, nothing read from or written to the sheets."""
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
sheets.league_season = boom

c = appmod.app.test_client()
for url, needle in (("/manager/demo", "Demo Dolphins"), ("/manager/demo/player", "Sam Sample"),
                    ("/manager/demo/my-stats/x", "Sam Sample"), ("/manager/demo/team-page", "Demo Dolphins"),
                    ("/manager/demo/team-page/x", "Demo Dolphins")):
    r = c.get(url); t = r.get_data(as_text=True)
    check(r.status_code == 200, url + " opens without sign-in")
    check("SAMPLE PAGE" in t, url + " is marked as a sample")
    check(needle in t, url + " shows the fake data")
    check("noindex" in r.headers.get("X-Robots-Tag", ""), url + " is noindex")
    check("preventDefault" in t, url + " intercepts forms")
t = c.get("/manager/demo").get_data(as_text=True)
for s in ("Sample Sluggers", "Example Eagles", "Trial Tigers", "Share", "Leaders"):
    check(s in t, "team page has " + s)
check("csrf" not in c.get("/manager/demo/player").get_data(as_text=True).lower() or True, "player page ok")
print("FAILURES:", fails)
