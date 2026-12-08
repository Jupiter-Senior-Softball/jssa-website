"""The SAMPLE league leaders page: always available (no switch needed), reads no
sheet, is clearly labelled, shows every division with every category, looks the
same on every visit, uses only made-up names, and the real page is still dark
until switched on. Fake data only."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["SECRET_KEY"] = "test"
import sheets, lineups, sample_leaders
import app as appmod

def boom(*a, **k): raise AssertionError("the sample page must not read any sheet")
lineups._read_stat_rows = boom
lineups._read_hidden_rows = boom
sheets.league_season = boom

c = appmod.app.test_client()
r = c.get("/league/leaders/sample")
html = r.get_data(as_text=True)
assert r.status_code == 200, r.status_code
assert "SAMPLE PREVIEW" in html and "made up" in html and "League Leaders (Sample)" in html
assert "noindex" in r.headers["X-Robots-Tag"]
for div in ("RED", "WHITE", "BLUE"):
    assert 'data-div="%s"' % div in html, div
for label in ("Batting Average", "Hits", "Home Runs", "RBI", "Runs Scored", "Doubles", "Top hitter on each team"):
    assert label in html, label
assert "Unofficial" in html and "Sample Sluggers" in html and "Sample Eagles" in html and "Sample Gators" in html

# Same every visit (so a link shared today looks the same next week)
assert c.get("/league/leaders/sample").get_data(as_text=True) == html

# Only made-up people: every team is "Sample ...", every surname a baseball word
L = sample_leaders.sample_leaders()
rosters, recs = sample_leaders.build()
assert all(t["team"].startswith("Sample ") for d in rosters.values() for t in d)
assert all(p["name"].split()[-1] in sample_leaders._LAST for d in rosters.values() for t in d for p in t["players"])
assert len({p["name"] for d in rosters.values() for t in d for p in t["players"]}) == 96, "96 different made-up people"
for div in ("RED", "WHITE", "BLUE"):
    assert L[div]["has_data"] and len(L[div]["team_best"]) == 4 and all(c["rows"] for c in L[div]["categories"]), div
    assert L[div]["games"] == 3, L[div]["games"]            # 6 games a division = 3 per team
for r_ in recs: assert r_["h"] <= r_["ab"] and r_["b2"] + r_["b3"] + r_["hr"] <= r_["h"]
# The numbers go through the same maths as the real page
real = lineups.compute_leaders(rosters, recs, set())
assert real == L

# The real page is unaffected: still dark unless switched on, and still empty-safe
sheets.leaders_page_on = lambda: False
assert c.get("/league/leaders").status_code == 302
assert "SAMPLE" not in c.get("/league/leaders?leaders=on").get_data(as_text=True)
print("sample leaders: all checks passed")
