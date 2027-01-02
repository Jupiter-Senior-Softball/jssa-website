"""Board email links and the Board Support Team. Fake data only."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import sheets

def check(label, ok, extra=""):
    print(("PASS " if ok else "FAIL ") + label, "" if ok else extra)
    if not ok:
        sys.exit(1)

class WS:
    def __init__(self):
        self.col_count = 6
        self.rows = [sheets.BOARD_HEADERS[:6], ["a", "Richie Sewell", "Commissioner", "", "1", "TRUE"]]
    def row_values(self, i): return list(self.rows[i - 1])
    def get_all_values(self): return [list(r) for r in self.rows]
    def resize(self, cols): self.col_count = cols
    def append_rows(self, rows, **k): self.rows += [[str(c) for c in r] for r in rows]
    def update(self, vals, a1): self.rows[0] = list(vals[0])
    def get_all_records(self, **k):
        h = self.rows[0]
        return [dict(zip(h, r + [""] * (len(h) - len(r)))) for r in self.rows[1:]]

ws = WS()
sheets._add_support_team(ws)
sheets._add_support_team(ws)
check("support team added once", [r[1] for r in ws.rows[1:]] == ["Richie Sewell", "Dave Nero", "Tom Cosentino"])
check("new headings written", ws.rows[0] == sheets.BOARD_HEADERS and ws.col_count == 8)

sheets.is_configured = lambda: True
sheets._board_worksheet = lambda: ws
sheets.player_directory = lambda: {"players": [
    {"name": "Richard Sewell", "email": "rs@example.com"},
    {"name": "Dave Nero", "email": "dn@example.com"}]}
ws.rows[3] = ws.rows[3][:6] + ["typed@example.com", "support"]
board, support = sheets.homepage_board()
check("board excludes support", [m["name"] for m in sheets.board_members()] == ["Richie Sewell"])
check("support listed", [m["name"] for m in support] == ["Dave Nero", "Tom Cosentino"])
check("directory email used", (board[0]["user"], board[0]["domain"]) == ("rs", "example.com"))
check("typed email wins", support[1]["user"] == "typed")

import app as appmod
html = appmod.app.test_client().get("/").get_data(as_text=True)
check("homepage shows support team", "Board support team" in html and "Website Administrator" in html)
check("link pieces present, address not spelled out", 'data-u="rs"' in html and "rs@example.com" not in html)
