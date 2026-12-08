"""
Sample League Leaders
---------------------
Made-up players, teams and numbers, run through the SAME leaders maths as the
real page (lineups.compute_leaders), so managers can see exactly what the page
will look like before any real stats exist. Nothing here reads a sheet, and the
data is the same every time (fixed random seed) so the page never changes
between visits.

Every team is called "Sample ..." and every surname is a baseball word, so no
real person can be mistaken for a sample player.
"""

import random

import lineups

_FIRST = ["Walt", "Gus", "Hank", "Lou", "Ray", "Stan", "Vic", "Moe", "Ned", "Pete",
          "Sal", "Tony", "Al", "Bud", "Cy", "Dale", "Earl", "Fred", "Gil", "Herb",
          "Ike", "Jack", "Ken", "Len", "Mel", "Norm", "Orv", "Phil", "Quin", "Rex",
          "Sid", "Ted"]
_LAST = ["Slugger", "Swinger", "Batsworth", "Diamond", "Fastball", "Homer",
         "Grounder", "Bunter", "Catcher", "Pinch", "Outfield", "Infield",
         "Curveball", "Knuckle", "Dugout", "Bleacher", "Rally", "Shortstop",
         "Pennant", "Mound", "Basepath", "Doubleplay", "Tagup", "Lineout",
         "Popfly", "Sacrifice", "Fairball", "Cleanup", "Leadoff", "Walkoff",
         "Stretch", "Windup"]
_TEAMS = {"RED":   ["Sample Sluggers", "Sample Hawks", "Sample Rockets", "Sample Pelicans"],
          "WHITE": ["Sample Eagles", "Sample Tigers", "Sample Bears", "Sample Wolves"],
          "BLUE":  ["Sample Gators", "Sample Storm", "Sample Comets", "Sample Waves"]}
_ROUNDS = [(0, 1), (2, 3), (0, 2), (1, 3), (0, 3), (1, 2)]      # 6 games per division
_PLAYERS_PER_TEAM = 8


def build():
    """(rosters, stat rows) for a pretend season, in the shapes the real page uses."""
    rng = random.Random(7)
    pairs = [(f, l) for f in _FIRST for l in _LAST]
    rng.shuffle(pairs)
    names = iter("%s %s" % p for p in pairs)
    rosters = {"RED": [], "WHITE": [], "BLUE": []}
    skill = {}
    for div, teams in _TEAMS.items():
        for team in teams:
            players = []
            for _ in range(_PLAYERS_PER_TEAM):
                n = next(names)
                skill[n] = rng.uniform(.18, .62)
                players.append({"name": n, "slug": n, "position": "",
                                "last": n.split()[-1], "is_manager": False})
            rosters[div].append({"team": team, "manager": "", "players": players})
    recs = []
    for div, teams in _TEAMS.items():
        for week, (a, b) in enumerate(_ROUNDS):
            game = "SAMPLE|%s|%d|%s|%s" % (div, week, teams[a], teams[b])
            for team, opp in ((teams[a], teams[b]), (teams[b], teams[a])):
                roster = next(r for r in rosters[div] if r["team"] == team)["players"]
                for p in roster:
                    if rng.random() < .14:          # missed this game
                        continue
                    ab = rng.choice([2, 3, 3, 3, 4, 4])
                    h = sum(rng.random() < skill[p["name"]] for _ in range(ab))
                    hr = 1 if (h and rng.random() < .13) else 0
                    b2 = max(0, min(sum(rng.random() < .35 for _ in range(h)), h - hr))
                    rec = {"game": game, "name": p["name"], "date": "", "opponent": opp,
                           "team": team, "division": div,
                           "ab": ab, "h": h, "b2": b2, "b3": 0, "hr": hr,
                           "r": min(rng.choice([0, 0, 1, 1, 2]) + hr, 3),
                           "rbi": min(rng.choice([0, 0, 1, 1, 2]) + hr, 4),
                           "bb": rng.choice([0, 0, 1])}
                    recs.append(rec)
    return rosters, recs


def sample_leaders():
    """The leaders structure the page template expects, built from pretend data."""
    rosters, recs = build()
    return lineups.compute_leaders(rosters, recs, set())
