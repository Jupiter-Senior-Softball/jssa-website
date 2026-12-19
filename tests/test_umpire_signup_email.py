"""Who is emailed about a volunteer umpire: the commissioner plus the directors
of the divisions ticked, from the control sheet's Board Members tab."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["SECRET_KEY"] = "t"; os.environ["ADMIN_PASSWORD"] = "t"
import sheets, app as webapp

BOARD = [  # what the Board Portal's Board of Directors list holds (active only)
 {"name": "Richard Sewell", "role": "Commissioner", "division": ""},
 {"name": "John Cariero", "role": "Vice Commissioner", "division": ""},
 {"name": "Steven Klein", "role": "Executive Director", "division": ""},
 {"name": "Steve Gibelli", "role": "Director", "division": "red"},
 {"name": "Mike Igneri", "role": "Director \u00b7 Red", "division": "red"},
 {"name": "Jay Stollman", "role": "Director", "division": "white"},
 {"name": "Ron Bialosky", "role": "Director", "division": "blue"},
 {"name": "No Email", "role": "Director", "division": "blue"},
]
DIRECTORY = [  # the member directory: names and emails
 {"name": "Richie Sewell", "email": "rich@example.com"},   # nickname
 {"name": "John Cariero", "email": "vc@example.com"},
 {"name": "Steven Klein", "email": "ed@example.com"},
 {"name": "Steve  Gibelli", "email": "sg@example.com"},
 {"name": "Mike Igneri", "email": "mi@example.com"},
 {"name": "Jay Stollman", "email": "js@example.com"},
 {"name": "Ron Bialosky", "email": "rb@example.com"},
 {"name": "Bob Smith", "email": "bs@example.com"},
 {"name": "Bill Smith", "email": "bills@example.com"},
]
C = sheets.board_contacts(BOARD, DIRECTORY)
assert [c["email"] for c in C if c["name"] == "Richard Sewell"] == ["rich@example.com"]
print("Richard on the board finds Richie's email:", True)
amb = sheets.board_contacts([{"name": "Robert Smith", "role": "Director", "division": "red"}], DIRECTORY)
assert amb[0]["email"] == ""
print("two possible Smiths: no guessing         :", True)

def who(divs):
    people, problems = sheets.umpire_signup_recipients(divs, C)
    return [p["email"] for p in people], problems

e, p = who(["Red"])
assert e == ["rich@example.com", "sg@example.com", "mi@example.com"], e
print("Red -> commissioner + Red directors only :", True)

e, p = who(["White"])
assert e == ["rich@example.com", "js@example.com"], e      # inactive left out
print("White -> commissioner + White director   :", True)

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
sheets.CONTROL_SHEET_ID = "x"; sheets._SA_JSON = "{}"
sheets.board_members = lambda: BOARD
sheets.player_directory = lambda: {"players": DIRECTORY}
sheets.cancellation_settings = lambda: {"sender_url": "https://main/exec?key=k", "overflow_url": ""}
sheets.is_registered_member = lambda n: False
posts = []
sheets._post_to_sender = lambda url, subj, body, rcpts, **k: (posts.append((subj, body, rcpts)) or {"ok": True, "sent": len(rcpts)})
F = {"name": "Pat Jones", "phone": "561-555-0123", "email": "pat@example.com",
     "divisions": ["Red"], "position": "Either one", "experience": "Some experience",
     "notes": "Tuesdays", "waiver_liability": True, "waiver_conduct": True}
r = sheets.notify_umpire_signup(F)
subj, body, rcpts = posts[0]
assert r["ok"] and rcpts == ["rich@example.com", "sg@example.com", "mi@example.com"]
assert "Pat Jones" in subj and "561-555-0123" in body and "not found" in body
print("email built and handed to the sender     :", True)

# a mail failure never breaks the sign-up
sheets.add_umpire_signup = lambda v: None
def boom(*a, **k): raise RuntimeError("Google down")
sheets.board_members = boom
r = sheets.notify_umpire_signup(F)
assert r["ok"] is False
webapp.app.config["TESTING"] = True
t = webapp.app.test_client().post("/umpire-signup", data={
    "name": "Pat Jones", "phone": "5615550123", "email": "pat@example.com",
    "divisions": ["Red"], "position": "Either one",
    "experience": "Some experience", "waiver_liability": "yes", "waiver_conduct": "yes"}).get_data(as_text=True)
assert "Thank you, Pat" in t
print("email trouble: volunteer still sees thanks:", True)
