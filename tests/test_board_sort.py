"""The board sorts itself: officers first (Commissioner, Vice, then others), then
Red, White, Blue directors, each alphabetical by last name."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
os.environ["SECRET_KEY"] = "t"; os.environ["ADMIN_PASSWORD"] = "t"
import sheets

R = lambda n, role, d, o: {"name": n, "role": role, "division": d, "order": o}
rows = [  # scrambled on purpose, with a brand-new Red director added last (order 99)
    R("Ron Bialosky", "Director", "blue", 10), R("Vic Troiano", "Director", "white", 8),
    R("Steven Klein", "Executive Director", "", 3), R("Zed Abbott", "Director", "red", 99),
    R("John Cariero", "Vice Commissioner", "", 2), R("Mike Igneri", "Director", "red", 4),
    R("Richard Sewell", "Commissioner", "", 1), R("Jay Stollman", "Director", "white", 7),
    R("Steve Gibelli", "Director", "red", 4), R("Rick Tuyn", "Director", "red", 6),
    R("Miriam Ruffolo", "Director", "blue", 12), R("Jeff McCrave", "Director", "blue", 11),
    R("Dick Wendling", "Director", "white", 9),
]
rows.sort(key=lambda r: sheets.board_sort_key(r["name"], r["role"], r["division"], r["order"]))
got = [r["name"] for r in rows]
want = ["Richard Sewell", "John Cariero", "Steven Klein",
        "Zed Abbott", "Steve Gibelli", "Mike Igneri", "Rick Tuyn",
        "Jay Stollman", "Vic Troiano", "Dick Wendling",
        "Ron Bialosky", "Jeff McCrave", "Miriam Ruffolo"]
print("\n".join(got))
assert got == want, got
print("\nsorted by the rule, new Red director lands in place: True")
