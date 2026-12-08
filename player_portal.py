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
