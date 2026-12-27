"""
Manager portal — data layer
---------------------------
Everything the team-manager portal needs from Google Sheets, kept apart from
sheets.py so the big file stays untouched.

Who is a manager comes from the Players tab the site already reads: the
player with a mark (an X) in the "Manager" column is that team's manager. A
manager signs in with their LAST NAME, their TEAM and their EMAIL ADDRESS. The
name and team must match that marked player, and the email must match the one on
file for that player in the JSSA Players tab. There is no separate list of
passwords to keep up.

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

  Player Links     one private, unguessable link per player so a player can see
                   their OWN stats: Key | Division | Team | Player | Token | Created

  Leaders Hidden   players a manager has chosen NOT to show on the public
                   League Leaders page: Key | Division | Team | Player | Saved At

Rosters, schedule and teams are NOT stored here — they're read from the
existing league data (sheets.league_season), so the portal always matches the
rest of the site.
"""

import hashlib
import hmac
import re
import secrets
import datetime
import time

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

LINK_TAB = "Player Links"
LINK_HEADERS = ["Key", "Division", "Team", "Player", "Token", "Created"]

HIDDEN_TAB = "Leaders Hidden"
HIDDEN_HEADERS = ["Key", "Division", "Team", "Player", "Saved At"]
HIDDEN_KEY = "hidden"            # sits in column A so the shared row-replacer works

# League leaders: what is ranked, how many places are shown, and how many
# at-bats per team game a hitter needs to be in the batting-average race.
LEADER_CATEGORIES = [("avg", "Batting Average"), ("h", "Hits"), ("hr", "Home Runs"),
                     ("rbi", "RBI"), ("r", "Runs Scored"), ("b2", "Doubles")]
LEADERS_TOP_N = 5
QUALIFY_AB_PER_GAME = 1.5

POSITIONS = [
    ("P", "Pitcher"),
    ("C", "Catcher"),
    ("1B", "First base"),
    ("2B", "Second base"),
    ("3B", "Third base"),
    ("SS", "Shortstop"),
    ("MF", "Midfielder"),
    ("LF", "Left field"),
    ("LCF", "Left-center field"),
    ("RCF", "Right-center field"),
    ("RF", "Right field"),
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


def all_teams():
    """Every team in the league (manager or not): [{division, team}], for the
    commissioner page."""
    out = []
    rosters = sheets.league_season().get("rosters", {})
    for div in ("RED", "WHITE", "BLUE"):
        for t in rosters.get(div, []):
            if t.get("team"):
                out.append({"division": div, "team": t["team"]})
    return out


def find_manager(last_name, division, team):
    """{division, team, name} when this last name belongs to a player marked as
    manager on that team, else None (the honor system: no password or email).
    Reads the live (briefly cached) rosters,
    so taking the X off someone locks them out within a minute or so."""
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


def all_roster_players():
    """Every player on a current-season team roster, across all divisions, for
    the Practice Area's "pick a player" box: [{name, team, division}], sorted
    by last name then first. Anyone not on a roster (a pickup-game guest, say)
    just gets typed in instead -- this only offers names already on file."""
    out = []
    rosters = sheets.league_season().get("rosters", {})
    for div in ("RED", "WHITE", "BLUE"):
        for t in rosters.get(div, []):
            team = t.get("team", "")
            for p in t.get("players", []):
                name = (p.get("name") or "").strip()
                if name:
                    out.append({"name": name, "team": team, "division": div})
    out.sort(key=lambda r: (r["name"].rsplit(" ", 1)[-1].lower(), r["name"].lower()))
    return out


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


def opponent_lineup(division, team, game):
    """The OTHER team's saved lineup for this same game, or None if they
    haven't saved one yet. `game` is one of this team's own game dicts (it
    already carries `opponent`), so the game_key lines up for both sides."""
    return saved_lineup(division, game.get("opponent", ""), game)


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
        pos = {"SF": "MF", "EH": ""}.get(pos, pos)      # older saved lineups
        if pos and pos not in POSITION_CODES:
            problems.append("%s has an unknown position." % name)
            continue
        status = "OUT" if (statuses[i] if i < len(statuses) else "IN").upper() == "OUT" else "IN"
        entries.append({"name": name, "pos": pos if status == "IN" else "",
                        "status": status, "sub": sub})
    ins = [e for e in entries if e["status"] == "IN"]
    if not ins:
        problems.append("Mark at least one player as playing (IN).")
    for e in ins:        # the same position may be used more than once
        if not e["pos"]:
            warnings.append("%s has no position yet." % e["name"])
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
class _StatReadError(Exception):
    """The stats (or the schedule they are checked against) couldn't be read."""


_stat_last = {}                 # (team, current_only) -> last good result
_stat_health = {"ok": True}


def stats_read_ok():
    """False when the most recent stats read failed and older numbers are being shown."""
    return _stat_health["ok"]


def _stat_records(team=None, current_only=False):
    """Same as _stat_records_fresh, but if the sheet (or the schedule) can't be read
    just now, show the last numbers that were read instead of pretending nobody has
    any stats, and remember that the read failed (stats_read_ok)."""
    k = (str(team).lower() if team is not None else None, bool(current_only))
    try:
        out = _stat_records_fresh(team, current_only)
    except _StatReadError:
        _stat_health["ok"] = False
        return list(_stat_last.get(k, []))
    _stat_health["ok"] = True
    _stat_last[k] = out
    return list(out)


def _stat_records_fresh(team=None, current_only=False):
    """Saved stat rows as dicts: one team's (team=...) or everyone's. With
    current_only=True, only games that are on the CURRENT schedule count, so
    replacing the schedule for a new season starts the totals fresh with
    nothing to reset (last season's rows stay in the sheet). That option is for
    the season numbers, so it also leaves out a game where one of the team's
    numbers are ALL zero (stats opened and zeroed out): that isn't a game played."""
    try:
        rows = _read_stat_rows()
    except Exception:
        raise _StatReadError()
    if not rows:
        return []
    keep = None
    if current_only:
        keep = {game_key(g.get("division", ""), g)
                for g in sheets.league_season().get("schedule", [])}
        if not keep:
            raise _StatReadError()          # no schedule loaded: can't tell this season's games
    cols = {sheets._clean(c).lower(): i for i, c in enumerate(rows[0])}
    read = sheets._row_reader(cols)
    out = []
    for r in rows[1:]:
        g = read(r)
        if not g("game") or not g("player"):
            continue
        if team is not None and not _same_team(g("team"), team):
            continue
        if keep is not None and g("game") not in keep:
            continue
        rec = {"game": g("game"), "name": g("player"), "date": g("date"),
               "opponent": g("opponent"), "team": g("team"),
               "division": sheets._norm_div(g("division"))}
        for key, label in STAT_FIELDS:
            v = g(label.lower())
            rec[key] = int(v) if v.isdigit() else 0
        out.append(rec)
    if current_only:
        out = drop_empty_games(out)
    return out


def drop_empty_games(recs):
    """Leave out every row of a (team, game) whose numbers are all zero."""
    total = {}
    for r in recs:
        k = (r["division"], sheets._squash(r["team"]), r["game"])
        total[k] = total.get(k, 0) + sum(r[f] for f, _ in STAT_FIELDS)
    return [r for r in recs if total[(r["division"], sheets._squash(r["team"]), r["game"])] > 0]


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


def saved_stamp(division, team, game):
    """The 'Saved At' time on this game's saved stats ("" if none yet). The live
    scorebook uses it to notice that another phone saved the same game."""
    key = game_key(division, game)
    try:
        rows = _read_stat_rows()
    except Exception:
        return ""
    if not rows:
        return ""
    head = [sheets._clean(c).lower() for c in rows[0]]
    if "game" not in head or "team" not in head or "saved at" not in head:
        return ""
    gi, ti, si = head.index("game"), head.index("team"), head.index("saved at")
    best = ""
    for r in rows[1:]:
        if len(r) > max(gi, ti, si) and r[gi] == key and _same_team(r[ti], team):
            best = max(best, str(r[si]))
    return best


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
    recs = _stat_records(team, current_only=True)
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


# ---------------------------------------------------------------------------
# League leaders (public page) and who a manager has chosen to hide
# ---------------------------------------------------------------------------
def _read_hidden_rows():
    return sheets._control_tab_rows(HIDDEN_TAB, HIDDEN_HEADERS, [])


def _write_hidden_rows(team, new_rows):
    _replace_rows(HIDDEN_TAB, HIDDEN_HEADERS, HIDDEN_KEY, team, new_rows)


def _hidden_records():
    try:
        rows = _read_hidden_rows()
    except Exception:
        return []
    if not rows:
        return []
    cols = {sheets._clean(c).lower(): i for i, c in enumerate(rows[0])}
    read = sheets._row_reader(cols)
    out = []
    for r in rows[1:]:
        g = read(r)
        if g("key") == HIDDEN_KEY and g("player"):
            out.append({"team": g("team"), "name": g("player")})
    return out


def hidden_names(team=None):
    """Lowercased names a manager has hidden from the public leaders page: this
    team's (team=...) or, for the public page, everyone's. If ANY team's manager
    has hidden a player, that player stays hidden."""
    return {h["name"].lower() for h in _hidden_records()
            if team is None or _same_team(h["team"], team)}


def save_hidden(division, team, roster_names, shown_names):
    """Hide every roster player the manager did NOT leave ticked. Replaces this
    team's previous choices."""
    shown = {n.strip().lower() for n in shown_names}
    stamp = datetime.datetime.now(sheets._EASTERN).strftime("%Y-%m-%d %H:%M:%S")
    rows = [[HIDDEN_KEY, division, team, n, stamp]
            for n in roster_names if n.lower() not in shown]
    _write_hidden_rows(team, rows)
    return len(rows)


_leaders_cache = {"data": None, "ts": 0.0}
_LEADERS_TTL = 60


def _rank(entries, top_n):
    """Sort best-first and number the places. Ties share a place, and everyone
    tied at the last shown place stays on the list, but a pile of ties can't
    make a card endless: past top_n + 2 names the last tied group is dropped and
    reported instead. Returns (rows, more) where more is None or
    {"count": n, "rank": place-or-None} for the people left off.
    entries: [(sortvalue, shownvalue, name, team)]."""
    entries = sorted(entries, key=lambda e: (-e[0], e[2]))
    rows = []
    for e in entries:
        place = 1 + sum(1 for o in entries if o[0] > e[0])
        if place > top_n:
            break
        rows.append({"rank": place, "name": e[2], "team": e[3], "value": e[1]})
    more, dropped_n, ranks = None, 0, set()
    cap = top_n + 2
    while len(rows) > cap:
        last = rows[-1]["rank"]
        dropped = [r for r in rows if r["rank"] == last]
        rows = [r for r in rows if r["rank"] != last]
        dropped_n += len(dropped)
        ranks.add(last)
    if dropped_n:
        more = {"count": dropped_n, "rank": ranks.pop() if len(ranks) == 1 else None}
    return rows, more


def compute_leaders(rosters, recs, hidden, top_n=None):
    """The leaders maths on its own, with no sheet access: give it the rosters
    ({DIV: [{team, players:[{name}]}]}), the stat rows (as _stat_records makes
    them) and the set of hidden names, and it returns
        {DIV: {"teams": [team,...], "games": n, "has_data": bool,
               "categories": [{key,label,rows:[{rank,name,team,value}],more}],
               "team_best": [{team, names, value}]}}
    Batting average needs QUALIFY_AB_PER_GAME at-bats per game the player's team
    has played (so a one-at-bat 1.000 doesn't top the list). The real page and the
    sample page both use this, so the sample shows exactly what the real one will."""
    top_n = top_n or LEADERS_TOP_N
    out = {}
    for div in ("RED", "WHITE", "BLUE"):
        teams = [t.get("team", "") for t in rosters.get(div, [])]
        home = {}                                   # player -> roster team
        for t in rosters.get(div, []):
            for p in t.get("players", []):
                home.setdefault(p["name"].lower(), t.get("team", ""))
        mine = [r for r in recs if r["division"] == div and r["name"].lower() not in hidden]
        # How many games each team has played (any stats saved for it).
        played = {}
        for r in recs:
            if r["division"] == div:
                played.setdefault(sheets._squash(r["team"]), set()).add(r["game"])
        agg = {}
        for r in mine:
            a = agg.setdefault(r["name"].lower(), dict({k: 0 for k, _ in STAT_FIELDS},
                                                       name=r["name"], teams={}))
            for k, _ in STAT_FIELDS:
                a[k] += r[k]
            a["teams"][r["team"]] = a["teams"].get(r["team"], 0) + 1
        for a in agg.values():
            a["team"] = home.get(a["name"].lower()) or max(a["teams"], key=a["teams"].get)
            games = len(played.get(sheets._squash(a["team"]), ()))
            a["need"] = -(-int(QUALIFY_AB_PER_GAME * 2 * games) // 2)     # ceil(1.5 x games)
            a["qualified"] = a["ab"] > 0 and a["ab"] >= a["need"]
        cats = []
        for key, label in LEADER_CATEGORIES:
            if key == "avg":
                pool = [(a["h"] / a["ab"], _avg(a["h"], a["ab"]), a["name"], a["team"])
                        for a in agg.values() if a["qualified"] and a["h"] > 0]
            else:
                pool = [(a[key], a[key], a["name"], a["team"])
                        for a in agg.values() if a[key] > 0]
            rows_, more_ = _rank(pool, top_n)
            cats.append({"key": key, "label": label, "rows": rows_, "more": more_})
        best = []
        for t in teams:
            ours = [a for a in agg.values() if _same_team(a["team"], t)
                    and a["qualified"] and a["h"] > 0]
            if not ours:
                continue
            top = max(a["h"] / a["ab"] for a in ours)
            names = sorted(a["name"] for a in ours if a["h"] / a["ab"] == top)
            lead = next(a for a in ours if a["name"] == names[0])
            best.append({"team": t, "names": names, "value": _avg(lead["h"], lead["ab"])})
        out[div] = {"teams": teams,
                    "games": max((len(g) for g in played.values()), default=0),
                    "has_data": bool(mine), "categories": cats, "team_best": best}
    return out


def division_leaders(top_n=None):
    """Current-season leaders for the public page, from the saved Game Stats and
    the hidden-players list. Players a manager has hidden are left out. Cached
    for a minute."""
    now = time.time()
    with sheets._lock:
        if _leaders_cache["data"] is not None and now - _leaders_cache["ts"] < _LEADERS_TTL:
            return _leaders_cache["data"]
    out = compute_leaders(sheets.league_season().get("rosters", {}),
                          _stat_records(current_only=True), hidden_names(), top_n)
    with sheets._lock:
        _leaders_cache["data"] = out
        _leaders_cache["ts"] = now
    return out


# ---------------------------------------------------------------------------
# Private player links: each player's own stats page, reachable only by an
# unguessable link their manager gives them
# ---------------------------------------------------------------------------
def _read_link_rows():
    return sheets._control_tab_rows(LINK_TAB, LINK_HEADERS, [])


def _append_link_rows(new_rows):
    """Add rows to the Player Links tab (creating it if needed) in one call."""
    import gspread
    sh = sheets._control_sheet(readonly=False)
    try:
        ws = sh.worksheet(LINK_TAB)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=LINK_TAB, rows=1000, cols=len(LINK_HEADERS))
        ws.update([LINK_HEADERS], "A1")
    ws.append_rows(new_rows, value_input_option="RAW")


def _replace_link_rows(key, team, new_rows):
    _replace_rows(LINK_TAB, LINK_HEADERS, key, team, new_rows)


_links_cache = {"data": None, "ts": 0.0}
_LINKS_TTL = 60


def _link_key(name):
    return "link:" + str(name).strip().lower()


def _link_records():
    now = time.time()
    with sheets._lock:
        if _links_cache["data"] is not None and now - _links_cache["ts"] < _LINKS_TTL:
            return _links_cache["data"]
    try:
        rows = _read_link_rows()
    except Exception:
        return _links_cache["data"] or []
    out = []
    if rows:
        cols = {sheets._clean(c).lower(): i for i, c in enumerate(rows[0])}
        read = sheets._row_reader(cols)
        for r in rows[1:]:
            g = read(r)
            if g("key").startswith("link:") and g("token") and g("player"):
                out.append({"division": sheets._norm_div(g("division")),
                            "team": g("team"), "name": g("player"),
                            "token": g("token")})
    with sheets._lock:
        _links_cache["data"] = out
        _links_cache["ts"] = now
    return out


def _links_changed():
    with sheets._lock:
        _links_cache["ts"] = 0.0


def team_links(team):
    """{player name lowercased: token} for this team's players."""
    return {r["name"].lower(): r["token"] for r in _link_records()
            if _same_team(r["team"], team)}


def create_links(division, team, roster_names):
    """Give every roster player who doesn't have one a new private link.
    Existing links are left exactly as they are. Returns how many were made."""
    have = team_links(team)
    stamp = datetime.datetime.now(sheets._EASTERN).strftime("%Y-%m-%d %H:%M:%S")
    rows = [[_link_key(n), division, team, n, secrets.token_urlsafe(12), stamp]
            for n in roster_names if n.lower() not in have]
    if rows:
        _append_link_rows(rows)
        _links_changed()
    return len(rows)


def reset_link(division, team, name, roster_names):
    """Replace one player's link with a brand-new one (the old link stops
    working at once). Only for someone on this team's roster."""
    canon = {n.lower(): n for n in roster_names}.get(str(name).strip().lower())
    if not canon:
        return False
    stamp = datetime.datetime.now(sheets._EASTERN).strftime("%Y-%m-%d %H:%M:%S")
    _replace_link_rows(_link_key(canon), team,
                       [[_link_key(canon), division, team, canon,
                         secrets.token_urlsafe(12), stamp]])
    _links_changed()
    return True


def link_owner(token):
    """{division, team, name} for a link token, or None. Tokens are long random
    strings, so a wrong guess is simply 'not found'."""
    token = str(token or "")
    found = None
    for r in _link_records():
        if _same(r["token"], token) and found is None:
            found = {"division": r["division"], "team": r["team"], "name": r["name"]}
    return found


def player_card(name):
    """One player's own season line and game-by-game log (current season):
    ({g, ab, r, h, b2, b3, hr, rbi, bb, avg}, [per-game dicts, newest first])."""
    mine = [r for r in _stat_records(current_only=True)
            if r["name"].lower() == str(name).lower()]
    mine.sort(key=lambda r: sheets.game_sort_key({"date": r["date"]}), reverse=True)
    total = dict({k: sum(r[k] for r in mine) for k, _ in STAT_FIELDS}, g=len(mine))
    total["avg"] = _avg(total["h"], total["ab"])
    games = [dict(r, avg=_avg(r["h"], r["ab"])) for r in mine]
    return total, games


# ---------------------------------------------------------------------------
# Scorekeeper link: one private link per team that lets a helper (a spouse, a
# player who keeps the book) type in game stats, and nothing else
# ---------------------------------------------------------------------------
SCORER_TAB = "Scorekeeper Links"
SCORER_HEADERS = ["Key", "Division", "Team", "Token", "Created"]
_scorer_cache = {"data": None, "ts": 0.0}


def _scorer_key(team):
    return "scorer:" + str(team).strip().lower()


def _scorer_records():
    now = time.time()
    with sheets._lock:
        if _scorer_cache["data"] is not None and now - _scorer_cache["ts"] < _LINKS_TTL:
            return _scorer_cache["data"]
    try:
        rows = sheets._control_tab_rows(SCORER_TAB, SCORER_HEADERS, [])
    except Exception:
        return _scorer_cache["data"] or []
    out = []
    if rows:
        cols = {sheets._clean(c).lower(): i for i, c in enumerate(rows[0])}
        read = sheets._row_reader(cols)
        for r in rows[1:]:
            g = read(r)
            if g("key").startswith("scorer:") and g("token") and g("team"):
                out.append({"division": sheets._norm_div(g("division")),
                            "team": g("team"), "token": g("token")})
    with sheets._lock:
        _scorer_cache["data"] = out
        _scorer_cache["ts"] = now
    return out


def _scorer_changed():
    with sheets._lock:
        _scorer_cache["ts"] = 0.0


def scorer_token(team):
    """This team's scorekeeper token, or ''."""
    for r in _scorer_records():
        if _same_team(r["team"], team):
            return r["token"]
    return ""


def make_scorer_link(division, team):
    """Create the team's scorekeeper link — or replace it with a brand-new one
    (the old link stops working at once)."""
    stamp = datetime.datetime.now(sheets._EASTERN).strftime("%Y-%m-%d %H:%M:%S")
    tok = secrets.token_urlsafe(12)
    _replace_rows(SCORER_TAB, SCORER_HEADERS, _scorer_key(team), team,
                  [[_scorer_key(team), division, team, tok, stamp]])
    _scorer_changed()
    return tok


def turn_off_scorer_link(team):
    _replace_rows(SCORER_TAB, SCORER_HEADERS, _scorer_key(team), team, [])
    _scorer_changed()


def scorer_owner(token):
    """{division, team} for a scorekeeper token, or None."""
    token = str(token or "")
    for r in _scorer_records():
        if _same(r["token"], token):
            return {"division": r["division"], "team": r["team"]}
    return None


def stat_games(division, team):
    """Games a scorekeeper can enter stats for: the ones with a saved lineup
    that are over, plus any today. Most recent first, with `stats_in` counts."""
    saved = saved_game_keys(team)
    counts = saved_stat_counts(team)
    today = datetime.datetime.now(sheets._EASTERN).date()
    out = []
    for g in team_games(division, team) + team_games(division, team, earlier=True):
        key = game_key(division, g)
        k = sheets.game_sort_key(g)
        is_today = k[0] == 0 and k[1].date() == today
        over = (k[0] == 0 and k[1].date() < today) or (
            g.get("score_home", "") != "" and g.get("score_away", "") != "")
        if key in saved and (over or is_today):
            out.append(dict(g, saved_in=saved[key], stats_in=counts.get(key)))
    out.sort(key=lambda g: sheets.game_sort_key(g), reverse=True)
    return out[:12]


# ---------------------------------------------------------------------------
# Who still owes stats (board tracker + reminder emails)
# ---------------------------------------------------------------------------
REMIND_DAYS = 14          # only nudge about games from the last two weeks


def stats_tracker(today=None):
    """One entry per team with a manager: the manager, their email, and every
    game already played in the last REMIND_DAYS days with its status:
    'stats' (entered), 'lineup' (lineup saved, stats missing) or 'none'
    (the portal wasn't used for that game).
    Returns [{division, team, manager, email, games:[{label, status}]}]."""
    today = today or datetime.datetime.now(sheets._EASTERN).date()
    try:
        exact, loose = sheets._email_lookup()
    except Exception:
        exact, loose = {}, {}
    out = []
    for t in manager_teams():
        div, team = t["division"], t["team"]
        saved, counts = saved_game_keys(team), saved_stat_counts(team)
        games = []
        for g in team_games(div, team, today=today, earlier=True):
            k = sheets.game_sort_key(g)
            if k[0] != 0 or (today - k[1].date()).days > REMIND_DAYS:
                continue
            key = game_key(div, g)
            status = "stats" if counts.get(key) else ("lineup" if key in saved else "none")
            games.append({"label": "%s%s%s vs. %s" % (g.get("dow") or "", ", " if g.get("dow") else "",
                                                       g.get("date"), g.get("opponent")),
                          "status": status, "token": g["token"]})
        mgr = t["managers"][0]["name"]
        out.append({"division": div, "team": team, "manager": mgr,
                    "email": sheets._find_email(mgr, exact, loose), "games": games})
    return out


def reminder_targets(tracker=None):
    """The managers who would get a nudge: they set a lineup for a recent game
    (so they are using the portal) but haven't entered its stats, and we have
    an email address for them."""
    out = []
    for e in tracker if tracker is not None else stats_tracker():
        owed = [g for g in e["games"] if g["status"] == "lineup"]
        if owed:
            out.append(dict(e, owed=owed))
    return out


def reminder_message(target, base_url):
    """(subject, body) of the nudge for one manager."""
    games = "\n".join("  • " + g["label"] for g in target["owed"])
    first = target["manager"].split()[0] if target["manager"] else "Coach"
    subject = "JSSA: stats for %s's recent game%s" % (
        target["team"], "s" if len(target["owed"]) > 1 else "")
    body = (
        "Hi %s,\n\n"
        "You set the lineup for these %s games, but the stats haven't been entered yet:\n\n"
        "%s\n\n"
        "It only takes a few minutes. If you're short on time, just fill in AB and H "
        "(at-bats and hits) for each player — that's all the batting averages need.\n\n"
        "Sign in here: %s/manager\n\n"
        "Or hand it off: on the \"Team Stats\" page you can make a private scorekeeper "
        "link for a spouse or a player who'd enjoy keeping the book.\n\n"
        "Thanks for helping the league leaders get started!\n"
        "— Jupiter Senior Softball Association\n"
    ) % (first, target["team"], games, base_url.rstrip("/"))
    return subject, body


def send_reminders(base_url):
    """Email every manager in reminder_targets(). Honors the same email switches
    as the weather cancellations (Emails Enabled, test mode). Returns
    {'sent': n, 'no_email': [teams], 'failed': [teams], 'note': str}."""
    out = {"sent": 0, "no_email": [], "failed": [], "note": ""}
    st = sheets.cancellation_settings()
    if not st.get("emails_enabled"):
        out["note"] = 'Emails are switched off in the "Cancellation Settings" tab.'
        return out
    if not st.get("sender_url"):
        out["note"] = 'No sender address is set up yet in the "Cancellation Settings" tab.'
        return out
    test_to = st.get("test_address", "") if st.get("test_mode") else ""
    for t in reminder_targets():
        if not t["email"]:
            out["no_email"].append(t["team"])
            continue
        subject, body = reminder_message(t, base_url)
        res = sheets._post_to_sender(st["sender_url"], subject, body, [t["email"]], test_to)
        n = _count_sent(res)
        if n:
            out["sent"] += n
        else:
            out["failed"].append(t["team"])
    if test_to:
        out["note"] = "Test mode is on, so everything went to %s instead of the managers." % test_to
    return out


# ---------------------------------------------------------------------------
# Portal activity log: who signed in, who printed, who saved (for the board)
# ---------------------------------------------------------------------------
ACTIVITY_TAB = "Portal Activity"
ACTIVITY_HEADERS = ["When", "Division", "Team", "Who", "Event", "Detail"]
_activity_cache = {"data": None, "ts": 0.0}
_last_seen = {}                       # (team) -> time of the last 'Visited' row written


def log_activity(division, team, who, event, detail=""):
    """Add one line to the Portal Activity tab. Best effort: a logging problem
    must never get in a manager's way."""
    try:
        import gspread
        stamp = datetime.datetime.now(sheets._EASTERN).strftime("%Y-%m-%d %H:%M:%S")
        sh = sheets._control_sheet(readonly=False)
        try:
            ws = sh.worksheet(ACTIVITY_TAB)
        except gspread.WorksheetNotFound:
            ws = sh.add_worksheet(title=ACTIVITY_TAB, rows=2000, cols=len(ACTIVITY_HEADERS))
            ws.update([ACTIVITY_HEADERS], "A1")
        ws.append_row([stamp, division, team, who, event, detail], value_input_option="RAW")
        with sheets._lock:
            _activity_cache["ts"] = 0.0
    except Exception:
        pass


def note_visit(division, team, who):
    """Log 'Visited' for a signed-in manager, at most once every 30 minutes."""
    now = time.time()
    if now - _last_seen.get(team, 0) > 30 * 60:
        _last_seen[team] = now
        log_activity(division, team, who, "Visited")


def activity_records():
    now = time.time()
    with sheets._lock:
        if _activity_cache["data"] is not None and now - _activity_cache["ts"] < 30:
            return _activity_cache["data"]
    try:
        rows = sheets._control_tab_rows(ACTIVITY_TAB, ACTIVITY_HEADERS, [])
    except Exception:
        return _activity_cache["data"] or []
    out = []
    if rows:
        cols = {sheets._clean(c).lower(): i for i, c in enumerate(rows[0])}
        read = sheets._row_reader(cols)
        for r in rows[1:]:
            g = read(r)
            if g("when") and g("team"):
                out.append({"when": g("when"), "team": g("team"), "who": g("who"),
                            "event": g("event"), "detail": g("detail")})
    with sheets._lock:
        _activity_cache["data"] = out
        _activity_cache["ts"] = now
    return out


def pretty_when(stamp):
    """'2026-12-08 16:12:00' -> 'Tue 4:12 PM'."""
    try:
        d = datetime.datetime.strptime(stamp[:19], "%Y-%m-%d %H:%M:%S")
        return d.strftime("%a %-I:%M %p")
    except Exception:
        return stamp


def upcoming_status(days=7, today=None):
    """For the board: one entry per team with a manager —
    {division, team, manager, last_seen, games:[{label, lineup_at, printed_at}]}
    covering the team's games from today through the next `days` days."""
    today = today or datetime.datetime.now(sheets._EASTERN).date()
    acts = activity_records()
    out = []
    for t in manager_teams():
        div, team = t["division"], t["team"]
        mine = [a for a in acts if _same_team(a["team"], team)]
        seen = [a["when"] for a in mine if a["event"] in ("Signed in", "Visited")]
        recs = _lineup_records(team)
        games = []
        for g in team_games(div, team, today=today - datetime.timedelta(days=1)):
            k = sheets.game_sort_key(g)
            if k[0] != 0 or not (0 <= (k[1].date() - today).days <= days):
                continue
            key = game_key(div, g)
            stamps = [r["saved_at"] for r in recs if r["game"] == key and r["saved_at"]]
            prints = [a["when"] for a in mine if a["event"] == "Printed" and a["detail"] == key]
            games.append({"label": "%s%s%s%s vs. %s" % (g.get("dow") or "", ", " if g.get("dow") else "",
                                                         g.get("date"), (" · " + g["time"]) if g.get("time") else "",
                                                         g.get("opponent")),
                          "lineup_at": max(stamps) if stamps else "",
                          "printed_at": max(prints) if prints else ""})
        out.append({"division": div, "team": team, "manager": t["managers"][0]["name"],
                    "last_seen": max(seen) if seen else "", "games": games})
    return out


# ---------------------------------------------------------------------------
# Private manager links: each team's sign-in page lives at its own secret
# address, and the manager still types their last name there
# ---------------------------------------------------------------------------
MGRLINK_TAB = "Manager Links"
MGRLINK_HEADERS = ["Key", "Division", "Team", "Token", "Created"]
_mgrlink_cache = {"data": None, "ts": 0.0}
_OPEN_KEY = "setting:open-signin"          # row in the same tab: the general page on/off


def _mgrlink_key(team):
    return "mgr:" + str(team).strip().lower()


def _mgrlink_rows():
    now = time.time()
    with sheets._lock:
        if _mgrlink_cache["data"] is not None and now - _mgrlink_cache["ts"] < 30:
            return _mgrlink_cache["data"]
    try:
        rows = sheets._control_tab_rows(MGRLINK_TAB, MGRLINK_HEADERS, [])
    except Exception:
        return _mgrlink_cache["data"] or []
    out = []
    if rows:
        cols = {sheets._clean(c).lower(): i for i, c in enumerate(rows[0])}
        read = sheets._row_reader(cols)
        for r in rows[1:]:
            g = read(r)
            out.append({"key": g("key"), "division": sheets._norm_div(g("division")),
                        "team": g("team"), "token": g("token")})
    with sheets._lock:
        _mgrlink_cache["data"] = out
        _mgrlink_cache["ts"] = now
    return out


def _mgrlink_changed():
    with sheets._lock:
        _mgrlink_cache["ts"] = 0.0


def team_link_token(team):
    """This team's private sign-in token, or ''."""
    for r in _mgrlink_rows():
        if r["key"].startswith("mgr:") and _same_team(r["team"], team):
            return r["token"]
    return ""


def team_link_owner(token):
    """{division, team} for a sign-in token, or None."""
    token = str(token or "")
    if not token:
        return None
    for r in _mgrlink_rows():
        if r["key"].startswith("mgr:") and _same(r["token"], token):
            return {"division": r["division"], "team": r["team"]}
    return None


def make_team_link(division, team):
    """Create the team's link, or replace it (the old one stops working at once;
    anyone signed in through the old one is signed out)."""
    stamp = datetime.datetime.now(sheets._EASTERN).strftime("%Y-%m-%d %H:%M:%S")
    tok = secrets.token_urlsafe(16)
    _replace_rows(MGRLINK_TAB, MGRLINK_HEADERS, _mgrlink_key(team), team,
                  [[_mgrlink_key(team), division, team, tok, stamp]])
    _mgrlink_changed()
    return tok


def _append_rows(tab, headers, new_rows):
    """Add rows to the end of `tab` in ONE write (creating the tab if needed)."""
    import gspread
    sh = sheets._control_sheet(readonly=False)
    try:
        ws = sh.worksheet(tab)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=tab, rows=1000, cols=len(headers))
        ws.update([headers], "A1")
    ws.append_rows(new_rows, value_input_option="RAW")


def ensure_team_links():
    """Give every team a link if it has none, all in one go (one read and one
    write, so Google's per-minute limit is never hit). Returns how many were made."""
    _mgrlink_changed()                       # look at the sheet as it is right now
    stamp = datetime.datetime.now(sheets._EASTERN).strftime("%Y-%m-%d %H:%M:%S")
    new, seen = [], set()
    for t in all_teams():
        key = _mgrlink_key(t["team"])
        if key in seen or team_link_token(t["team"]):
            continue
        seen.add(key)
        new.append([key, t["division"], t["team"], secrets.token_urlsafe(16), stamp])
    if new:
        _append_rows(MGRLINK_TAB, MGRLINK_HEADERS, new)
        _mgrlink_changed()
    return len(new)


def open_signin_on():
    """Whether the general /manager sign-in page (pick a team, type a name)
    still works. ON until the board turns it off."""
    for r in _mgrlink_rows():
        if r["key"] == _OPEN_KEY:
            return r["token"].strip().lower() != "off"
    return True


def set_open_signin(on):
    stamp = datetime.datetime.now(sheets._EASTERN).strftime("%Y-%m-%d %H:%M:%S")
    _replace_rows(MGRLINK_TAB, MGRLINK_HEADERS, _OPEN_KEY, "(setting)",
                  [[_OPEN_KEY, "", "(setting)", "on" if on else "off", stamp]])
    _mgrlink_changed()


EMAILLOG_TAB = "Manager Email Log"
EMAILLOG_HEADERS = ["Key", "Division", "Team", "Link Code", "Sent At"]


def _read_email_log():
    """{team key: {code, at}} for every link email already sent (newest row wins).
    Raises if the sheet can't be read, so a send never guesses."""
    rows = sheets._control_tab_rows(EMAILLOG_TAB, EMAILLOG_HEADERS, [])
    out = {}
    if rows:
        cols = {sheets._clean(c).lower(): i for i, c in enumerate(rows[0])}
        read = sheets._row_reader(cols)
        for r in rows[1:]:
            g = read(r)
            if g("key"):
                out[g("key")] = {"code": g("link code"), "at": g("sent at")}
    return out


def _was_emailed(log, team, token):
    """True if THIS team's CURRENT link was already emailed. A replaced link has a
    new code, so the manager counts as not yet emailed again."""
    row = (log or {}).get(_mgrlink_key(team))
    return bool(row and token and row["code"] == token[:8])


def manager_link_status(base_url, log=None):
    """For the board page: [{division, team, manager, email, url, token, emailed, emailed_at}].
    `log` is the email log (see _read_email_log); None = don't know (page only)."""
    try:
        exact, loose = sheets._email_lookup()
    except Exception:
        exact, loose = {}, {}
    out = []
    mgrs = {(t["division"], t["team"]): t["managers"][0]["name"] for t in manager_teams()}
    for t in all_teams():
        tok = team_link_token(t["team"])
        mgr = mgrs.get((t["division"], t["team"]), "")
        sent = _was_emailed(log, t["team"], tok)
        out.append({"division": t["division"], "team": t["team"], "manager": mgr,
                    "email": sheets._find_email(mgr, exact, loose), "token": tok,
                    "url": ("%s/manager/t/%s" % (base_url.rstrip("/"), tok)) if tok else "",
                    "emailed": sent, "emailed_at": (log or {}).get(_mgrlink_key(t["team"]), {}).get("at", "") if sent else ""})
    return out


def mark_emailed(division, team):
    """Record that this team's current link has already been emailed (e.g. sent
    before this record existed). Writes one row."""
    tok = team_link_token(team)
    if not tok:
        raise ValueError("this team has no link yet")
    stamp = datetime.datetime.now(sheets._EASTERN).strftime("%Y-%m-%d %H:%M:%S")
    _append_rows(EMAILLOG_TAB, EMAILLOG_HEADERS, [[_mgrlink_key(team), division, team, tok[:8], stamp]])


def _count_sent(res):
    """How many emails the sender script says it delivered. In TEST MODE the
    script really does send the practice email to the test address, but reports
    'sent: 0, test: true' - that is a success, not a failure."""
    n = int(res.get("sent") or 0)
    if n:
        return n
    if res.get("test") and res.get("ok", True) and not res.get("error"):
        return 1
    return 0


def manager_link_message(entry):
    first = entry["manager"].split()[0] if entry["manager"] else "Coach"
    base = entry["url"].split("/manager/t/")[0]
    subject = "Winter schedules and rosters are posted, plus your new manager page (%s)" % entry["team"]
    body = (
        "Hi %s,\n\n"
        "The winter schedules and rosters have been posted on the league website and are now "
        "available for all managers and players to review:\n"
        "  Rosters:   %s/league/rosters\n"
        "  Schedules: %s/league/schedules\n\n"
        "Along with that, we've added some tools to help managers run their teams. Your team (%s) "
        "now has its own private manager page. It can do the paperwork of running a team for you. "
        "Whether you use it, and how much of it, is entirely up to you. None of it is required.\n\n"
        "A NOTE ABOUT THE SYSTEM\n"
        "This is a very advanced system, created for our website by the AI assistants that help "
        "us run it. To be clear: league-wide reporting of individual player stats has not been "
        "endorsed league-wide. What you do with this tool and whether you share anything with "
        "your players is each manager's choice.\n\n"
        "YOUR PRIVATE LINK (just open it, no sign-in or password):\n"
        "%s\n"
        "Please save it as a bookmark on your phone, and keep it to yourself: anyone who has it can "
        "open your team's page. If it ever gets out, tell Tom and he'll make you a new one.\n\n"
        "WHAT IT CAN DO FOR YOU\n"
        "  - Lineups: choose who's playing, positions and batting order. Add a sub from another team if you're short. Print it out and post it at the field during the game.\n"
        "  - Score sheets: print a ready-made score sheet with your lineup already filled in.\n"
        "  - Score the games on your phone (or an iPad): tap each result and it counts the outs, "
        "moves the runners and adds up everyone's numbers. It works with no signal at the field, "
        "and any player can take the phone for a few innings.\n"
        "  - Team and player stats: batting averages and season totals, worked out for you. You choose how much you want to share with your team.\n"
        "  - Stats for your players (optional): each player can get a private page with only their "
        "own numbers.\n\n"
        "PRACTICE FIRST: before our season starts you can try everything with a pretend team. "
        "Nothing you do there is saved or seen by anyone, so play around. Score a pretend game on your phone, "
        "then tap \"See what this game produced\" to see the team stats and player page your game "
        "would create, next to four pretend teams in your division:\n"
        "%s/manager/practice\n\n"
        "HOW IT WORKS (the short version)\n"
        "  1. Open your link. Save the link as a bookmark.\n"
        "  2. Before a game: tap \"Set lineup\", choose who's playing, positions and batting order, and Save.\n"
        "  3. At the game: tap \"Score live\" on your phone, or \"Print score sheet\" to keep score on paper.\n"
        "  4. After the game: if you kept score on paper, tap \"Enter game stats\" and type in the numbers. "
        "(Short on time? Just fill in AB and H.)\n\n"
        "NOT YOUR THING? No problem. Hand it to a teammate who'd enjoy it. They can score from a phone, "
        "or you can make them a \"scorekeeper link\" on your Team Stats page, which lets them enter "
        "scores and nothing else. Share the job with one or two players and nobody gets stuck with all of it.\n\n"
        "A SUGGESTION ABOUT PLAYER STATS\n"
        "Before you share anyone's numbers, ask your team how they feel about it. Seeing their own "
        "stats can be a real motivator for some players, and others may prefer to keep theirs private. "
        "Whatever your team decides, you stay in control: a player only gets a stats page if you send "
        "them their link, and anyone who objects can simply be left out. You can also untick any player "
        "on your Team Stats page so they never appear on the league-wide leaders list.\n\n"
        "WHY IT WORKS BEST WHEN EVERYONE JOINS IN\n"
        "Several managers have indicated that they want to use this, and some said they would wholeheartedly "
        "endorse it if the other managers in their division used it too. That's when it gets "
        "interesting: when every team in a division enters its games, managers and players can see "
        "how their team compares with the others in the division (team numbers only, never other "
        "teams' individual players). If you're willing, please consider giving it a try so your "
        "division can have that. And again, it's your call.\n\n"
        "Step-by-step instructions with all the details: %s/manager/guide\n\n"
        "Questions or trouble? Just reply to this email.\n\n"
        "Thanks for managing this season!\n"
        "— Tom, Jupiter Senior Softball Association\n"
    ) % (first, base, base, entry["team"], entry["url"], base, base)
    return subject, body


def send_manager_links(base_url, resend=False):
    """Make any missing links, then email each manager ONLY their own team's link.
    Managers whose current link was already emailed are skipped (unless `resend`),
    so the button can be pressed again after a partial send without duplicates.
    Same sender, off-switch and test mode as the other league emails.
    If Gmail's daily limit is reached it stops cleanly; the rest stay 'waiting'.
    Returns {'sent', 'no_email', 'failed', 'skipped', 'waiting': [teams], 'note', 'error'}."""
    out = {"sent": 0, "no_email": [], "failed": [], "skipped": [], "waiting": [], "note": "", "error": ""}
    st = sheets.cancellation_settings()
    if not st.get("emails_enabled"):
        out["note"] = 'Emails are switched off in the "Cancellation Settings" tab.'
        return out
    if not st.get("sender_url"):
        out["note"] = 'No sender address is set up yet in the "Cancellation Settings" tab.'
        return out
    log = {} if resend else _read_email_log()      # raises if unreadable: never guess and risk duplicates
    ensure_team_links()
    test_to = st.get("test_address", "") if st.get("test_mode") else ""
    stamp = datetime.datetime.now(sheets._EASTERN).strftime("%Y-%m-%d %H:%M:%S")
    logged, stopped = [], False
    try:
        for e in manager_link_status(base_url, log):
            if not e["url"]:
                out["failed"].append(e["team"])
            elif not e["email"]:
                out["no_email"].append(e["team"])
            elif e["emailed"]:
                out["skipped"].append(e["team"])
            elif stopped:
                out["waiting"].append(e["team"])
            else:
                subject, body = manager_link_message(e)
                res = sheets._post_to_sender(st["sender_url"], subject, body, [e["email"]], test_to)
                n = _count_sent(res)
                if n:
                    out["sent"] += n
                    if not test_to:                       # a test run is never recorded as 'emailed'
                        logged.append([_mgrlink_key(e["team"]), e["division"], e["team"], e["token"][:8], stamp])
                else:
                    err = str(res.get("error") or "the email sender gave no reason")[:300]
                    if "daily email limit" in err:
                        stopped = True                    # out of sends for today: not a real failure
                        out["waiting"].append(e["team"])
                        out["error"] = err
                    else:
                        out["failed"].append(e["team"])
                        out["error"] = out["error"] or err
    finally:
        if logged:
            try:
                _append_rows(EMAILLOG_TAB, EMAILLOG_HEADERS, logged)    # one write for the whole run
            except Exception:
                out["note"] = ("These emails went out but couldn't be recorded, so don't press the button "
                               "again until you've used 'Mark as already emailed': " + ", ".join(r[2] for r in logged) + ". ")
    if test_to:
        out["note"] += "Test mode is on, so everything went to %s instead of the managers." % test_to
    return out


# ---------------------------------------------------------------------------
# Team batting averages: the team's own dashboard and the division comparison
# (teams only; no other team's individual player numbers).
# ---------------------------------------------------------------------------
TEAM_MIN_GAMES = 1        # a team's average is shown once it has this many games with stats (was 2; 1 while managers get started)


def compute_team_table(recs, teams, division, min_games=TEAM_MIN_GAMES):
    """Pure maths. `recs` = stat rows (as _stat_records makes them), `teams` = the
    division's team names. Returns [{team, games, ab, h, hr, r, avg, shown, rank}]
    best average first; teams without enough games or at-bats come last, unranked, with avg '.000'.
    Subs count for the team they batted for (the row's own team)."""
    rows = []
    for t in teams:
        mine = [r for r in recs if r["division"] == division and _same_team(r["team"], t)]
        games = len({r["game"] for r in mine})
        ab, h = sum(r["ab"] for r in mine), sum(r["h"] for r in mine)
        shown = games >= min_games and ab > 0
        rows.append({"team": t, "games": games, "ab": ab, "h": h,
                     "hr": sum(r["hr"] for r in mine), "r": sum(r["r"] for r in mine),
                     "avg": _avg(h, ab) if shown else ".000", "shown": shown,
                     "_v": (h / ab) if shown else -1})
    rows.sort(key=lambda x: (-x["_v"], x["team"].lower()))
    rank, last, n = 0, None, 0
    for x in rows:
        if not x["shown"]:
            x["rank"] = None
        else:
            n += 1
            if x["_v"] != last:
                rank, last = n, x["_v"]
            x["rank"] = rank
        x.pop("_v")
    return rows


def division_team_table(division):
    rosters = sheets.league_season().get("rosters", {})
    teams = [t.get("team", "") for t in rosters.get(division, []) if t.get("team")]
    return compute_team_table(_stat_records(current_only=True), teams, division)


def team_record(division, team):
    """(wins, losses, ties) from final scores on the current schedule."""
    w = l = t = 0
    for g in sheets.league_season().get("schedule", []):
        if g.get("division") != division or g.get("called_off"):
            continue
        home, away = _same_team(g.get("home"), team), _same_team(g.get("away"), team)
        if not (home or away):
            continue
        try:
            a, b = int(g.get("score_home")), int(g.get("score_away"))
        except (TypeError, ValueError):
            continue
        mine, theirs = (a, b) if home else (b, a)
        if mine > theirs:
            w += 1
        elif mine < theirs:
            l += 1
        else:
            t += 1
    return w, l, t


# Private "team page" link a manager can hand to the players.
SHARE_TAB = "Team Share Links"
SHARE_HEADERS = ["Key", "Division", "Team", "Token", "Mode", "Created"]
SHARE_MODES = ("team", "division")        # team average only / plus the division comparison
_share_cache = {"data": None, "ts": 0.0}


def _share_key(team):
    return "share:" + str(team).strip().lower()


def _share_records():
    now = time.time()
    with sheets._lock:
        if _share_cache["data"] is not None and now - _share_cache["ts"] < _LINKS_TTL:
            return _share_cache["data"]
    try:
        rows = sheets._control_tab_rows(SHARE_TAB, SHARE_HEADERS, [])
    except Exception:
        return _share_cache["data"] or []
    out = []
    if rows:
        cols = {sheets._clean(c).lower(): i for i, c in enumerate(rows[0])}
        read = sheets._row_reader(cols)
        for r in rows[1:]:
            g = read(r)
            if g("key").startswith("share:") and g("token") and g("team"):
                out.append({"division": sheets._norm_div(g("division")), "team": g("team"),
                            "token": g("token"),
                            "mode": g("mode") if g("mode") in SHARE_MODES else "team"})
    with sheets._lock:
        _share_cache["data"] = out
        _share_cache["ts"] = now
    return out


def _share_changed():
    with sheets._lock:
        _share_cache["ts"] = 0.0


def share_info(team):
    """{token, mode} for this team's shared page, or None."""
    for r in _share_records():
        if _same_team(r["team"], team):
            return {"token": r["token"], "mode": r["mode"]}
    return None


def make_share_link(division, team, mode, new_token=False):
    """Create the team page link (or change what it shows). A new token is made
    only the first time or when asked, so changing the content keeps the same link."""
    mode = mode if mode in SHARE_MODES else "team"
    old = share_info(team)
    tok = old["token"] if (old and not new_token) else secrets.token_urlsafe(12)
    stamp = datetime.datetime.now(sheets._EASTERN).strftime("%Y-%m-%d %H:%M:%S")
    _replace_rows(SHARE_TAB, SHARE_HEADERS, _share_key(team), team,
                  [[_share_key(team), division, team, tok, mode, stamp]])
    _share_changed()
    return tok


def turn_off_share_link(team):
    _replace_rows(SHARE_TAB, SHARE_HEADERS, _share_key(team), team, [])
    _share_changed()


def share_owner(token):
    token = str(token or "")
    for r in _share_records():
        if _same(r["token"], token):
            return dict(r)
    return None


# ---------------------------------------------------------------------------
# Emailing each player their own private link (the manager never sees emails)
# ---------------------------------------------------------------------------
def player_link_status(team, roster_names, base_url):
    """[{name, url, has_email}] for each roster player that has a link. Whether an
    address is on file is the only thing revealed, never the address itself."""
    try:
        exact, loose = sheets._email_lookup()
    except Exception:
        exact, loose = {}, {}
    links = team_links(team)
    out = []
    for n in roster_names:
        tok = links.get(n.lower())
        if tok:
            out.append({"name": n, "has_email": bool(sheets._find_email(n, exact, loose)),
                        "url": "%s/my-stats/%s" % (base_url.rstrip("/"), tok)})
    return out


def player_link_message(name, team, manager, url):
    first = name.split()[0] if name else "there"
    subject = "Your private %s stats page" % team
    body = (
        "Hi %s,\n\n"
        "Here is your own private page showing your season stats with %s (JSSA):\n\n"
        "%s\n\n"
        "It shows only YOUR numbers, nobody else's, and it updates as game stats are entered. "
        "There's nothing to sign in to, so please keep the link to yourself and don't forward it. "
        "Tip: save it to your phone's home screen.\n\n"
        "Stats are unofficial and come from the score sheets. If a number looks wrong, tell your manager.\n\n"
        "\u2014 %s, %s\n"
        "Jupiter Senior Softball Association\n"
    ) % (first, team, url, manager or "Your manager", team)
    return subject, body


def send_player_links(division, team, roster_names, base_url, manager):
    """Make any missing links, then email each player ONLY their own link, through
    the same sender, off-switch and test mode as the other league emails.
    Returns {'sent': n, 'no_email': [names], 'failed': [names], 'note': str}."""
    out = {"sent": 0, "no_email": [], "failed": [], "note": ""}
    st = sheets.cancellation_settings()
    if not st.get("emails_enabled"):
        out["note"] = "Emails are switched off right now. Please ask Tom."
        return out
    if not st.get("sender_url"):
        out["note"] = "The league's email sender isn't set up yet. Please ask Tom."
        return out
    create_links(division, team, roster_names)
    try:
        exact, loose = sheets._email_lookup()
    except Exception:
        exact, loose = {}, {}
    test_to = st.get("test_address", "") if st.get("test_mode") else ""
    for e in player_link_status(team, roster_names, base_url):
        addr = sheets._find_email(e["name"], exact, loose)
        if not addr:
            out["no_email"].append(e["name"])
            continue
        subject, body = player_link_message(e["name"], team, manager, e["url"])
        res = sheets._post_to_sender(st["sender_url"], subject, body, [addr], test_to)
        n = _count_sent(res)
        if n:
            out["sent"] += n
        else:
            out["failed"].append(e["name"])
    if test_to:
        out["note"] = "Test mode is on, so every email went to the test address instead of the players."
    return out


def send_practice_summary(to_addr, subject, body):
    """Email one address (the visitor's own, for the Practice Area's "email me
    this summary" button) through the same sender as every other league
    email. Returns {'ok': bool, 'note': str}."""
    st = sheets.cancellation_settings()
    if not st.get("emails_enabled"):
        return {"ok": False, "note": "Emails are switched off right now. Please ask Tom."}
    if not st.get("sender_url"):
        return {"ok": False, "note": "The league's email sender isn't set up yet. Please ask Tom."}
    test_to = st.get("test_address", "") if st.get("test_mode") else ""
    res = sheets._post_to_sender(st["sender_url"], subject, body, [to_addr], test_to)
    if _count_sent(res):
        if test_to:
            return {"ok": True, "note": "Test mode is on, so it went to the test address instead of " + to_addr + "."}
        return {"ok": True, "note": "Sent! Check " + to_addr + "."}
    return {"ok": False, "note": res.get("error") or "Sorry, that couldn't be sent just now. Please try again in a moment."}
