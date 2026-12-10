"""
Player page — a player's OWN stats, reached only by a private link
-------------------------------------------------------------------
    /my-stats/<token>

The link is a long random string that a team manager creates and passes to the
player. There is no sign-in: holding the link is the key, so it shows only that
one player's own numbers (never anyone else's), is kept out of search engines,
and a manager can replace it at any time to make the old link stop working.
"""

import re

from flask import Blueprint, abort, make_response, render_template

import lineups

bp = Blueprint("player", __name__)

_TOKEN = re.compile(r"^[A-Za-z0-9_-]{8,64}$")


@bp.route("/my-stats/<token>")
def player_page(token):
    if not _TOKEN.match(token):
        abort(404)
    owner = lineups.link_owner(token)
    if owner is None:
        abort(404)
    total, games = lineups.player_card(owner["name"])
    resp = make_response(render_template(
        "player/stats.html", page_title=owner["name"], owner=owner,
        total=total, games=games, fields=lineups.STAT_FIELDS))
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    return resp


@bp.route("/team-page/<token>")
def team_page(token):
    """A team's shared page: the team batting average (and, if the manager chose,
    every team's average in the division). Teams only: never another team's players
    and never this team's individual averages. Reached only by the private link."""
    if not _TOKEN.match(token):
        abort(404)
    owner = lineups.share_owner(token)
    if owner is None:
        abort(404)
    table = lineups.division_team_table(owner["division"])
    mine = next((t for t in table if lineups._same_team(t["team"], owner["team"])), None)
    resp = make_response(render_template(
        "player/team.html", page_title=owner["team"], owner=owner, mine=mine,
        record=lineups.team_record(owner["division"], owner["team"]),
        table=table if owner["mode"] == "division" else None,
        ranked=sum(1 for t in table if t["shown"]), min_games=lineups.TEAM_MIN_GAMES))
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Robots-Tag"] = "noindex, nofollow, noarchive"
    return resp
