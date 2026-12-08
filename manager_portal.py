"""
Manager portal — pages
----------------------
    /manager                    sign in (team + last name + email)
    /manager/team               the manager's own team: upcoming games
    /manager/game/<id>          set the lineup for one game
    /manager/game/<id>/print    printable lineup + score sheet
    /manager/game/<id>/stats    enter the game's numbers after it's played
    /manager/stats              the team's season totals so far, who is shown on
                                the public League Leaders page, and each player's
                                private link to their own stats

A manager signs in with their team, last name and email address. The name has to
match the player marked as manager (an X in the Manager column) on the Players
tab, and the email has to match the one on file for that player in the JSSA
Players tab, so there is nothing separate to maintain. A manager only ever sees that ONE team.
The sign-in is checked again on every page, so taking the X off someone locks
them out within about a minute.
"""

import functools
import hmac
import secrets
import time

from flask import (Blueprint, current_app, redirect, render_template, request,
                   session, url_for, abort)

import lineups
import sheets

bp = Blueprint("manager", __name__, url_prefix="/manager")

# Sign-in guesses: at most this many misses per address in the
# window, then a short lock. Kept in memory (resets on deploy) — it only has
# to stop someone guessing codes, not keep a record.
_MAX_MISSES = 8
_WINDOW = 15 * 60
_misses = {}


def _client_id():
    fwd = (request.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    return fwd or request.remote_addr or "?"


def _recent_misses(key):
    now = time.time()
    hits = [t for t in _misses.get(key, []) if now - t < _WINDOW]
    _misses[key] = hits
    return len(hits)


def _locked():
    return _recent_misses("ip:" + _client_id()) >= _MAX_MISSES


def _note_miss():
    _misses.setdefault("ip:" + _client_id(), []).append(time.time())


def current_manager():
    """The signed-in manager {division, team, name}, or None. Re-checked against
    the roster each time (which is cached for a short while)."""
    s = session.get("mgr")
    if not s:
        return None
    return lineups.find_manager(s.get("last", ""), s.get("div", ""),
                                s.get("team", ""), s.get("email", ""))


def manager_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        ent = current_manager()
        if ent is None:
            session.pop("mgr", None)
            return redirect(url_for("manager.login"))
        return view(ent, *args, **kwargs)
    return wrapped


def _csrf_token():
    tok = session.get("mgr_csrf")
    if not tok:
        tok = session["mgr_csrf"] = secrets.token_urlsafe(24)
    return tok


def _csrf_ok():
    return hmac.compare_digest(str(session.get("mgr_csrf", "")),
                               str(request.form.get("csrf", "")))


@bp.app_context_processor
def _inject():
    return {"csrf_token": _csrf_token}


# ---------------------------------------------------------------------------
@bp.route("/", methods=["GET", "POST"])
@bp.route("", methods=["GET", "POST"])
def login():
    if request.method == "GET" and current_manager() is not None:
        return redirect(url_for("manager.team_home"))
    error = None
    last = ""
    email = ""
    chosen = ""
    teams = lineups.manager_teams() if lineups.configured() else []
    if request.method == "POST":
        last = request.form.get("last_name", "")
        email = request.form.get("email", "")
        chosen = request.form.get("team", "")
        div, _, team = chosen.partition("|")
        if _locked():
            error = "Too many tries. Please wait about 15 minutes and try again."
        else:
            ent = lineups.find_manager(last, div, team, email) if team else None
            if ent is None:
                _note_miss()
                error = ("We couldn't match those details to the manager of that "
                         "team. Please check your team, last name and email "
                         "address, or ask the league for help.")
            else:
                session["mgr"] = {"last": lineups._norm_name(last),
                                  "email": email.strip().lower(),
                                  "div": ent["division"], "team": ent["team"]}
                session.permanent = True      # stay signed in on their phone
                return redirect(url_for("manager.team_home"))
    return render_template("manager/login.html", page_title="Manager Sign-In",
                           error=error, last=last, email=email, chosen=chosen, teams=teams,
                           configured=lineups.configured())


@bp.route("/logout", methods=["POST"])
def logout():
    session.pop("mgr", None)
    return redirect(url_for("manager.login"))


@bp.route("/team")
@manager_required
def team_home(ent):
    div, team = ent["division"], ent["team"]
    games = lineups.team_games(div, team)
    saved = lineups.saved_game_keys(team)
    stats = lineups.saved_stat_counts(team)
    for g in games:
        g["saved_in"] = saved.get(lineups.game_key(div, g))
        g["stats_in"] = stats.get(lineups.game_key(div, g))
    # Earlier games only matter for entering stats / reprinting, so list the
    # ones that had a lineup saved (most recent first).
    earlier = []
    for g in lineups.team_games(div, team, earlier=True):
        key = lineups.game_key(div, g)
        if key in saved:
            g["saved_in"], g["stats_in"] = saved[key], stats.get(key)
            earlier.append(g)
    roster = lineups.team_roster(div, team)
    return render_template("manager/home.html", page_title=team, ent=ent,
                           games=games, earlier=earlier[:10],
                           roster_count=len(roster),
                           flash=request.args.get("saved"))


def _game_or_404(ent, token):
    g = lineups.find_game(ent["division"], ent["team"], token)
    if g is None:
        abort(404)
    return g


@bp.route("/game/<token>", methods=["GET", "POST"])
@manager_required
def lineup_page(ent, token):
    div, team = ent["division"], ent["team"]
    game = _game_or_404(ent, token)
    problems, warnings, rows = [], [], None
    if request.method == "POST":
        if not _csrf_ok():
            abort(400)
        names = request.form.getlist("name")
        entries, problems, warnings = lineups.clean_lineup(
            div, team, names, request.form.getlist("pos"),
            request.form.getlist("status"))
        if not problems:
            try:
                lineups.save_lineup(div, team, game, entries)
            except Exception:
                problems.append("Sorry — the lineup could not be saved just now. "
                                "Nothing was lost on this page; please try again in a moment.")
            else:
                return redirect(url_for("manager.team_home", saved=token))
        rows = entries or None
        if rows is None:
            rows = [{"name": n, "pos": "", "status": "IN", "sub": False} for n in names]
    if rows is None:
        rows = lineups.editor_rows(div, team, game)
    return render_template(
        "manager/lineup.html", page_title="Set Lineup", ent=ent, game=game,
        rows=rows, positions=lineups.POSITIONS,
        pool=lineups.sub_pool(div, team), problems=problems, warnings=warnings,
        has_saved=lineups.saved_lineup(div, team, game) is not None)


@bp.route("/game/<token>/print")
@manager_required
def print_sheet(ent, token):
    div, team = ent["division"], ent["team"]
    game = _game_or_404(ent, token)
    saved = lineups.saved_lineup(div, team, game)
    if not saved:
        return redirect(url_for("manager.lineup_page", token=token))
    batters = [r for r in saved if r["status"] == "IN"]
    outs = [r for r in saved if r["status"] != "IN"]
    label = dict(lineups.POSITIONS)
    # Always show at least 12 lines so a late arrival can be written in.
    blanks = max(0, 12 - len(batters))
    rows_total = len(batters) + blanks
    row_h = max(0.30, min(0.44, 5.0 / max(rows_total, 1)))
    return render_template("manager/print.html", ent=ent, game=game,
                           batters=batters, outs=outs, blanks=blanks,
                           row_h=round(row_h, 3), innings=7,
                           pos_label=label)


def _stat_rows_for_form(batters, saved):
    out = []
    for b in batters:
        have = saved.get(b["name"].lower(), {})
        out.append(dict({k: have.get(k, 0) for k, _ in lineups.STAT_FIELDS},
                        name=b["name"], pos=b["pos"], sub=b["sub"]))
    return out


@bp.route("/game/<token>/stats", methods=["GET", "POST"])
@manager_required
def stats_page(ent, token):
    div, team = ent["division"], ent["team"]
    game = _game_or_404(ent, token)
    lineup = lineups.saved_lineup(div, team, game)
    batters = [r for r in (lineup or []) if r["status"] == "IN"]
    if not batters:
        return redirect(url_for("manager.lineup_page", token=token))
    problems, warnings, saved_ok = [], [], False
    if request.method == "POST":
        if not _csrf_ok():
            abort(400)
        form = {k: request.form.getlist(k)
                for k in ["name"] + [k for k, _ in lineups.STAT_FIELDS]}
        rows, problems = lineups.clean_stats(batters, form)
        if not problems:
            try:
                lineups.save_stats(div, team, game, rows)
                saved_ok = True
                warnings = lineups.stat_warnings(rows, game)
            except Exception:
                problems.append("Sorry — the stats could not be saved just now. "
                                "Nothing was lost on this page; please try again in a moment.")
        shown = _stat_rows_for_form(batters, {r["name"].lower(): r for r in rows})
    else:
        shown = _stat_rows_for_form(batters, lineups.saved_stats(div, team, game))
    return render_template("manager/stats.html", page_title="Game Stats", ent=ent,
                           game=game, rows=shown, fields=lineups.STAT_FIELDS,
                           problems=problems, warnings=warnings, saved_ok=saved_ok)


@bp.route("/stats")
@manager_required
def team_stats(ent):
    rows, total = lineups.team_totals(ent["team"])
    hidden = lineups.hidden_names(ent["team"])
    roster = [p["name"] for p in lineups.team_roster(ent["division"], ent["team"])]
    links = lineups.team_links(ent["team"])
    base = (request.headers.get("X-Forwarded-Proto", request.scheme).split(",")[0].strip()
            + "://" + request.host)
    return render_template("manager/team_stats.html", page_title="Team Stats",
                           ent=ent, rows=rows, total=total,
                           fields=lineups.STAT_FIELDS, roster=roster,
                           hidden=hidden, saved=request.args.get("privacy"),
                           links=links, base=base, link_msg=request.args.get("links"))


@bp.route("/stats/privacy", methods=["POST"])
@manager_required
def team_privacy(ent):
    """Which of this team's players appear on the public League Leaders page.
    Ticked = shown; anyone left unticked is hidden. Hiding never removes their
    numbers from the team's own stats page."""
    if not _csrf_ok():
        abort(400)
    roster = [p["name"] for p in lineups.team_roster(ent["division"], ent["team"])]
    try:
        lineups.save_hidden(ent["division"], ent["team"], roster,
                            request.form.getlist("show"))
        lineups._leaders_cache["ts"] = 0.0      # show the change right away
    except Exception:
        return redirect(url_for("manager.team_stats", privacy="failed"))
    return redirect(url_for("manager.team_stats", privacy="ok"))


@bp.route("/stats/links/create", methods=["POST"])
@manager_required
def links_create(ent):
    """Give every player on the roster who doesn't have one a private link."""
    if not _csrf_ok():
        abort(400)
    roster = [p["name"] for p in lineups.team_roster(ent["division"], ent["team"])]
    try:
        made = lineups.create_links(ent["division"], ent["team"], roster)
    except Exception:
        return redirect(url_for("manager.team_stats", links="failed") + "#links")
    return redirect(url_for("manager.team_stats", links="made%d" % made) + "#links")


@bp.route("/stats/links/reset", methods=["POST"])
@manager_required
def links_reset(ent):
    """Replace ONE player's link with a new one; the old link stops working."""
    if not _csrf_ok():
        abort(400)
    roster = [p["name"] for p in lineups.team_roster(ent["division"], ent["team"])]
    try:
        ok = lineups.reset_link(ent["division"], ent["team"],
                                request.form.get("player", ""), roster)
    except Exception:
        ok = False
    return redirect(url_for("manager.team_stats", links="reset" if ok else "failed") + "#links")
