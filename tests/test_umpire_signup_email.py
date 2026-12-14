"""Who is emailed about a volunteer umpire: the commissioner plus the directors
of the divisions ticked, from the control sheet's Board Members tab."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["SECRET_KEY"] = "t"; os.environ["ADMIN_PASSWORD"] = "t"
import sheets, app as webapp

H = ["Name", "Title - Phone", "Active", "Sort Order", "Email"]
ROWS = [H,
 ["Richie Sewell", "Commissioner", "Yes", "1", "rich@example.com"],
 ["John Cariero", "Vice Commissioner", "Yes", "2", "vc@example.com"],
 ["Steven Klein", "Executive Director", "Yes", "3", "ed@example.com"],
 ["Steve Gibelli", "Director - RED Division", "Yes", "4", "sg@example.com"],
 ["Mike Igneri", "Director - RED Division", "Yes", "5", "mi@example.com"],
 ["Jay Stollman", "Director, WHITE Division", "Yes", "7", "js@example.com"],
 ["Gone Guy", "Director, WHITE Division", "No", "8", "gone@example.com"],
 ["Ron Bialosky", "Director, BLUE Division", "Yes", "10", "rb@example.com"],
 ["No Email", "Director, BLUE Division", "Yes", "11", ""],
 ["", "", "", "", ""]]
C = sheets.board_contacts(ROWS)

def who(divs):
    people, problems = sheets.umpire_signup_recipients(divs, C)
    return [p["email"] for p in people], problems

e, p = who(["Red"])
assert e == ["rich@example.com", "sg@example.com", "mi@example.com"], e
print("Red -> commissioner + Red directors only :", True)

e, p = who(["White"])
assert e == ["rich@example.com", "js@example.com"], e      # inactive left out
print("White skips the inactive director        :", True)

e, p = who(["Blue"])
assert e == ["rich@example.com", "rb@example.com"]
assert any("No Email" in x for x in p)
print("Blue: missing address is reported        :", True)

e, p = who(["Red", "White"])
assert e.count("rich@example.com") == 1 and len(e) == 4, e
print("two divisions: commissioner emailed once :", True)
assert not any(x in e for x in ("vc@example.com", "ed@example.com"))
print("VC and Exec Director not emailed         :", True)

e, p = sheets.umpire_signup_recipients(["Red"], [])
assert e == [] and len(p) == 2
print("empty tab: explained, no crash           :", True)

# whole flow with a fake sheet and fake sender
class WS:
    def get_all_values(self): return ROWS
class SH:
    def worksheet(self, n): assert n == "Board Members"; return WS()
sheets.CONTROL_SHEET_ID = "x"; sheets._SA_JSON = "{}"
sheets._control_sheet = lambda readonly=True: SH()
sheets.cancellation_settings = lambda: {"sender_url": "https://main/exec?key=k", "overflow_url": ""}
sheets.is_registered_member = lambda n: False
posts = []
sheets._post_to_sender = lambda url, subj, body, rcpts, **k: (posts.append((subj, body, rcpts)) or {"ok": True, "sent": len(rcpts)})
F = {"name": "Pat Jones", "phone": "561-555-0123", "email": "pat@example.com",
     "divisions": ["Red"], "position": "Either one", "experience": "Some experience",
     "notes": "Tuesdays", "waiver": True}
r = sheets.notify_umpire_signup(F)
subj, body, rcpts = posts[0]
assert r["ok"] and rcpts == ["rich@example.com", "sg@example.com", "mi@example.com"]
assert "Pat Jones" in subj and "561-555-0123" in body and "not found" in body
print("email built and handed to the sender     :", True)

# a mail failure never breaks the sign-up
sheets.add_umpire_signup = lambda v: None
def boom(*a, **k): raise RuntimeError("Google down")
sheets._control_sheet = boom
r = sheets.notify_umpire_signup(F)
assert r["ok"] is False
webapp.app.config["TESTING"] = True
t = webapp.app.test_client().post("/umpire-signup", data={
    "name": "Pat Jones", "phone": "5615550123", "email": "pat@example.com",
    "divisions": ["Red"], "position": "Either one",
    "experience": "Some experience", "waiver": "yes"}).get_data(as_text=True)
assert "Thank you, Pat" in t
print("email trouble: volunteer still sees thanks:", True)
