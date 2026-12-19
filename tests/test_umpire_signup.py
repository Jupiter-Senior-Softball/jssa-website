"""The volunteer-umpire sign-up form: checks the answers, saves one row, and
never saves anything for a bad or robot submission. Uses a fake sheet."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["SECRET_KEY"] = "t"; os.environ["ADMIN_PASSWORD"] = "t"
import sheets, app as webapp

webapp.app.config["TESTING"] = True
c = webapp.app.test_client()
saved = []
sheets.add_umpire_signup = lambda v: saved.append(v)

GOOD = {"name": "Pat Jones", "phone": "(561) 555-0123", "email": "pat@example.com",
        "divisions": ["Red", "Blue"], "position": "Either one",
        "experience": "Some experience", "notes": "Tuesdays",
        "waiver_liability": "yes", "waiver_conduct": "yes"}

html = c.get("/umpire-signup").get_data(as_text=True)
assert "Sign me up to umpire" in html
print("page opens                         : True")

r = c.post("/umpire-signup", data=GOOD)
assert "Thank you, Pat" in r.get_data(as_text=True) and len(saved) == 1
assert saved[0]["divisions"] == ["Red", "Blue"]
print("good sign-up saved once            : True")

for field, bad in [("name", "Pat"), ("phone", "555"), ("email", "nope"),
                   ("divisions", []), ("position", "x"), ("experience", ""),
                   ("waiver_liability", ""), ("waiver_conduct", "")]:
    d = dict(GOOD); d[field] = bad
    n = len(saved)
    r = c.post("/umpire-signup", data=d)
    t = r.get_data(as_text=True)
    assert len(saved) == n and "marked in red" in t, field
    assert "Pat Jones" in t or field == "name"   # their answers are kept
print("each missing answer is refused     : True")

n = len(saved)
r = c.post("/umpire-signup", data=dict(GOOD, website="http://spam.example"))
assert len(saved) == n
print("robot (hidden box filled) ignored  : True")

def down(v): raise RuntimeError("sheet down")
sheets.add_umpire_signup = down
t = c.post("/umpire-signup", data=GOOD).get_data(as_text=True)
assert "save your sign-up" in t and "Thank you" not in t and 'value="Pat Jones"' in t
print("sheet error: told plainly, kept    : True")

t = c.post("/umpire-signup", data=dict(GOOD, name="<script>x</script> Pat")).get_data(as_text=True)
assert "<script>x" not in t
print("markup in answers is escaped       : True")
