"""
Manager portal — data layer
---------------------------
Everything the team-manager portal needs from Google Sheets, kept apart from
sheets.py so the big file stays untouched.

Who is a manager comes from the Players tab the site already reads: the
player with a mark (an X) in the "Manager" column is that team's manager. A
manager signs in with their LAST NAME and their TEAM, which must match that
marked player. There is no separate list of passwords to keep up.

One new tab lives on the PRIVATE control sheet (created, with headers, the
first time it's needed):

  Lineups          one row per player per game:
                   Game | Division | Team | Date | Time | Opponent | Bat # |
                   Player | Position | Status | Sub | Saved At

  Game Stats       one row per player per game, entered by the manager after
                   the game (the numbers off the printed score sheet):
                   Game | Division | Team | Date | Opponent | Player | AB | R |
                   H | 2B | 3B | HR | RBI | BB | Saved At
                   Season and team totals are simply these rows added up.

Rosters, schedule and teams are NOT stored here — they're read from the
existing league data (sheets.league_season), so the portal always matches the
rest of the site.
"""

import hashlib
import hmac
import re
import datetime

import sheets

LINEUP_TAB = "Lineups"
LINEUP_HEADERS = ["Game", "Division", "Team", "Date", "Time", "Opponent",
                  "Bat #", "Player", "Position", "Status", "Sub", "Saved At"]

# The positions in the drop-down: 4 outfielders, pitcher, catcher and 5
# infielders (11 in the field), plus Extra Hitter for players who bat but do
# not field. Change this list and every page follows.
STAT_TAB = "Game Stats"
STAT_HEADERS = ["Game", "Division", "Team", "Date", "Opponent", "Player",
                "AB", "R", "H", "2B", "3B", "HR", "RBI", "BB", "Saved At"]
# (key, column label) in the same order as the printed score sheet.
STAT_FIELDS = [("ab", "AB"), ("r", "R"), ("h", "H"), ("b2", "2B"),
               ("b3", "3B"), ("hr", "HR"), ("rbi", "RBI"), ("bb", "BB")]
STAT_MAX = 99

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


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def configured():
    return bool(sheets.CONTROL_SHEET_ID and sheets._SA_JSON)


def _norm_name(s):
    """Capitals, spaces, dots and dashes don't matter: 'De Luca' == 'deluca'."""
    return re.sub(r"[^a-z0-9]", "", str(s or "").lower())


def _same(a, b):
    return hmac.compare_digest(str(a).encode("utf-8"), str(b).encode("utf-8"))


def _same_team(a, b):
    return sheets._squash(a) == sheets._squash(b)


# ---------------------------------------------------------------------------
# Sheet access (the only functions that touch Google — tests replace these)
# ---------------------------------------------------------------------------
def _read_lineup_rows():
    """Raw rows of the Lineups tab (header first). Creates it the first time."""
    return sheets._control_tab_rows(LINEUP_TAB, LINEUP_HEADERS, [])


def _replace_rows(tab, headers, game_key, team, new_rows):
    """In `tab`, replace this team's rows for one game with `new_rows`.
    The old rows are deleted first and the new ones appended, so a save never
    leaves two copies behind. (Game is column A, Team is column C.)"""
    import gspread
    sh = sheets._control_sheet(readonly=False)
    try:
        ws = sh.worksheet(tab)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=tab, rows=1000, cols=len(headers))
        ws.update([headers], "A1")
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


def _write_lineup_rows(game_key, team, new_rows):
    _replace_rows(LINEUP_TAB, LINEUP_HEADERS, game_key, team, new_rows)


def _read_stat_rows():
    """Raw rows of the Game Stats tab (header first). Creates it the first time."""
    return sheets._control_tab_rows(STAT_TAB, STAT_HEADERS, [])


def _write_stat_rows(game_key, team, new_rows):
    _replace_rows(STAT_TAB, STAT_HEADERS, game_key, team, new_rows)


# ---------------------------------------------------------------------------
# Sign-in (last name + team, checked against the Manager column)
# ---------------------------------------------------------------------------
def manager_teams():
    """Every team that has a manager marked on the Players tab, for the
    sign-in drop-down: [{division, team, managers:[{name, last}]}]."""
    out = []
    rosters = sheets.league_season().get("rosters", {})
    for div in ("RED", "WHITE", "BLUE"):
        for t in rosters.get(div, []):
            mgrs = [{"name": p["name"],
                     "last": p.get("last") or p["name"].split()[-1]}
                    for p in t.get("players", []) if p.get("is_manager")]
            if mgrs:
                out.append({"division": div, "team": t.get("team", ""),
                            "managers": mgrs})
    return out


def find_manager(last_name, division, team):
    """{division, team, name} when this last name belongs to a player marked as
    manager on that team, else None. Reads the live (briefly cached) roster, so
    taking the X off someone locks them out within a minute or so."""
    want = _norm_name(last_name)
    if not want:
        return None
    found = None
    for t in manager_teams():
        if t["division"] != division or not _same_team(t["team"], team):
            continue
        for m in t["managers"]:
            # Check every manager (no early exit) so timing gives nothing away.
            if _same(_norm_name(m["last"]), want) and found is None:
                found = {"division": t["division"], "team": t["team"],
                         "name": m["name"]}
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


def team_games(division, team, today=None, earlier=False):
    """This team's games, each the schedule row plus: token, opponent, is_home.
    Default: games still to be played, soonest first. With earlier=True: the
    games that are over (date passed or score entered), most recent first.
    Cancelled / postponed games are in neither list."""
    today = today or datetime.datetime.now(sheets._EASTERN).date()
    games = [g for g in sheets.league_season().get("schedule", [])
             if g.get("division") == division
             and (_same_team(g.get("home"), team) or _same_team(g.get("away"), team))]
    games.sort(key=sheets.game_sort_key)
    out = []
    for g in games:
        if g.get("called_off"):
            continue
        over = g.get("score_home", "") != "" and g.get("score_away", "") != ""
        key = sheets.game_sort_key(g)
        if key[0] == 0 and key[1].date() < today:
            over = True                    # date has passed
        if over != earlier:
            continue
        is_home = _same_team(g.get("home"), team)
        out.append(dict(g, token=game_token(division, g), is_home=is_home,
                        opponent=g.get("away") if is_home else g.get("home")))
    if earlier:
        out.reverse()
    return out


def find_game(division, team, token):
    """One of this team's games (upcoming or already played) by its id."""
    for earlier in (False, True):
        for g in team_games(division, team, earlier=earlier):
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


# ---------------------------------------------------------------------------
# Game stats (entered after the game) and season totals
# ---------------------------------------------------------------------------
def _stat_records(team):
    """Every saved stat row for this team as dicts (all games)."""
    try:
        rows = _read_stat_rows()
    except Exception:
        return []
    if not rows:
        return []
    cols = {sheets._clean(c).lower(): i for i, c in enumerate(rows[0])}
    read = sheets._row_reader(cols)
    out = []
    for r in rows[1:]:
        g = read(r)
        if not g("game") or not g("player") or not _same_team(g("team"), team):
            continue
        rec = {"game": g("game"), "name": g("player"), "date": g("date"),
               "opponent": g("opponent")}
        for key, label in STAT_FIELDS:
            v = g(label.lower())
            rec[key] = int(v) if v.isdigit() else 0
        out.append(rec)
    return out


def saved_stat_counts(team):
    """{game_key: number of players with stats saved} for this team."""
    out = {}
    for r in _stat_records(team):
        out[r["game"]] = out.get(r["game"], 0) + 1
    return out


def saved_stats(division, team, game):
    """{player name lowercased: {ab, r, ...}} already saved for this game."""
    key = game_key(division, game)
    return {r["name"].lower(): r for r in _stat_records(team) if r["game"] == key}


def clean_stats(batters, form):
    """Check the submitted numbers. `batters` are the saved lineup's IN players
    (the only people stats can be entered for); `form` maps each field to a list,
    parallel to form['name']. Returns (rows, problems) where rows are
    [{name, ab, r, ...}] in batting order. Blank means 0."""
    names = form.get("name", [])
    allowed = {b["name"].lower(): b["name"] for b in batters}
    got, problems = {}, []
    for i, raw in enumerate(names):
        k = raw.strip().lower()
        if k not in allowed:
            problems.append("%s isn't in this game's lineup." % raw.strip())
            continue
        who, row = allowed[k], {}
        for key, label in STAT_FIELDS:
            vals = form.get(key, [])
            txt = (vals[i] if i < len(vals) else "").strip() or "0"
            if not txt.isdigit() or int(txt) > STAT_MAX:
                problems.append("%s: %s must be a whole number from 0 to %d." % (who, label, STAT_MAX))
                row[key] = 0
            else:
                row[key] = int(txt)
        if row["h"] > row["ab"]:
            problems.append("%s: hits (%d) can't be more than at-bats (%d)." % (who, row["h"], row["ab"]))
        if row["b2"] + row["b3"] + row["hr"] > row["h"]:
            problems.append("%s: doubles + triples + home runs can't be more than hits." % who)
        got[who.lower()] = dict(row, name=who)
    rows = []
    for b in batters:          # keep batting order; a missing player counts as zeros
        rows.append(got.get(b["name"].lower())
                    or dict({k: 0 for k, _ in STAT_FIELDS}, name=b["name"]))
    return rows, problems


def stat_warnings(rows, game):
    """Gentle checks that never block a save."""
    out = []
    runs = sum(r["r"] for r in rows)
    mine = game.get("score_home") if game.get("is_home") else game.get("score_away")
    if str(mine or "").isdigit() and int(mine) != runs:
        out.append("The runs you entered add up to %d, but the final score on "
                   "the website shows %s for your team." % (runs, mine))
    return out


def save_stats(division, team, game, rows):
    """Write the stats for one game, replacing anything saved before."""
    key = game_key(division, game)
    stamp = datetime.datetime.now(sheets._EASTERN).strftime("%Y-%m-%d %H:%M:%S")
    out = [[key, division, team, game.get("date", ""), game.get("opponent", ""),
            r["name"]] + [r[k] for k, _ in STAT_FIELDS] + [stamp] for r in rows]
    _write_stat_rows(key, team, out)
    return len(out)


def _avg(h, ab):
    if not ab:
        return "—"
    v = "%.3f" % (h / ab)
    return v[1:] if v.startswith("0") else v      # .333, but 1.000


def team_totals(team):
    """Season totals for one team's players, built from the saved games:
    ([{name, g, ab, r, h, b2, b3, hr, rbi, bb, avg}], team_row). Best batting
    average first (players without an at-bat last)."""
    recs = _stat_records(team)
    by = {}
    for r in recs:
        p = by.setdefault(r["name"].lower(), dict({k: 0 for k, _ in STAT_FIELDS},
                                                  name=r["name"], g=0))
        p["g"] += 1
        for k, _ in STAT_FIELDS:
            p[k] += r[k]
    rows = list(by.values())
    for p in rows:
        p["avg"] = _avg(p["h"], p["ab"])
    rows.sort(key=lambda p: (-(p["h"] / p["ab"]) if p["ab"] else 1, -p["ab"], p["name"]))
    total = dict({k: sum(p[k] for p in rows) for k, _ in STAT_FIELDS},
                 name="Team", g=len({r["game"] for r in recs}))
    total["avg"] = _avg(total["h"], total["ab"])
    return rows, total
