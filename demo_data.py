"""
Sample ("demo") data for /manager/demo
--------------------------------------
Made-up team, players and numbers so managers can see what the manager pages look
like. Nothing here touches the Google Sheets, and nothing a visitor taps is saved.
All names are obviously fake; no real team or player appears.
"""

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


def team_context(base):
    """Everything manager/team_stats.html needs, filled with sample data."""
    rows, total = players()
    t = table()
    mine = next(x for x in t if x["team"] == TEAM)
    names = [r["name"] for r in rows]
    return dict(
        page_title="Team Stats", ent={"team": TEAM, "division": DIV, "name": "Sample Manager"},
        rows=rows, total=total, stats_ok=True, table=t, mine=mine, record=(1, 0, 0),
        plink=[{"name": n, "has_email": n not in NO_EMAIL, "url": "%s/my-stats/demo-player" % base} for n in names],
        send_msg=None, send_names="", send_n="", ranked=sum(1 for x in t if x["shown"]),
        min_games=1, share={"token": "demo-team", "mode": "division"}, share_msg=None,
        fields=lineups.STAT_FIELDS, roster=sorted(names), hidden=HIDDEN, saved=None,
        links={n.lower(): "demo-player" for n in names}, base=base, link_msg=None,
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
# Practice mode (/manager/practice): a pretend game to set up and score
# ---------------------------------------------------------------------------
_POS = ["P", "C", "1B", "2B", "3B", "SS", "MF", "LF", "LCF", "RCF", "RF"]


def practice_game():
    return {"token": "practice", "dow": "Saturday", "date": "01/09/2027", "time": "9:00 AM",
            "opponent": OPP, "is_home": True, "field": "Field 1"}


def practice_rows():
    """The pretend roster, in a starting batting order. Everyone is playing."""
    rows = []
    for i, p in enumerate(_PLAYERS):
        rows.append({"name": p[0], "pos": _POS[i] if i < len(_POS) else "", "status": "IN", "sub": False})
    return rows


def practice_pool():
    return [{"team": OPP, "players": ["Sally Slugger", "Hank Homer", "Gus Glove"]},
            {"team": "Example Eagles", "players": ["Ellie Example", "Ned Notreal"]}]


def practice_score_cfg():
    keys = [k for k, _ in lineups.STAT_FIELDS]
    return {"key": "jssa-practice-score", "save_url": "", "csrf": "", "keys": keys,
            "players": [{"name": r["name"], "pos": r["pos"], "sub": False, "base": {k: 0 for k in keys}}
                        for r in practice_rows()],
            "had_saved": False, "team": TEAM, "opp": OPP, "practice": True}
