"""
Manager portal — pages
----------------------
    /manager                    sign in (email + manager code)
    /manager/team               the manager's own team: upcoming games
    /manager/game/<id>          set the lineup for one game
    /manager/game/<id>/print    printable lineup + score sheet

A manager only ever sees the ONE team their email + code belong to. The sign-in
is checked again on every page, so changing or blanking a code on the
"Manager Access" tab locks that manager out within about a minute.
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

# Sign-in guesses: at most this many misses per address / per email in the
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


def _locked(email):
    return (_recent_misses("ip:" + _client_id()) >= _MAX_MISSES
            or _recent_misses("em:" + lineups._norm_email(email)) >= _MAX_MISSES)


def _note_miss(email):
    now = time.time()
    _misses.setdefault("ip:" + _client_id(), []).append(now)
    _misses.setdefault("em:" + lineups._norm_email(email), []).append(now)


def current_manager():
    """The access entry for the signed-in manager, or None. Re-checked against
    the sheet each time (the sheet is cached for a minute)."""
    s = session.get("mgr")
    if not s:
        return None
    for ent in lineups.access_entries():
        if not (ent["email"] and ent["code"] and ent["division"] and ent["team"]):
            continue
        if ent["email"] != s.get("email"):
            continue
        want = lineups.code_fingerprint(current_app.secret_key, ent["email"], ent["code"])
        if hmac.compare_digest(want, str(s.get("fp", ""))):
            return ent
    return None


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
    email = ""
    if request.method == "POST":
        email = request.form.get("email", "")
        code = request.form.get("code", "")
        if _locked(email):
            error = "Too many tries. Please wait about 15 minutes and try again."
        else:
            ent = lineups.find_manager(email, code)
            if ent is None:
                _note_miss(email)
                error = ("That email and manager code don't match. Please check "
                         "both and try again, or ask the league for help.")
            else:
                session["mgr"] = {"email": ent["email"],
                                  "fp": lineups.code_fingerprint(
                                      current_app.secret_key, ent["email"], ent["code"])}
                session.permanent = True      # stay signed in on their phone
                return redirect(url_for("manager.team_home"))
    return render_template("manager/login.html", page_title="Manager Sign-In",
                           error=error, email=email, configured=lineups.configured())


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
    for g in games:
        g["saved_in"] = saved.get(lineups.game_key(div, g))
    roster = lineups.team_roster(div, team)
    return render_template("manager/home.html", page_title=team, ent=ent,
                           games=games, roster_count=len(roster),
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
