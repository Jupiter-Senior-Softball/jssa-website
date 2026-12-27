"""
Manager portal — pages
----------------------
    /manager                    sign in (team + last name)
    /manager/team               the manager's own team: upcoming games
    /manager/game/<id>          set the lineup for one game
    /manager/game/<id>/print    printable lineup + score sheet
    /manager/game/<id>/stats    enter the game's numbers after it's played
    /manager/stats              the team's season totals so far, who is shown on
                                the public League Leaders page, and each player's
                                private link to their own stats

A manager signs in with their team and last name. The name has to match the
player marked as manager (an X in the Manager column) on the Players tab, so
there is nothing separate to maintain. It runs on the honor system: no password
or email. A manager only ever sees that ONE team.
The sign-in is checked again on every page, so taking the X off someone locks
them out within about a minute.
"""

import functools
import hmac
import re
import secrets
import threading
import time

from flask import (Blueprint, current_app, make_response, redirect, render_template, request,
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
    if s.get("boss"):
        # Opened from the commissioner page: valid only while that code is current.
        code = sheets.commissioner_code()
        if not code or not hmac.compare_digest(code, str(s["boss"])):
            return None
        for t in lineups.all_teams():
            if t["division"] == s.get("div") and lineups._same_team(t["team"], s.get("team", "")):
                return {"division": t["division"], "team": t["team"], "name": "Commissioner"}
        return None
    tok = s.get("tok", "")
    if tok:
        # Signed in through a team's private link: the link must still be that
        # team's current one (so making a new link signs the old one out).
        # The link itself is the key, so no last name is needed.
        if lineups.team_link_token(s.get("team", "")) != tok:
            return None
        for t in lineups.all_teams():
            if t["division"] == s.get("div") and lineups._same_team(t["team"], s.get("team", "")):
                return {"division": t["division"], "team": t["team"],
                        "name": s.get("name") or "Team manager"}
        return None
    elif not lineups.open_signin_on():
        return None            # the general sign-in page has been turned off
    return lineups.find_manager(s.get("last", ""), s.get("div", ""),
                                s.get("team", ""))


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
    # Manager, scorekeeper and player pages are a separate area: no site menu,
    # no Board Portal link, nothing that leads into the rest of the website.
    return {"csrf_token": _csrf_token,
            "bare": (request.blueprint or "") in ("manager", "scorer", "player")}


# ---------------------------------------------------------------------------
@bp.route("/", methods=["GET", "POST"])
@bp.route("", methods=["GET", "POST"])
def login():
    if not lineups.open_signin_on():
        return render_template("manager/login.html", page_title="Manager Sign-In", error=None,
                               last="", chosen="", teams=[], configured=True, closed=True)
    if request.method == "GET" and current_manager() is not None:
        return redirect(url_for("manager.team_home"))
    error = None
    last = ""
    chosen = ""
    teams = lineups.manager_teams() if lineups.configured() else []
    if request.method == "POST":
        last = request.form.get("last_name", "")
        chosen = request.form.get("team", "")
        div, _, team = chosen.partition("|")
        if _locked():
            error = "Too many tries. Please wait about 15 minutes and try again."
        else:
            ent = lineups.find_manager(last, div, team) if team else None
            if ent is None:
                _note_miss()
                error = ("We couldn't match those details to the manager of that "
                         "team. Please check your team, last name, "
                         "or ask the league for help.")
            else:
                session["mgr"] = {"last": lineups._norm_name(last),
                                  "div": ent["division"], "team": ent["team"]}
                session.permanent = True      # stay signed in on their phone
                lineups.log_activity(ent["division"], ent["team"], ent["name"], "Signed in")
                return redirect(url_for("manager.team_home"))
    return render_template("manager/login.html", page_title="Manager Sign-In",
                           error=error, last=last, chosen=chosen, teams=teams,
                           configured=lineups.configured())


@bp.route("/t/<token>")
def link_login(token):
    """A team's private link. The address is the secret: opening it signs the
    manager in, no name needed. (?out=1 is the "you signed out" page.)"""
    if _locked():
        abort(429)
    owner = lineups.team_link_owner(token)
    if owner is None:
        _note_miss()
        abort(404)
    div, team = owner["division"], owner["team"]
    here = url_for("manager.link_login", token=token)
    if request.args.get("out"):
        return _private(make_response(render_template(
            "manager/login.html", page_title="Signed out", error=None, last="", chosen="",
            teams=[], configured=True, fixed_team=team, fixed_div=div, post_url=here,
            signed_out=True, reopen=here)))
    mgr = ""
    for t in lineups.manager_teams():
        if t["division"] == div and lineups._same_team(t["team"], team):
            mgr = t["managers"][0]["name"]
    session["mgr"] = {"div": div, "team": team, "tok": token, "name": mgr}
    session.permanent = True
    lineups.log_activity(div, team, mgr or "Team manager", "Signed in")
    return redirect(url_for("manager.team_home"))


def _boss_code(code):
    real = sheets.commissioner_code()
    return bool(real) and hmac.compare_digest(real, str(code))


@bp.route("/c/<code>")
def commissioner(code):
    """The commissioner's private page: every team, one tap each. The address
    is the secret (set in the Commissioner Link Code row of Site Settings)."""
    if _locked():
        abort(429)
    if not _boss_code(code):
        _note_miss()
        abort(404)
    resp = make_response(render_template("manager/commissioner.html", page_title="Commissioner",
                                         teams=lineups.all_teams(), code=code))
    return _private(resp)


@bp.route("/c/<code>/open")
def commissioner_open(code):
    if _locked():
        abort(429)
    if not _boss_code(code):
        _note_miss()
        abort(404)
    div, team = request.args.get("div", ""), request.args.get("team", "")
    for t in lineups.all_teams():
        if t["division"] == div and t["team"] == team:
            session["mgr"] = {"boss": code, "div": div, "team": team}
            session.permanent = True
            lineups.log_activity(div, team, "Commissioner", "Opened as commissioner")
            return _private(redirect(url_for("manager.team_home")))
    abort(404)


# ---------------------------------------------------------------------------
# Sample pages (made-up team and numbers; no sign-in, nothing is read or saved)
# ---------------------------------------------------------------------------
def _demo_base():
    return (request.headers.get("X-Forwarded-Proto", request.scheme).split(",")[0].strip()
            + "://" + request.host + "/manager/demo")


def _abs_url(endpoint, **kw):
    proto = request.headers.get("X-Forwarded-Proto", request.scheme).split(",")[0].strip()
    return proto + "://" + request.host + url_for(endpoint, **kw)


def _demo(template, ctx):
    resp = make_response(render_template(template, **ctx))
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


@bp.route("/demo")
def demo_team():
    import demo_data
    return _demo("manager/team_stats.html", demo_data.team_context(_demo_base()))


@bp.route("/demo/my-stats/<token>")
@bp.route("/demo/player")
def demo_player(token=""):
    import demo_data
    return _demo("player/stats.html", demo_data.player_context())


@bp.route("/demo/team-page/<token>")
@bp.route("/demo/team-page")
def demo_shared(token=""):
    import demo_data
    return _demo("player/team.html", demo_data.shared_team_context())


# --- Practice mode: a pretend game managers can play with. Public, noindex,
# --- nothing is read from or saved to the sheets.
@bp.route("/practice")
def practice_home():
    return _demo("manager/practice.html", {"page_title": "Practice Area"})


def _g():
    return request.args.get("g", "")


def _gkw():
    g = _g()
    return {"g": g} if g else {}


@bp.route("/practice/lineup", methods=["GET", "POST"])
def practice_lineup():
    import demo_data
    if request.method == "POST":
        # The ORIGINAL practice sandbox (fixed sample names) stays exactly as
        # stateless as before: nothing it submits is kept. "Set up today's
        # game" (is_custom=1) instead packs the typed-in team right into the
        # NEXT page's own address, so that one link always shows the same
        # team -- a phone's Home Screen icon, Safari itself, and Private
        # Browsing each keep their own separate "memory" and don't share it
        # with one another, so anything remembered behind the scenes can
        # look like it vanished when opened a different way. A plain link
        # doesn't have that problem.
        is_custom = request.form.get("is_custom") == "1"
        names = request.form.getlist("name")
        poss = request.form.getlist("pos")
        stats = request.form.getlist("status")
        rows = [{"name": n, "pos": (poss[i] if i < len(poss) else ""),
                 "status": (stats[i] if i < len(stats) else "IN"),
                 "sub": n in {x for t in demo_data.practice_pool() for x in t["players"]}}
                for i, n in enumerate(names) if n.strip()]
        team_name = request.form.get("team_name", "").strip()[:60]
        opp_name = request.form.get("opp_name", "").strip()[:60]
        if is_custom:
            if not rows:
                return redirect(url_for("manager.practice_lineup", blank=1))
            tok = demo_data.encode_custom(team_name, opp_name, rows)
            return redirect(url_for("manager.practice_print", g=tok))
        game = demo_data.practice_game()
        ent = {"team": team_name or demo_data.practice_team_name(),
               "division": demo_data.DIV, "name": "Practice"}
        batters = [r for r in rows if r["status"] == "IN"]
        outs = [r for r in rows if r["status"] != "IN"]
        blanks = max(0, 12 - len(batters))
        row_h = max(0.30, min(0.44, 4.8 / max(len(batters) + blanks, 1)))
        return _demo("manager/print.html", dict(
            ent=ent, game=game, batters=batters, outs=outs, blanks=blanks, row_h=round(row_h, 3),
            innings=9, pos_label=dict(lineups.POSITIONS), practice=True,
            back_url=url_for("manager.practice_lineup")))
    is_custom = bool(request.args.get("blank")) or bool(demo_data._custom())
    if request.args.get("blank"):
        rows = []
        team_label = "Your team"
        team_in, opp_in = "", ""
    else:
        rows = demo_data.practice_rows()
        team_label = demo_data.practice_team_name()
        team_in, opp_in = demo_data.practice_inputs()
    game = demo_data.practice_game()
    ent = {"team": team_label, "division": demo_data.DIV, "name": "Practice"}
    try:
        roster_players = lineups.all_roster_players() if lineups.configured() else []
    except Exception:
        roster_players = []     # the player picker is a nicety -- typing a name always still works
    return _demo("manager/lineup.html", dict(
        page_title="Practice: Set Lineup", ent=ent, game=game, rows=rows, is_custom=is_custom,
        positions=lineups.POSITIONS, pool=demo_data.practice_pool(), problems=[], warnings=[],
        has_saved=True, practice=True, back_url=url_for("manager.practice_home"),
        form_action=url_for("manager.practice_lineup"), team_name=team_in,
        opp_name=opp_in, roster_players=roster_players))


@bp.route("/practice/print")
def practice_print():
    """The printable score sheet for a "set up today's game" lineup, reached
    straight from its own bookmarked or Home-Screen-saved link (?g=...) --
    not just right after tapping Save. Falls back to the setup form if that
    link is missing or broken."""
    import demo_data
    if not demo_data._custom():
        return redirect(url_for("manager.practice_lineup", blank=1))
    rows = demo_data.practice_rows()
    game = demo_data.practice_game()
    ent = {"team": demo_data.practice_team_name(), "division": demo_data.DIV, "name": "Practice"}
    batters = [r for r in rows if r["status"] == "IN"]
    outs = [r for r in rows if r["status"] != "IN"]
    blanks = max(0, 12 - len(batters))
    row_h = max(0.30, min(0.44, 4.8 / max(len(batters) + blanks, 1)))
    return _demo("manager/print.html", dict(
        ent=ent, game=game, batters=batters, outs=outs, blanks=blanks, row_h=round(row_h, 3),
        innings=9, pos_label=dict(lineups.POSITIONS), practice=True,
        back_url=url_for("manager.practice_lineup", **_gkw()),
        score_url=url_for("manager.practice_score", **_gkw()),
        card_url=url_for("manager.practice_lineup_card", **_gkw()),
        share_link=_abs_url("manager.practice_print", **_gkw())))


def _card_row_h(n):
    """Each row's height on the one-page lineup card, scaled down for a
    bigger roster so it always fits -- with real margin to spare, since
    different printers and "save as PDF" paths don't all honor the page's
    margins the same way."""
    return round(max(0.24, min(0.42, 3.6 / max(n, 1))), 3)


@bp.route("/practice/lineup-card")
def practice_lineup_card():
    """Just the batting order and positions, one page, portrait -- meant to be
    printed and posted at the field when the scoring itself happens on a
    phone or tablet instead of on paper."""
    import demo_data
    if not demo_data._custom():
        return redirect(url_for("manager.practice_lineup", blank=1))
    rows = demo_data.practice_rows()
    game = demo_data.practice_game()
    ent = {"team": demo_data.practice_team_name(), "division": demo_data.DIV, "name": "Practice"}
    batters = [r for r in rows if r["status"] == "IN"]
    outs = [r for r in rows if r["status"] != "IN"]
    return _demo("manager/lineup_card.html", dict(
        ent=ent, game=game, batters=batters, outs=outs, practice=True,
        row_h=_card_row_h(len(batters)),
        back_url=url_for("manager.practice_lineup", **_gkw()),
        print_url=url_for("manager.practice_print", **_gkw())))


@bp.route("/practice/score")
def practice_score():
    import demo_data
    game = demo_data.practice_game()
    cfg = demo_data.practice_score_cfg()
    # The page builds the final address as result_url + <score token> + g_suffix --
    # the score token has to land in the middle (it's part of the path, the g
    # token is part of the query string), not just appended to the end of
    # whatever this string already contains.
    cfg["result_url"] = url_for("manager.practice_result_page", tok="TOKEN").replace("TOKEN", "")
    g = _g()
    cfg["g_suffix"] = ("?g=" + g) if g else ""
    resp = _demo("manager/score.html", dict(
        page_title="Practice: Score the Game",
        ent={"team": demo_data.practice_team_name(), "division": demo_data.DIV},
        game=game, cfg=cfg, sw_url=url_for("manager.score_sw"),
        back_url=url_for("manager.practice_home"), practice=True))
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _practice_result_ctx(tok):
    import demo_data
    g = _g()
    suffix = ("?g=" + g) if g else ""
    base = _demo_base().rsplit("/demo", 1)[0] + "/practice/result/" + tok + suffix
    ctx = demo_data.practice_result_context(base, tok)
    if ctx is None:
        return None
    ctx["res_player"] = (url_for("manager.practice_result_player", tok=tok, i=int(list(ctx["links"].values())[0]), **_gkw())
                         if ctx["links"] else "")
    ctx["res_team"] = url_for("manager.practice_result_page", tok=tok, **_gkw())
    ctx["tok"] = tok
    ctx["g"] = g
    return ctx


@bp.route("/practice/result/<tok>")
def practice_result_page(tok):
    """What the real Team Stats page would show for the practice game just scored,
    next to four make-believe teams. Reads the score from the address; stores nothing."""
    ctx = _practice_result_ctx(tok)
    if ctx is None:
        return redirect(url_for("manager.practice_score", **_gkw()))
    return _demo("manager/team_stats.html", ctx)


_PRACTICE_EMAIL_PER_DAY = 6
_practice_email_log = {}


def _practice_email_allowed():
    key = (_client_id(), time.strftime("%Y-%m-%d"))
    for k in [k for k in _practice_email_log if k[1] != key[1]]:
        _practice_email_log.pop(k, None)
    if _practice_email_log.get(key, 0) >= _PRACTICE_EMAIL_PER_DAY:
        return False
    _practice_email_log[key] = _practice_email_log.get(key, 0) + 1
    return True


@bp.route("/practice/result/<tok>/email", methods=["POST"])
def practice_result_email(tok):
    """"Email me this summary" on a scored practice game -- sends the visitor
    their own copy of the team and player stats, through the same sender as
    every other league email. Nothing here is saved anywhere."""
    import demo_data
    ctx = _practice_result_ctx(tok)
    if ctx is None:
        return redirect(url_for("manager.practice_score", **_gkw()))
    addr = (request.form.get("email") or "").strip()
    if not re.match(r"^[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+$", addr):
        ctx["email_ok"] = False
        ctx["email_msg"] = "Please enter a valid email address, like name@example.com."
    elif not _practice_email_allowed():
        ctx["email_ok"] = False
        ctx["email_msg"] = "That's enough practice emails from here for today. Please try again tomorrow."
    else:
        subject, body = demo_data.practice_summary_message(ctx)
        res = lineups.send_practice_summary(addr, subject, body)
        ctx["email_ok"] = res["ok"]
        ctx["email_msg"] = res["note"]
    return _demo("manager/team_stats.html", ctx)


@bp.route("/practice/result/<tok>/my-stats/<int:i>")
def practice_result_player(tok, i):
    import demo_data
    ctx = demo_data.practice_player_context(tok, i)
    if ctx is None:
        return redirect(url_for("manager.practice_score", **_gkw()))
    ctx["res_team"] = url_for("manager.practice_result_page", tok=tok, **_gkw())
    ctx["res_player"] = url_for("manager.practice_result_player", tok=tok, i=i, **_gkw())
    return _demo("player/stats.html", ctx)


@bp.route("/guide")
def guide():
    """The how-to for managers. Open to anyone with the address (it shows no
    team information), so the link in the welcome email works before sign-in."""
    return render_template("manager/guide.html", page_title="Manager Guide")


@bp.route("/logout", methods=["POST"])
def logout():
    boss = (session.get("mgr") or {}).get("boss", "")
    tok = (session.get("mgr") or {}).get("tok", "")
    session.pop("mgr", None)
    if boss and _boss_code(boss):
        return redirect(url_for("manager.commissioner", code=boss))
    if tok and lineups.team_link_owner(tok):
        return redirect(url_for("manager.link_login", token=tok, out=1))
    return redirect(url_for("manager.login"))


@bp.route("/team")
@manager_required
def team_home(ent):
    div, team = ent["division"], ent["team"]
    lineups.note_visit(div, team, ent["name"])
    games = lineups.team_games(div, team)
    saved = lineups.saved_game_keys(team)
    stats = lineups.saved_stat_counts(team)
    for g in games:
        g["saved_in"] = saved.get(lineups.game_key(div, g))
        g["stats_in"] = stats.get(lineups.game_key(div, g))
    # Every game that is over (most recent first), whether or not a lineup was
    # saved: a manager who played without setting one can still add the lineup
    # afterwards and enter the stats.
    earlier = []
    for g in lineups.team_games(div, team, earlier=True):
        key = lineups.game_key(div, g)
        g["saved_in"], g["stats_in"] = saved.get(key), stats.get(key)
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
                lineups.log_activity(div, team, ent["name"], "Saved lineup", lineups.game_key(div, game))
                return redirect(url_for("manager.team_home", saved=token))
        rows = entries or None
        if rows is None:
            rows = [{"name": n, "pos": "", "status": "IN", "sub": False} for n in names]
    if rows is None:
        rows = lineups.editor_rows(div, team, game)
    has_saved = lineups.saved_lineup(div, team, game) is not None
    # The opponent's lineup only shows once you've saved your own -- same
    # courtesy as trading batting orders at the plate, nobody edits theirs
    # in response to what the other side already turned in.
    opp_lineup = lineups.opponent_lineup(div, team, game) if has_saved else None
    return render_template(
        "manager/lineup.html", page_title="Set Lineup", ent=ent, game=game,
        rows=rows, positions=lineups.POSITIONS,
        pool=lineups.sub_pool(div, team), problems=problems, warnings=warnings,
        has_saved=has_saved, opp_lineup=opp_lineup)


@bp.route("/game/<token>/print")
@manager_required
def print_sheet(ent, token):
    div, team = ent["division"], ent["team"]
    game = _game_or_404(ent, token)
    saved = lineups.saved_lineup(div, team, game)
    if not saved:
        return redirect(url_for("manager.lineup_page", token=token))
    lineups.log_activity(div, team, ent["name"], "Printed", lineups.game_key(div, game))
    batters = [r for r in saved if r["status"] == "IN"]
    outs = [r for r in saved if r["status"] != "IN"]
    label = dict(lineups.POSITIONS)
    # Always show at least 12 lines so a late arrival can be written in.
    blanks = max(0, 12 - len(batters))
    rows_total = len(batters) + blanks
    row_h = max(0.30, min(0.44, 4.8 / max(rows_total, 1)))
    return render_template("manager/print.html", ent=ent, game=game,
                           batters=batters, outs=outs, blanks=blanks,
                           row_h=round(row_h, 3), innings=9,
                           pos_label=label,
                           card_url=url_for("manager.lineup_card", token=token))


@bp.route("/game/<token>/lineup-card")
@manager_required
def lineup_card(ent, token):
    """Just the batting order and positions, one page, portrait -- meant to be
    printed and posted at the field when the scoring itself happens on a
    phone or tablet instead of on paper."""
    div, team = ent["division"], ent["team"]
    game = _game_or_404(ent, token)
    saved = lineups.saved_lineup(div, team, game)
    if not saved:
        return redirect(url_for("manager.lineup_page", token=token))
    batters = [r for r in saved if r["status"] == "IN"]
    outs = [r for r in saved if r["status"] != "IN"]
    return render_template("manager/lineup_card.html", ent=ent, game=game,
                           batters=batters, outs=outs, row_h=_card_row_h(len(batters)),
                           back_url=url_for("manager.print_sheet", token=token),
                           print_url=url_for("manager.print_sheet", token=token))


def _stat_rows_for_form(batters, saved):
    out = []
    for b in batters:
        have = saved.get(b["name"].lower(), {})
        out.append(dict({k: have.get(k, 0) for k, _ in lineups.STAT_FIELDS},
                        name=b["name"], pos=b["pos"], sub=b["sub"]))
    return out


def _stats_view(div, team, game, post_url, back_url, back_label, csrf_ok, scorer=False, who="", photo_url=""):
    """The stats form, shared by the signed-in manager and the team's private
    scorekeeper link. `csrf_ok` is a function (the scorekeeper link carries its
    own secret in the address instead of a cookie, so there is nothing to forge)."""
    lineup = lineups.saved_lineup(div, team, game)
    batters = [r for r in (lineup or []) if r["status"] == "IN"]
    if not batters:
        return None
    problems, warnings, saved_ok = [], [], False
    if request.method == "POST":
        if not csrf_ok():
            abort(400)
        form = {k: request.form.getlist(k)
                for k in ["name"] + [k for k, _ in lineups.STAT_FIELDS]}
        rows, problems = lineups.clean_stats(batters, form)
        if not problems:
            try:
                lineups.save_stats(div, team, game, rows)
                saved_ok = True
                lineups.log_activity(div, team, who or "Manager", "Saved stats", lineups.game_key(div, game))
                warnings = lineups.stat_warnings(rows, game)
            except Exception:
                problems.append("Sorry — the stats could not be saved just now. "
                                "Nothing was lost on this page; please try again in a moment.")
        shown = _stat_rows_for_form(batters, {r["name"].lower(): r for r in rows})
    else:
        shown = _stat_rows_for_form(batters, lineups.saved_stats(div, team, game))
    resp = make_response(render_template(
        "manager/stats.html", page_title="Game Stats", ent={"team": team, "division": div},
        game=game, rows=shown, fields=lineups.STAT_FIELDS, problems=problems,
        warnings=warnings, saved_ok=saved_ok, post_url=post_url, back_url=back_url,
        back_label=back_label, scorer=scorer,
        photo_url=photo_url if (photo_url and _photo_ready()) else ""))
    return resp



# ---------------------------------------------------------------------------
# Photo reader: a photo of the paper score sheet's totals fills in the stats
# form. Nothing is saved by this; the manager checks the numbers and saves.
# ---------------------------------------------------------------------------
_PHOTO_PER_DAY = 25
_photo_log = {}
_photo_jobs = {}


def _photo_allowed(div, team):
    """In-memory daily cap per team (resets on deploy) so a stray loop can't run up a bill."""
    key = (div, team, time.strftime("%Y-%m-%d"))
    for k in [k for k in _photo_log if k[2] != key[2]]:
        _photo_log.pop(k, None)
    if _photo_log.get(key, 0) >= _PHOTO_PER_DAY:
        return False
    _photo_log[key] = _photo_log.get(key, 0) + 1
    return True


def _photo_ready():
    try:
        return bool(sheets.photo_reader_key())
    except Exception:
        return False


def _photo_read(div, team, game, csrf_ok, who):
    from flask import jsonify
    import photo_reader
    if not csrf_ok():
        return jsonify(ok=False, error="Please sign in again."), 400
    key = sheets.photo_reader_key() if _photo_ready() else ""
    if not key:
        return jsonify(ok=False, error="The photo reader isn't switched on."), 200
    if (request.content_length or 0) > photo_reader.MAX_BYTES:
        return jsonify(ok=False, error="That photo is too large. Try again."), 200
    lineup = lineups.saved_lineup(div, team, game)
    names = [r["name"] for r in (lineup or []) if r["status"] == "IN"]
    if not names:
        return jsonify(ok=False, error="Set the lineup first."), 200
    if not _photo_allowed(div, team):
        return jsonify(ok=False, error="That's enough photo reads for today. Please type the numbers in."), 200
    # The reading can take longer than the web server allows one request to run
    # (about 30 seconds), so it happens in the background and the page asks for
    # the answer every couple of seconds.
    image, mime = request.get_data(), request.mimetype
    job = secrets.token_urlsafe(12)
    now = time.time()
    for k in [k for k, v in _photo_jobs.items() if now - v["t"] > 900]:
        _photo_jobs.pop(k, None)
    _photo_jobs[job] = {"t": now, "who": (div, team), "state": "working"}

    logger = current_app.logger

    def work():
        try:
            result = photo_reader.read_sheet(key, names, image, mime)
            out = dict(ok=True, **result)
            lineups.log_activity(div, team, who, "Read score-sheet photo", lineups.game_key(div, game))
        except photo_reader.ReadError as e:
            out = dict(ok=False, error=str(e))
        except Exception as e:
            logger.exception("photo reader crashed")
            out = dict(ok=False, error="The photo reader had a problem. Please type the numbers in. [ref: %s]" % type(e).__name__)
        _photo_jobs[job].update(state="done", out=out)

    threading.Thread(target=work, daemon=True).start()
    return jsonify(ok=True, job=job), 200


def _photo_poll(div, team, job):
    from flask import jsonify
    j = _photo_jobs.get(job)
    if not j or j["who"] != (div, team):
        return jsonify(ok=False, error="That photo read has expired. Please try again."), 200
    if j["state"] != "done":
        return jsonify(ok=True, working=True), 200
    _photo_jobs.pop(job, None)
    return jsonify(j["out"]), 200


@bp.route("/game/<token>/stats/photo", methods=["POST"])
@manager_required
def stats_photo(ent, token):
    game = _game_or_404(ent, token)
    ok = lambda: hmac.compare_digest(str(session.get("mgr_csrf", "")), request.headers.get("X-CSRF-Token", ""))
    return _photo_read(ent["division"], ent["team"], game, ok, ent["name"])


@bp.route("/game/<token>/stats/photo/<job>")
@manager_required
def stats_photo_result(ent, token, job):
    _game_or_404(ent, token)
    return _photo_poll(ent["division"], ent["team"], job)


@bp.route("/game/<token>/stats", methods=["GET", "POST"])
@manager_required
def stats_page(ent, token):
    game = _game_or_404(ent, token)
    resp = _stats_view(ent["division"], ent["team"], game,
                       url_for("manager.stats_page", token=token),
                       url_for("manager.team_home"), "← Back to my games", _csrf_ok,
                       who=ent["name"], photo_url=url_for("manager.stats_photo", token=token))
    if resp is None:
        return redirect(url_for("manager.lineup_page", token=token))
    return resp


# ---------------------------------------------------------------------------
# Live scoring (phone / iPad). The page keeps every play on the device, works
# with no signal, and sends the running totals here whenever it is online.
# ---------------------------------------------------------------------------
_SW_JS = """
const C='jssa-score-v1';
self.addEventListener('install',e=>self.skipWaiting());
self.addEventListener('activate',e=>e.waitUntil(self.clients.claim()));
self.addEventListener('fetch',e=>{
  const r=e.request,u=new URL(r.url);
  if(r.method!=='GET'||u.origin!==location.origin||!/\\/score$/.test(u.pathname))return;
  e.respondWith(fetch(r).then(res=>{const c=res.clone();caches.open(C).then(k=>k.put(r,c));return res})
    .catch(()=>caches.match(r)));
});
"""


def _sw_response():
    resp = make_response(_SW_JS)
    resp.headers["Content-Type"] = "application/javascript"
    resp.headers["Cache-Control"] = "no-cache"
    return resp


def _score_view(div, team, game, save_url, sw_url, back_url, csrf, scorer):
    lineup = lineups.saved_lineup(div, team, game)
    batters = [r for r in (lineup or []) if r["status"] == "IN"]
    if not batters:
        return None
    saved = lineups.saved_stats(div, team, game)
    keys = [k for k, _ in lineups.STAT_FIELDS]
    cfg = {
        "key": "jssa-score:%s:%s" % (team.lower(), game["token"]),
        "save_url": save_url, "csrf": csrf, "keys": keys,
        "players": [{"name": b["name"], "pos": b["pos"], "sub": bool(b["sub"]),
                     "base": {k: int((saved.get(b["name"].lower()) or {}).get(k, 0) or 0) for k in keys}}
                    for b in batters],
        "had_saved": bool(saved),
        "stamp": lineups.saved_stamp(div, team, game),
        "team": team, "opp": game.get("opponent", "Opponent"),
    }
    resp = make_response(render_template(
        "manager/score.html", page_title="Score the Game", ent={"team": team, "division": div},
        game=game, cfg=cfg, sw_url=sw_url, back_url=back_url))
    return resp


def _score_save(div, team, game, csrf_ok, who):
    """JSON in: {totals: {player: {ab, r, h, ...}}}. Same checks and the same
    save as the typed-in stats form."""
    from flask import jsonify
    if not csrf_ok():
        return jsonify(ok=False, problems=["Please sign in again."]), 400
    lineup = lineups.saved_lineup(div, team, game)
    batters = [r for r in (lineup or []) if r["status"] == "IN"]
    data = request.get_json(silent=True) or {}
    # Two phones scoring the same game: the last save replaces the first. If the
    # saved numbers changed since this phone last looked, say so instead of
    # quietly overwriting them (the phone then asks which numbers to keep).
    since = data.get("since")
    if since is not None and not data.get("force"):
        now = lineups.saved_stamp(div, team, game)
        if now and str(since) != now:
            return jsonify(ok=False, conflict=True, stamp=now), 200
    totals = data.get("totals") if isinstance(data.get("totals"), dict) else {}
    form = {"name": [b["name"] for b in batters]}
    for k, _ in lineups.STAT_FIELDS:
        form[k] = [str(int(totals.get(b["name"], {}).get(k, 0)))
                   if str(totals.get(b["name"], {}).get(k, 0)).lstrip("-").isdigit() else "x"
                   for b in batters]
    rows, problems = lineups.clean_stats(batters, form)
    if problems:
        return jsonify(ok=False, problems=problems), 200
    try:
        lineups.save_stats(div, team, game, rows)
    except Exception:
        return jsonify(ok=False, problems=["The website couldn't save just now. Your plays are safe on this device."]), 200
    lineups.log_activity(div, team, who, "Saved stats (live)", lineups.game_key(div, game))
    return jsonify(ok=True, warnings=lineups.stat_warnings(rows, game),
                   stamp=lineups.saved_stamp(div, team, game)), 200


@bp.route("/sw.js")
def score_sw():
    return _sw_response()


@bp.route("/game/<token>/score")
@manager_required
def score_page(ent, token):
    game = _game_or_404(ent, token)
    resp = _score_view(ent["division"], ent["team"], game,
                       url_for("manager.score_save", token=token), url_for("manager.score_sw"),
                       url_for("manager.team_home"), _csrf_token(), False)
    if resp is None:
        return redirect(url_for("manager.lineup_page", token=token))
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.route("/game/<token>/score/save", methods=["POST"])
@manager_required
def score_save(ent, token):
    game = _game_or_404(ent, token)
    ok = lambda: hmac.compare_digest(str(session.get("mgr_csrf", "")), request.headers.get("X-CSRF-Token", ""))
    return _score_save(ent["division"], ent["team"], game, ok, ent["name"])


@bp.route("/stats")
@manager_required
def team_stats(ent):
    rows, total = lineups.team_totals(ent["team"])
    hidden = lineups.hidden_names(ent["team"])
    roster = [p["name"] for p in lineups.team_roster(ent["division"], ent["team"])]
    links = lineups.team_links(ent["team"])
    base = (request.headers.get("X-Forwarded-Proto", request.scheme).split(",")[0].strip()
            + "://" + request.host)
    plink = lineups.player_link_status(ent["team"], roster, base)
    table = lineups.division_team_table(ent["division"])
    mine = next((t for t in table if lineups._same_team(t["team"], ent["team"])), None)
    record = lineups.team_record(ent["division"], ent["team"])
    return render_template("manager/team_stats.html", page_title="Team Stats",
                           ent=ent, rows=rows, total=total, stats_ok=lineups.stats_read_ok(),
                           table=table, mine=mine, record=record, plink=plink,
                           send_msg=request.args.get("send"), send_names=request.args.get("names", ""),
                           send_n=request.args.get("n", ""),
                           ranked=sum(1 for t in table if t["shown"]),
                           min_games=lineups.TEAM_MIN_GAMES,
                           share=lineups.share_info(ent["team"]), share_msg=request.args.get("share"),
                           fields=lineups.STAT_FIELDS, roster=roster,
                           hidden=hidden, saved=request.args.get("privacy"),
                           links=links, base=base, link_msg=request.args.get("links"),
                           scorer=lineups.scorer_token(ent["team"]),
                           scorer_msg=request.args.get("scorer"))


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


_SEND_PER_DAY = 3
_send_log = {}


@bp.route("/stats/links/send", methods=["POST"])
@manager_required
def links_send(ent):
    """Email every player on this team their OWN link (one click). The manager
    never sees anyone's address; players without one are listed by name."""
    if not _csrf_ok():
        abort(400)
    key = (ent["team"], time.strftime("%Y-%m-%d"))
    for k in [k for k in _send_log if k[1] != key[1]]:
        _send_log.pop(k, None)
    if _send_log.get(key, 0) >= _SEND_PER_DAY:
        return redirect(url_for("manager.team_stats", send="limit") + "#links")
    _send_log[key] = _send_log.get(key, 0) + 1
    roster = [p["name"] for p in lineups.team_roster(ent["division"], ent["team"])]
    base = (request.headers.get("X-Forwarded-Proto", request.scheme).split(",")[0].strip()
            + "://" + request.host)
    try:
        res = lineups.send_player_links(ent["division"], ent["team"], roster, base, ent["name"])
        lineups.log_activity(ent["division"], ent["team"], ent["name"], "Emailed player links",
                             "%d sent" % res["sent"])
    except Exception:
        return redirect(url_for("manager.team_stats", send="failed") + "#links")
    if res["note"] and not res["sent"] and not res["no_email"] and not res["failed"]:
        return redirect(url_for("manager.team_stats", send="off", names=res["note"]) + "#links")
    return redirect(url_for("manager.team_stats", send="done", n=res["sent"],
                            names=", ".join(res["no_email"] + res["failed"]) + ("|" + res["note"] if res["note"] else "")) + "#links")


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


@bp.route("/stats/share", methods=["POST"])
@manager_required
def share_make(ent):
    """Create the team page link, change what it shows, or replace the link."""
    if not _csrf_ok():
        abort(400)
    mode = request.form.get("mode", "team")
    fresh = request.form.get("fresh") == "1"
    try:
        had = lineups.share_info(ent["team"])
        lineups.make_share_link(ent["division"], ent["team"], mode, new_token=fresh)
        lineups.log_activity(ent["division"], ent["team"], ent["name"], "Team page link", mode)
    except Exception:
        return redirect(url_for("manager.team_stats", share="failed") + "#share")
    msg = "new" if (had and fresh) else ("updated" if had else "made")
    return redirect(url_for("manager.team_stats", share=msg) + "#share")


@bp.route("/stats/share/off", methods=["POST"])
@manager_required
def share_off(ent):
    if not _csrf_ok():
        abort(400)
    try:
        lineups.turn_off_share_link(ent["team"])
    except Exception:
        return redirect(url_for("manager.team_stats", share="failed") + "#share")
    return redirect(url_for("manager.team_stats", share="off") + "#share")


@bp.route("/scorekeeper/make", methods=["POST"])
@manager_required
def scorer_make(ent):
    """Create the team's scorekeeper link, or replace it with a fresh one."""
    if not _csrf_ok():
        abort(400)
    try:
        had = bool(lineups.scorer_token(ent["team"]))
        lineups.make_scorer_link(ent["division"], ent["team"])
    except Exception:
        return redirect(url_for("manager.team_stats", scorer="failed") + "#scorer")
    return redirect(url_for("manager.team_stats", scorer="new" if had else "made") + "#scorer")


@bp.route("/scorekeeper/off", methods=["POST"])
@manager_required
def scorer_off(ent):
    if not _csrf_ok():
        abort(400)
    try:
        lineups.turn_off_scorer_link(ent["team"])
    except Exception:
        return redirect(url_for("manager.team_stats", scorer="failed") + "#scorer")
    return redirect(url_for("manager.team_stats", scorer="off") + "#scorer")


# ---------------------------------------------------------------------------
# The scorekeeper's pages — reached only through the team's private link.
# They show one team's game list and its stats forms; nothing else.
# ---------------------------------------------------------------------------
scorer_bp = Blueprint("scorer", __name__, url_prefix="/scorekeeper")


def _private(resp):
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _scorer_team(token):
    if _locked():
        abort(429)
    owner = lineups.scorer_owner(token)
    if owner is None:
        _note_miss()
        abort(404)
    return owner


@scorer_bp.route("/<token>")
def home(token):
    owner = _scorer_team(token)
    games = lineups.stat_games(owner["division"], owner["team"])
    return _private(make_response(render_template(
        "manager/scorer_home.html", page_title=owner["team"], owner=owner,
        games=games, token=token)))


@scorer_bp.route("/<token>/game/<gtoken>", methods=["GET", "POST"])
def stats(token, gtoken):
    owner = _scorer_team(token)
    div, team = owner["division"], owner["team"]
    game = lineups.find_game(div, team, gtoken)
    if game is None:
        abort(404)
    resp = _stats_view(div, team, game, url_for("scorer.stats", token=token, gtoken=gtoken),
                       url_for("scorer.home", token=token), "← Back to the game list",
                       lambda: True, scorer=True, who="Scorekeeper",
                       photo_url=url_for("scorer.stats_photo", token=token, gtoken=gtoken))
    if resp is None:
        return redirect(url_for("scorer.home", token=token))
    return _private(resp)


@scorer_bp.route("/<token>/game/<gtoken>/stats/photo", methods=["POST"])
def stats_photo(token, gtoken):
    owner = _scorer_team(token)
    div, team = owner["division"], owner["team"]
    game = lineups.find_game(div, team, gtoken)
    if game is None:
        abort(404)
    return _photo_read(div, team, game, lambda: True, "Scorekeeper")


@scorer_bp.route("/<token>/game/<gtoken>/stats/photo/<job>")
def stats_photo_result(token, gtoken, job):
    owner = _scorer_team(token)
    return _photo_poll(owner["division"], owner["team"], job)


@scorer_bp.route("/sw.js")
def score_sw():
    return _sw_response()


@scorer_bp.route("/<token>/game/<gtoken>/score")
def score_page(token, gtoken):
    owner = _scorer_team(token)
    div, team = owner["division"], owner["team"]
    game = lineups.find_game(div, team, gtoken)
    if game is None:
        abort(404)
    resp = _score_view(div, team, game, url_for("scorer.score_save", token=token, gtoken=gtoken),
                       url_for("scorer.score_sw"), url_for("scorer.home", token=token), "", True)
    if resp is None:
        return redirect(url_for("scorer.home", token=token))
    return _private(resp)


@scorer_bp.route("/<token>/game/<gtoken>/score/save", methods=["POST"])
def score_save(token, gtoken):
    owner = _scorer_team(token)
    div, team = owner["division"], owner["team"]
    game = lineups.find_game(div, team, gtoken)
    if game is None:
        abort(404)
    return _score_save(div, team, game, lambda: True, "Scorekeeper")
