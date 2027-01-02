"""The admin Umpire List page: board sign-in only, adding and removing names per
division on the Umpires tab. Fake tab; never touches Google."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import sheets
import app as site

ROWS = [["Umpire", "Red", "White", "Blue"], ["Bill Smith", "", "X", ""]]

class FakeWS:
    def get_all_values(self): return [list(r) for r in ROWS]
    def update_cell(self, r, c, v): ROWS[r - 1][c - 1] = v
    def append_row(self, row, **kw):
        assert kw.get("value_input_option") == "RAW"
        ROWS.append(list(row))
class FakeSheet:
    def worksheet(self, name): return FakeWS()

sheets.CONTROL_SHEET_ID, sheets._SA_JSON = "x", "{}"
sheets._control_sheet = lambda readonly=True: FakeSheet()

fails = []
def check(label, cond, extra=""):
    print(("PASS  " if cond else "FAIL  ") + label + ("" if cond else "  -- %s" % extra))
    if not cond: fails.append(label)

c = site.app.test_client()
r = c.post("/admin/umpires/add", data={"division": "RED", "name": "Nobody"})
check("signed-out visitors can't add", r.status_code == 302 and "login" in r.location and len(ROWS) == 2)
with c.session_transaction() as s: s["admin"] = True

def post(action, division, name):
    return c.post("/admin/umpires/" + action, data={"division": division, "name": name},
                  follow_redirects=True).get_data(as_text=True)

page = post("add", "WHITE", "  Rich   Sewell ")
check("a new name gets its own row", ROWS[-1] == ["Rich Sewell", "", "X", ""] and "was added" in page, ROWS)
post("add", "RED", "bill smith")
check("an existing umpire is marked for a second division, not duplicated", ROWS[1] == ["Bill Smith", "X", "X", ""] and len(ROWS) == 3, ROWS)
check("adding twice changes nothing", "already on" in post("add", "RED", "Bill Smith") and len(ROWS) == 3)
post("remove", "WHITE", "Bill Smith")
check("remove clears only that division", ROWS[1] == ["Bill Smith", "X", "", ""], ROWS)
check("lists follow", sheets.umpire_options() == {"RED": ["Bill Smith"], "WHITE": ["Rich Sewell"], "BLUE": []})
post("add", "BLUE", "   ")
check("a blank name is refused", len(ROWS) == 3)
post("add", "BLUE", "Pat O'Brien")
page = c.get("/admin/umpires?division=BLUE").get_data(as_text=True)
check("page lists the name with a Remove button", "Pat O&#39;Brien" in page and ">Remove</button>" in page and "\\u0027" in page)

print("\n%d failed" % len(fails))
sys.exit(1 if fails else 0)
