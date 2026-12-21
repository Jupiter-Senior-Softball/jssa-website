"""
Sample ("demo") data for /manager/demo
--------------------------------------
Made-up team, players and numbers so managers can see what the manager pages look
like. Nothing here touches the Google Sheets, and nothing a visitor taps is saved.
All names are obviously fake; no real team or player appears.
"""

from flask import request as _request

import lineups

DIV = "SAMPLE"
TEAM = "Demo Dolphins"
OPP = "Sample Sluggers"
DATE = "12/09/2026"

# name, ab, r, h, 2b, 3b, hr, rbi, bb
_PLAYERS = [
    ("Sam Sample",     4, 3, 3, 1, 0, 1, 3, 1),
    ("Pat Practice",   4, 2, 3, 0, 0, 0, 2, 0),
    ("Alex Example",   4, 2, 2, 1, 0, 0, 1, 1),
    ("Jordan Demo",    4, 1, 2, 0, 0, 0, 2, 0),
    ("Casey Mock",     3, 1, 2, 0, 1, 0, 1, 1),
    ("Riley Trial",    4, 1, 1, 0, 0, 0, 0, 0),
    ("Morgan Model",   4, 1, 2, 1, 0, 0, 1, 0),
    ("Drew Dummy",     3, 1, 1, 0, 0, 0, 1, 1),
    ("Jamie Sample",   4, 1, 1, 0, 0, 0, 1, 0),
    ("Quinn Example",  4, 1, 2, 0, 0, 0, 1, 0),
    ("Avery Demo",     3, 0, 0, 0, 0, 0, 0, 1),
    ("Blake Practice", 4, 0, 1, 0, 0, 0, 0, 0),
]
_KEYS = ("ab", "r", "h", "b2", "b3", "hr", "rbi", "bb")
_OTHERS = [  # team, games, ab, h, hr, r
    ("Sample Sluggers", 1, 44, 17, 0, 9),
    ("Example Eagles", 1, 46, 16, 1, 11),
    ("Practice Panthers", 1, 42, 12, 0, 6),
    ("Trial Tigers", 0, 0, 0, 0, 0),
]
HIDDEN = {"avery demo"}              # one player already unticked, to show the tickboxes
NO_EMAIL = {"Avery Demo", "Blake Practice"}


def players():
    rows = [dict(zip(("name",) + _KEYS, p), g=1) for p in _PLAYERS]
    for r in rows:
        r["avg"] = lineups._avg(r["h"], r["ab"])
    rows.sort(key=lambda r: (-(r["h"] / r["ab"]), -r["ab"], r["name"]))
    total = dict({k: sum(r[k] for r in rows) for k in _KEYS}, name="Team", g=1)
    total["avg"] = lineups._avg(total["h"], total["ab"])
    return rows, total


def table():
    rows, total = players()
    recs = [dict(game="demo", name="team", date=DATE, opponent=OPP, team=TEAM, division=DIV,
                 ab=total["ab"], h=total["h"], r=total["r"], b2=0, b3=0, hr=total["hr"], rbi=0, bb=0)]
    for t, g, ab, h, hr, r in _OTHERS:
        if g:
            recs.append(dict(game="demo", name="team", date=DATE, opponent="", team=t, division=DIV,
                             ab=ab, h=h, r=r, b2=0, b3=0, hr=hr, rbi=0, bb=0))
    return lineups.compute_team_table(recs, [TEAM] + [o[0] for o in _OTHERS], DIV, min_games=1)


def team_context(base, rows=None, total=None, t=None, team=None, record=(1, 0, 0), link_ids=None):
    """Everything manager/team_stats.html needs, filled with sample data.
    With no arguments it is the fixed sample page; the practice result passes
    its own players, table, record and team name."""
    if rows is None:
        rows, total = players()
    if t is None:
        t = table()
    team = team or TEAM
    mine = next(x for x in t if x["team"] == team)
    names = [r["name"] for r in rows]
    link_ids = link_ids or {n.lower(): "demo-player" for n in names}
    return dict(
        page_title="Team Stats", ent={"team": team, "division": DIV, "name": "Sample Manager"},
        rows=rows, total=total, stats_ok=True, table=t, mine=mine, record=record,
        plink=[{"name": n, "has_email": n not in NO_EMAIL, "url": "%s/my-stats/%s" % (base, link_ids[n.lower()])} for n in names],
        send_msg=None, send_names="", send_n="", ranked=sum(1 for x in t if x["shown"]),
        min_games=1, share={"token": "demo-team", "mode": "division"}, share_msg=None,
        fields=lineups.STAT_FIELDS, roster=sorted(names), hidden=HIDDEN, saved=None,
        links=link_ids, base=base, link_msg=None,
        scorer="", scorer_msg=None, demo=True)


def player_context():
    r = next(p for p in players()[0] if p["name"] == "Sam Sample")
    game = dict(r, date=DATE, opponent=OPP)
    total = dict({k: r[k] for k in _KEYS}, g=1, avg=r["avg"])
    return dict(page_title="Sam Sample", owner={"name": "Sam Sample", "team": TEAM, "division": DIV},
                total=total, games=[game], fields=lineups.STAT_FIELDS, demo=True)


def shared_team_context():
    t = table()
    return dict(page_title=TEAM, owner={"team": TEAM, "division": DIV, "mode": "division"},
                mine=next(x for x in t if x["team"] == TEAM), record=(1, 0, 0), table=t,
                ranked=sum(1 for x in t if x["shown"]), min_games=1, demo=True)


# ---------------------------------------------------------------------------
# Practice mode (/manager/practice): a pretend game to set up and score.
# A visitor can also type in their OWN team (e.g. today's actual pickup game)
# instead of the fixed sample names below. That team travels in the page's own
# address (a "g=" token, the same trick already used for a scored game's
# numbers) rather than being remembered behind the scenes -- a phone's Home
# Screen icon, Safari itself, and Private Browsing each keep their own
# separate memory, so anything saved "behind the scenes" can look like it
# vanished when opened a different way. A plain link doesn't have that
# problem: the same link always shows the same team, however it's opened.
# Nothing is ever written to a Google Sheet.
# ---------------------------------------------------------------------------
_POS = ["P", "C", "1B", "2B", "3B", "SS", "MF", "LF", "LCF", "RCF", "RF"]
_CUSTOM_ROSTER_MAX = 40


def encode_custom(team, opp, roster):
    """A compact token for one typed-in team: its name, the opponent's, and
    its roster (name, position, playing or not). Goes in the page address as
    ?g=<token>, so the exact same link always reproduces the same team."""
    import base64, json
    packed = [[p["name"], p.get("pos", ""), "OUT" if p.get("status") == "OUT" else "IN"]
              for p in roster if (p.get("name") or "").strip()][:_CUSTOM_ROSTER_MAX]
    raw = json.dumps({"t": team, "o": opp, "r": packed}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_custom(tok):
    import base64, json
    try:
        if not tok or len(tok) > 6000:
            return None
        d = json.loads(base64.urlsafe_b64decode(tok + "=" * (-len(tok) % 4)))
        roster = []
        for item in (d.get("r") or [])[:_CUSTOM_ROSTER_MAX]:
            if not isinstance(item, list) or not item:
                continue
            name = str(item[0])[:60].strip()
            if not name:
                continue
            pos = str(item[1])[:10] if len(item) > 1 else ""
            status = "OUT" if (len(item) > 2 and item[2] == "OUT") else "IN"
            roster.append({"name": name, "pos": pos, "status": status, "sub": False})
        if not roster:
            return None
        return {"team": str(d.get("t") or "")[:60], "opp": str(d.get("o") or "")[:60], "roster": roster}
    except Exception:
        return None


def _custom():
    """The visitor's own typed-in roster, read from this request's ?g= token,
    or None if there isn't one (in which case the fixed sample team is used)."""
    try:
        tok = _request.args.get("g", "")
    except RuntimeError:
        return None     # called with no active web request (e.g. a test script)
    return _decode_custom(tok) if tok else None


def practice_inputs():
    """(team, opp) exactly as the visitor typed them, or ('', '') if they
    haven't set up their own team yet -- for pre-filling the setup form."""
    c = _custom()
    return (c.get("team", ""), c.get("opp", "")) if c else ("", "")


def practice_team_name():
    """The visitor's own team name -- "Your Team" if they left it blank on a
    real custom game, or the fixed sample name only when there's no custom
    game at all. A blank custom game must NOT fall back to the sample name:
    it would look exactly like the demo and hide that a real roster (their
    own typed-in players) is sitting right there."""
    c = _custom()
    if c is None:
        return TEAM
    return c.get("team") or "Your Team"


def practice_game():
    c = _custom()
    opp = (c.get("opp") or "Their Team") if c is not None else OPP
    return {"token": "practice", "dow": "Saturday", "date": "01/09/2027", "time": "9:00 AM",
            "opponent": opp, "is_home": True, "field": "Field 1"}


def practice_rows():
    """The visitor's own typed-in lineup if they've set one up; otherwise the
    pretend roster, in a starting batting order. Everyone is playing."""
    c = _custom()
    if c:
        return [dict(r) for r in c["roster"]]
    rows = []
    for i, p in enumerate(_PLAYERS):
        rows.append({"name": p[0], "pos": _POS[i] if i < len(_POS) else "", "status": "IN", "sub": False})
    return rows


def practice_batters():
    """Just the players marked as playing, in batting order -- the ones who
    actually show up in the scorebook and the final stat lines."""
    return [r for r in practice_rows() if r.get("status", "IN") == "IN"]


def practice_pool():
    if _custom():
        return []     # a typed-in team has no separate "bench" to pull a sub from
    return [{"team": OPP, "players": ["Sally Slugger", "Hank Homer", "Gus Glove"]},
            {"team": "Example Eagles", "players": ["Ellie Example", "Ned Notreal"]}]


def _scorebook_key():
    """The browser-storage key the live scorebook saves its in-progress plays
    under. The fixed sample game always uses the same one (so it behaves as
    it always has). A visitor's own typed-in team gets a key based on exactly
    who's in today's lineup, so setting up a NEW lineup always starts the
    scorebook fresh at batter one -- instead of picking up half-finished plays
    left over from an earlier practice game on the same phone."""
    c = _custom()
    if not c:
        return "jssa-practice-score"
    import hashlib
    raw = "|".join([c.get("team", ""), c.get("opp", "")] + [p["name"] for p in c["roster"]])
    return "jssa-practice-score-" + hashlib.sha1(raw.encode()).hexdigest()[:10]


def practice_score_cfg():
    keys = [k for k, _ in lineups.STAT_FIELDS]
    return {"key": _scorebook_key(), "save_url": "", "csrf": "", "keys": keys,
            "players": [{"name": r["name"], "pos": r["pos"], "sub": False, "base": {k: 0 for k in keys}}
                        for r in practice_batters()],
            "had_saved": False, "team": practice_team_name(), "opp": practice_game()["opponent"],
            "practice": True}


# ---------------------------------------------------------------------------
# Practice RESULT: what the real Team Stats and player pages would show after
# the game the manager just scored, with four make-believe teams to compare
# with. The scored numbers travel in the page address; nothing is stored.
# ---------------------------------------------------------------------------
_PRACTICE_OTHERS = [  # team, games, ab, h, hr, r  (team totals only; made up)
    ("Sample Sluggers", 1, 44, 17, 0, 9),
    ("Example Eagles", 1, 46, 16, 1, 11),
    ("Practice Panthers", 1, 42, 12, 0, 6),
    ("Trial Tigers", 1, 45, 14, 0, 7),
]


def practice_encode(arr, us, opp):
    """For tests and the scorebook: [[ab, r, h, ...] per player], runs for/against."""
    import base64, json
    raw = json.dumps({"p": arr, "u": us, "o": opp}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def practice_decode(tok):
    """(arr, us, opp) from the page address, or None if it isn't a valid score.
    Every number is clamped, and no text from the address is ever shown."""
    import base64, json
    try:
        if not tok or len(tok) > 3000:
            return None
        d = json.loads(base64.urlsafe_b64decode(tok + "=" * (-len(tok) % 4)))
        arr = d["p"]
        if not isinstance(arr, list) or len(arr) != len(practice_batters()):
            return None
        clamp = lambda x: max(0, min(lineups.STAT_MAX, int(x)))
        out = []
        for a in arr:
            if not isinstance(a, list) or len(a) != len(_KEYS):
                return None
            out.append([clamp(x) for x in a])
        return out, clamp(d.get("u", 0)), clamp(d.get("o", 0))
    except Exception:
        return None


def practice_result(arr):
    """(rows, total, table) from the scored game: players who batted, team line
    and the division table with four make-believe teams for comparison."""
    team = practice_team_name()
    opp = practice_game()["opponent"]
    rows = []
    for r, a in zip(practice_batters(), arr):
        if a[0] or a[_KEYS.index("bb")]:              # batted at least once
            row = dict(zip(("name",) + _KEYS, [r["name"]] + a), g=1)
            row["avg"] = lineups._avg(row["h"], row["ab"])
            rows.append(row)
    rows.sort(key=lambda x: (-(x["h"] / x["ab"] if x["ab"] else -1), -x["ab"], x["name"]))
    total = dict({k: sum(x[k] for x in rows) for k in _KEYS}, name="Team", g=1)
    total["avg"] = lineups._avg(total["h"], total["ab"])
    recs = [dict(game="practice", name="team", date=DATE, opponent=opp, team=team, division=DIV,
                 ab=total["ab"], h=total["h"], r=total["r"], b2=0, b3=0, hr=total["hr"], rbi=0, bb=0)]
    for t, g, ab, h, hr, r in _PRACTICE_OTHERS:
        recs.append(dict(game="practice", name="team", date=DATE, opponent="", team=t, division=DIV,
                         ab=ab, h=h, r=r, b2=0, b3=0, hr=hr, rbi=0, bb=0))
    tbl = lineups.compute_team_table(recs, [team] + [o[0] for o in _PRACTICE_OTHERS], DIV, min_games=1)
    return rows, total, tbl


def practice_result_context(base, tok):
    data = practice_decode(tok)
    if data is None:
        return None
    arr, us, opp = data
    rows, total, tbl = practice_result(arr)
    if not total["ab"]:
        return None
    batters = practice_batters()
    ids = {r["name"].lower(): str([x["name"] for x in batters].index(r["name"])) for r in rows}
    rec = (1, 0, 0) if us > opp else ((0, 1, 0) if us < opp else (0, 0, 1))
    ctx = team_context(base, rows=rows, total=total, t=tbl, team=practice_team_name(), record=rec, link_ids=ids)
    ctx.update(practice_result=True, final_us=us, final_opp=opp)
    return ctx


def practice_summary_message(ctx):
    """(subject, body) for the "email yourself this summary" button on a
    scored practice game's result page -- a plain-text copy of the team and
    player lines, for the manager's own inbox."""
    team = ctx["ent"]["team"]
    opp = practice_game()["opponent"]
    us, them = ctx.get("final_us", 0), ctx.get("final_opp", 0)
    date = practice_game()["date"]
    subject = "Practice game stats: %s %d\u2013%d %s" % (team, us, them, opp)
    lines = ["%s vs. %s \u2014 %s" % (team, opp, date),
             "Final score: %s %d, %s %d" % (team, us, opp, them), "",
             "PLAYER STATS (AB-R-H-2B-3B-HR-RBI-BB, AVG)"]
    for r in ctx["rows"]:
        lines.append("%-22s %d-%d-%d-%d-%d-%d-%d-%d  %s" % (
            r["name"], r["ab"], r["r"], r["h"], r["b2"], r["b3"], r["hr"], r["rbi"], r["bb"], r["avg"]))
    t = ctx["total"]
    lines += ["", "%-22s %d-%d-%d-%d-%d-%d-%d-%d" % (
        "TEAM TOTAL", t["ab"], t["r"], t["h"], t["b2"], t["b3"], t["hr"], t["rbi"], t["bb"]),
        "", "This is from the Practice Area -- a sandbox game. Nothing here counts toward the real season."]
    return subject, "\n".join(lines)


def practice_player_context(tok, i):
    data = practice_decode(tok)
    if data is None:
        return None
    arr, us, opp = data
    roster = practice_batters()
    if not 0 <= i < len(roster) or not (arr[i][0] or arr[i][_KEYS.index("bb")]):
        return None
    r = dict(zip(("name",) + _KEYS, [roster[i]["name"]] + arr[i]), g=1)
    r["avg"] = lineups._avg(r["h"], r["ab"])
    game = dict(r, date=DATE, opponent=practice_game()["opponent"])
    total = dict({k: r[k] for k in _KEYS}, g=1, avg=r["avg"])
    return dict(page_title=r["name"], owner={"name": r["name"], "team": practice_team_name(), "division": DIV},
                total=total, games=[game], fields=lineups.STAT_FIELDS, demo=True, practice_result=True)
