"""
Manager portal — data layer
---------------------------
Everything the team-manager portal needs from Google Sheets, kept apart from
sheets.py so the big file stays untouched.

Two new tabs live on the PRIVATE control sheet (they are created, with headers,
the first time they're needed):

  Manager Access   one row per team:  Division | Team | Manager Name |
                   Manager Email | Manager Code
                   Tom fills in the email and code. A manager signs in with
                   BOTH; a row with a blank email or code never matches.

  Lineups          one row per player per game:
                   Game | Division | Team | Date | Time | Opponent | Bat # |
                   Player | Position | Status | Sub | Saved At

Rosters, schedule and teams are NOT stored here — they're read from the
existing league data (sheets.league_season), so the portal always matches the
rest of the site.
"""

import hashlib
import hmac
import re
import time
import datetime

import sheets

ACCESS_TAB = "Manager Access"
ACCESS_HEADERS = ["Division", "Team", "Manager Name", "Manager Email", "Manager Code"]
LINEUP_TAB = "Lineups"
LINEUP_HEADERS = ["Game", "Division", "Team", "Date", "Time", "Opponent",
                  "Bat #", "Player", "Position", "Status", "Sub", "Saved At"]

# The positions in the drop-down: 4 outfielders, pitcher, catcher and 5
# infielders (11 in the field), plus Extra Hitter for players who bat but do
# not field. Change this list and every page follows.
POSITIONS = [
    ("P", "Pitcher"),
    ("C", "Catcher"),
    ("1B", "First base"),
    ("2B", "Second base"),
    ("3B", "Third base"),
    ("SS", "Shortstop"),
    ("SF", "Short fielder (5th infielder)"),
    ("LF", "Left field"),
    ("LCF", "Left-center field"),
    ("RCF", "Right-center field"),
    ("RF", "Right field"),
    ("EH", "Extra hitter (bats only)"),
]
POSITION_CODES = [code for code, _ in POSITIONS]

_ACCESS_TTL = 60  # seconds — a changed code takes effect within a minute
_access_cache = {"rows": None, "ts": 0.0}


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def configured():
    return bool(sheets.CONTROL_SHEET_ID and sheets._SA_JSON)


def _norm_email(s):
    return str(s or "").strip().lower()


def _norm_code(s):
    """Capitals and spaces don't matter: 'Aces 42' == 'aces42'."""
    return "".join(str(s or "").split()).lower()


def _same(a, b):
    return hmac.compare_digest(str(a).encode("utf-8"), str(b).encode("utf-8"))


def _same_team(a, b):
    return sheets._squash(a) == sheets._squash(b)


def code_fingerprint(secret_key, email, code):
    """A one-way stamp of an email + code, kept in the manager's session cookie
    instead of the code itself. Changing the code in the sheet changes what the
    sheet's stamp would be, which signs the old session out."""
    msg = (_norm_email(email) + "\n" + _norm_code(code)).encode("utf-8")
    return hmac.new(str(secret_key).encode("utf-8"), msg, hashlib.sha256).hexdigest()


# ---------------------------------------------------------------------------
# Sheet access (the only functions that touch Google — tests replace these)
# ---------------------------------------------------------------------------
def _access_seed():
    """First-time rows for the Manager Access tab: every team and its manager's
    NAME (from the Players tab), with email and code left for Tom to fill in."""
    seed = []
    try:
        rosters = sheets.league_season().get("rosters", {})
        for div in ("RED", "WHITE", "BLUE"):
            for t in rosters.get(div, []):
                seed.append([div, t.get("team", ""), t.get("manager", ""), "", ""])
    except Exception:
        pass
    return seed


def _read_access_rows():
    """Raw rows of the Manager Access tab (header first). Creates the tab the
    first time. Raises if the sheet can't be reached."""
    return sheets._control_tab_rows(ACCESS_TAB, ACCESS_HEADERS, _access_seed())


def _read_lineup_rows():
    """Raw rows of the Lineups tab (header first). Creates it the first time."""
    return sheets._control_tab_rows(LINEUP_TAB, LINEUP_HEADERS, [])


def _write_lineup_rows(game_key, team, new_rows):
    """Replace this team's saved rows for one game with `new_rows`.
    The old rows are deleted first and the new ones appended, so a save never
    leaves two copies behind."""
    import gspread
    sh = sheets._control_sheet(readonly=False)
    try:
        ws = sh.worksheet(LINEUP_TAB)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=LINEUP_TAB, rows=1000, cols=len(LINEUP_HEADERS))
        ws.update([LINEUP_HEADERS], "A1")
    values = ws.get_all_values()
    doomed = [i + 1 for i, r in enumerate(values[1:], start=1)
              if len(r) > 2 and r[0] == game_key and _same_team(r[2], team)]
    # Delete bottom-up, a run of neighbouring rows at a time.
    runs = []
    for n in doomed:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    for start, end in reversed(runs):
        ws.delete_rows(start, end)
    if new_rows:
        ws.append_rows(new_rows, value_input_option="RAW")


# ---------------------------------------------------------------------------
# Sign-in
# ---------------------------------------------------------------------------
def access_entries(force=False):
    """[{division, team, name, email, code}] from the Manager Access tab,
    cached for a minute. If Google hiccups the last good copy is kept."""
    now = time.time()
    with sheets._lock:
        if (not force and _access_cache["rows"] is not None
                and now - _access_cache["ts"] < _ACCESS_TTL):
            return _access_cache["rows"]
    try:
        rows = _read_access_rows()
    except Exception:
        return _access_cache["rows"] or []
    out = []
    hi = None
    for i, r in enumerate(rows):
        low = [sheets._clean(c).lower() for c in r]
        if "team" in low and "manager email" in low:
            hi = i
            cols = {n: ci for ci, n in enumerate(low)}
            break
    if hi is not None:
        read = sheets._row_reader(cols)
        for r in rows[hi + 1:]:
            g = read(r)
            out.append({"division": sheets._norm_div(g("division")),
                        "team": g("team"), "name": g("manager name"),
                        "email": _norm_email(g("manager email")),
                        "code": _norm_code(g("manager code"))})
    with sheets._lock:
        _access_cache["rows"] = out
        _access_cache["ts"] = now
    return out


def find_manager(email, code):
    """The access entry whose email AND code both match, else None. A blank
    email, code, division or team on the sheet never matches anything."""
    e, c = _norm_email(email), _norm_code(code)
    if not e or not c:
        return None
    found = None
    for ent in access_entries():
        if not (ent["email"] and ent["code"] and ent["division"] and ent["team"]):
            continue
        # Compare every row (no early exit) so timing doesn't hint at a hit.
        if _same(ent["email"], e) & _same(ent["code"], c) and found is None:
            found = ent
    return found


# ---------------------------------------------------------------------------
# Teams, rosters, subs and games
# ---------------------------------------------------------------------------
def team_roster(division, team):
    """[{name, position}] for one team, in the roster's usual order."""
    for t in sheets.league_season().get("rosters", {}).get(division, []):
        if _same_team(t.get("team"), team):
            return [{"name": p["name"], "position": p.get("position", "")}
                    for p in t.get("players", [])]
    return []


def sub_pool(division, team):
    """Everyone on the OTHER teams of this division, grouped by team:
    [{team, players:[name,...]}]. Anyone already on this team is left out."""
    mine = {p["name"].lower() for p in team_roster(division, team)}
    pool = []
    for t in sheets.league_season().get("rosters", {}).get(division, []):
        if _same_team(t.get("team"), team):
            continue
        names = [p["name"] for p in t.get("players", [])
                 if p["name"].lower() not in mine]
        if names:
            pool.append({"team": t.get("team", ""), "players": names})
    return pool


def game_token(division, game):
    """A short, URL-safe id for a scheduled game (the same game always gives
    the same id, as long as its date, time and teams stay as scheduled)."""
    return hashlib.sha1(game_key(division, game).encode("utf-8")).hexdigest()[:12]


def game_key(division, game):
    return "|".join([division, game.get("date", ""), game.get("time", ""),
                     game.get("home", ""), game.get("away", "")])


def team_games(division, team, today=None):
    """This team's games that are still to be played, soonest first. Each is
    the schedule row plus: token, opponent, is_home."""
    today = today or datetime.datetime.now(sheets._EASTERN).date()
    games = [g for g in sheets.league_season().get("schedule", [])
             if g.get("division") == division
             and (_same_team(g.get("home"), team) or _same_team(g.get("away"), team))]
    games.sort(key=sheets.game_sort_key)
    out = []
    for g in games:
        if g.get("called_off"):
            continue
        if g.get("score_home", "") != "" and g.get("score_away", "") != "":
            continue                       # already played and scored
        key = sheets.game_sort_key(g)
        if key[0] == 0 and key[1].date() < today:
            continue                       # date has passed
        is_home = _same_team(g.get("home"), team)
        out.append(dict(g, token=game_token(division, g), is_home=is_home,
                        opponent=g.get("away") if is_home else g.get("home")))
    return out


def find_game(division, team, token):
    for g in team_games(division, team):
        if g["token"] == token:
            return g
    return None


# ---------------------------------------------------------------------------
# Saved lineups
# ---------------------------------------------------------------------------
def _lineup_records(team):
    """Every saved row for this team as dicts (all games)."""
    try:
        rows = _read_lineup_rows()
    except Exception:
        return []
    if not rows:
        return []
    cols = {sheets._clean(c).lower(): i for i, c in enumerate(rows[0])}
    read = sheets._row_reader(cols)
    out = []
    for r in rows[1:]:
        g = read(r)
        if not g("game") or not _same_team(g("team"), team):
            continue
        out.append({"game": g("game"), "bat": g("bat #"), "name": g("player"),
                    "pos": g("position"), "status": g("status").upper(),
                    "sub": g("sub").lower() in ("yes", "y", "true"),
                    "saved_at": g("saved at")})
    return out


def _ordered(records):
    """IN players by batting number, then OUT players in saved order."""
    ins = [r for r in records if r["status"] == "IN"]
    ins.sort(key=lambda r: int(r["bat"]) if str(r["bat"]).isdigit() else 999)
    return ins + [r for r in records if r["status"] != "IN"]


def saved_game_keys(team):
    """{game_key: number of players IN} for every game this team has saved."""
    out = {}
    for r in _lineup_records(team):
        out.setdefault(r["game"], 0)
        if r["status"] == "IN":
            out[r["game"]] += 1
    return out


def saved_lineup(division, team, game):
    """This game's saved lineup as [{name,pos,status,sub}], or None."""
    key = game_key(division, game)
    recs = [r for r in _lineup_records(team) if r["game"] == key]
    return _ordered(recs) if recs else None


def latest_lineup(team):
    """The team's most recently saved lineup from ANY game (subs removed) — the
    starting point offered for a game with nothing saved yet. None if never."""
    recs = _lineup_records(team)
    if not recs:
        return None
    newest = max(recs, key=lambda r: r["saved_at"])["game"]
    return _ordered([r for r in recs if r["game"] == newest and not r["sub"]]) or None


def editor_rows(division, team, game):
    """The rows to show on the lineup page, in batting order, each
    {name, pos, status, sub}. Saved lineup first; otherwise last game's; otherwise
    the roster. Players added to the roster since are added at the bottom as IN."""
    roster = team_roster(division, team)
    on_roster = {p["name"].lower(): p for p in roster}
    base = saved_lineup(division, team, game)
    if base is None:
        base = latest_lineup(team)
    rows, seen = [], set()
    for r in base or []:
        k = r["name"].lower()
        if k in seen or (not r["sub"] and k not in on_roster):
            continue            # left the roster since
        seen.add(k)
        rows.append({"name": r["name"], "pos": r["pos"], "status": r["status"] or "IN",
                     "sub": bool(r["sub"])})
    for p in roster:
        if p["name"].lower() not in seen:
            pos = p["position"].upper() if p["position"].upper() in POSITION_CODES else ""
            rows.append({"name": p["name"], "pos": pos, "status": "IN", "sub": False})
    return rows


def clean_lineup(division, team, names, positions, statuses):
    """Check the submitted lineup (three parallel lists, in batting order).
    Returns (entries, problems, warnings). `problems` stop the save; `warnings`
    are shown but don't. Entries are [{name,pos,status,sub}] with names taken
    from the official roster/sub pool, never from what the browser sent."""
    roster = {p["name"].lower(): p["name"] for p in team_roster(division, team)}
    pool = {n.lower(): n for t in sub_pool(division, team) for n in t["players"]}
    entries, problems, warnings, seen = [], [], [], set()
    n = max(len(names), len(positions), len(statuses))
    for i in range(n):
        raw = (names[i] if i < len(names) else "").strip()
        if not raw:
            continue
        k = raw.lower()
        if k in roster:
            name, sub = roster[k], False
        elif k in pool:
            name, sub = pool[k], True
        else:
            problems.append("%s isn't on this team or in the division's sub list." % raw)
            continue
        if k in seen:
            problems.append("%s is listed twice." % name)
            continue
        seen.add(k)
        pos = (positions[i] if i < len(positions) else "").strip().upper()
        if pos and pos not in POSITION_CODES:
            problems.append("%s has an unknown position." % name)
            continue
        status = "OUT" if (statuses[i] if i < len(statuses) else "IN").upper() == "OUT" else "IN"
        entries.append({"name": name, "pos": pos if status == "IN" else "",
                        "status": status, "sub": sub})
    ins = [e for e in entries if e["status"] == "IN"]
    if not ins:
        problems.append("Mark at least one player as playing (IN).")
    taken = {}
    for e in ins:
        if not e["pos"]:
            warnings.append("%s has no position yet." % e["name"])
        elif e["pos"] != "EH":
            taken.setdefault(e["pos"], []).append(e["name"])
    for pos, who in taken.items():
        if len(who) > 1:
            warnings.append("Two players are at %s: %s." % (pos, " and ".join(who)))
    # IN players first (that is the batting order), OUT players after.
    entries = ins + [e for e in entries if e["status"] != "IN"]
    return entries, problems, warnings


def save_lineup(division, team, game, entries):
    """Write the lineup for one game, replacing anything saved before."""
    key = game_key(division, game)
    stamp = datetime.datetime.now(sheets._EASTERN).strftime("%Y-%m-%d %H:%M:%S")
    rows, bat = [], 0
    for e in entries:
        if e["status"] == "IN":
            bat += 1
        rows.append([key, division, team, game.get("date", ""), game.get("time", ""),
                     game.get("opponent", ""),
                     bat if e["status"] == "IN" else "",
                     e["name"], e["pos"], e["status"],
                     "Yes" if e["sub"] else "", stamp])
    _write_lineup_rows(key, team, rows)
    return len(rows)
