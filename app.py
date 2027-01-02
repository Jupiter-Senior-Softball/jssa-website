"""
Jupiter Senior Softball Association — website
---------------------------------------------
Public site + a simple admin area for posting game-day weather/cancellation
updates and announcements, which drive the live banner on the homepage.

Admin content is stored in a dedicated "JSSA Website Content" Google Sheet via
a service account (see sheets.py). Everything degrades gracefully if that isn't
configured yet: the public site runs normally and /admin shows a setup notice.

Run locally:
    pip install -r requirements.txt
    python app.py            # http://localhost:5000

Production (Render uses render.yaml):
    gunicorn app:app

Environment variables (set in Render):
    SECRET_KEY                   — random string for signing sessions
    GOOGLE_SERVICE_ACCOUNT_JSON  — full service-account key JSON
    SHEET_ID                     — id of the JSSA Website Content sheet

The Board Portal password is NOT an env var — it's the "Admin Password" row
on the Site Passwords / Site Settings tab of the private control sheet,
so Tom can change it himself without Render access.
"""

import os
import hmac
import time
import datetime
import functools
import re
import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from flask import (
    Flask, render_template, jsonify, abort, make_response,
    request, redirect, url_for, session,
)

import sheets
import cutout
import calendar_feed

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-only-insecure-key")

# Team-manager portal (/manager): lineups and printable score sheets.
import lineups  # noqa: E402
import manager_portal  # noqa: E402
import player_portal  # noqa: E402
app.register_blueprint(manager_portal.bp)
app.register_blueprint(manager_portal.scorer_bp)
app.register_blueprint(player_portal.bp)


@app.after_request
def _revalidate_html(resp):
    """Tell browsers to always check for the freshest page (HTML only), so a
    deploy is seen immediately instead of a stale cached copy. An ETag keeps it
    cheap: unchanged pages return a tiny 304, not the whole page again. Images,
    CSS and other assets keep their own caching."""
    try:
        if (request.method == "GET" and resp.status_code == 200
                and resp.headers.get("Content-Type", "").startswith("text/html")
                and "Cache-Control" not in resp.headers):   # a page that sets its own (private pages: no-store) keeps it
            resp.headers["Cache-Control"] = "no-cache"
            resp.add_etag()
            resp.make_conditional(request)
    except Exception:
        pass
    return resp


@app.context_processor
def _season_context():
    """Make the season switch available to every template — the homepage
    buttons and the shared main menu both read it. Any hiccup reading the
    sheet falls back to PICKUP, i.e. the site behaves exactly as it does now.

    Adding ?season=league (or ?season=pickup) to any address previews the other
    season for that one page view only. Nothing is saved and nobody else sees a
    thing — handy for checking a season over before flipping the real switch."""
    try:
        mode = sheets.season_mode()
        name = sheets.season_name()
    except Exception:
        mode, name = "PICKUP", "League Season"
    try:
        first_pitch = sheets.season_first_pitch()
    except Exception:
        first_pitch = ""
    peek = (request.args.get("season") or "").strip().upper()
    if peek in ("LEAGUE", "PICKUP"):
        mode = peek
    return {"season_mode": mode, "season_name": name,
            "season_first_pitch": first_pitch,
            "opening_day_on": _opening_day_on(),
            "members_page_on": _members_page_visible(),
            "leaders_page_on": _leaders_page_visible(),
            "photo_gallery_on": _photo_gallery_visible()}


# The homepage's "Opening Day" feature comes down by itself here,
# and the three league buttons come back.
OPENING_DAY_ENDS = datetime.datetime(2027, 1, 5, tzinfo=sheets._EASTERN)


def _opening_day_on():
    """True until OPENING_DAY_ENDS. ?opening=on or ?opening=off previews either
    look for that one page view only."""
    peek = (request.args.get("opening") or "").strip().upper()
    if peek in ("ON", "OFF"):
        return peek == "ON"
    return datetime.datetime.now(sheets._EASTERN) < OPENING_DAY_ENDS


def _photo_gallery_visible():
    """True unless the 'Photo Gallery' row on the Site Settings tab says OFF.
    A sheet hiccup keeps the section showing, as it always has."""
    try:
        return sheets.photo_gallery_on()
    except Exception:
        return True


def _leaders_page_visible():
    """True when the League Leaders page and its menu link should be shown.
    Follows the 'Leaders Page' row on the Website Controls tab. Adding
    ?leaders=on to the address previews it for that one page view only, so the
    board can look it over (and a manager can check their own numbers) before it
    is switched on for everyone."""
    peek = (request.args.get("leaders") or "").strip().upper()
    if peek in ("ON", "OFF"):
        return peek == "ON"
    try:
        return sheets.leaders_page_on()
    except Exception:
        return False


def _members_page_visible():
    """True when the registered-members page and its links should be shown.

    Follows the 'Members Page' row on the Website Controls tab. Adding
    ?members=on to any address previews it for that one page view only —
    nothing is saved and no other visitor sees a thing, so the board can look
    the page over before switching it on for everyone."""
    peek = (request.args.get("members") or "").strip().upper()
    if peek in ("ON", "OFF"):
        return peek == "ON"
    try:
        return sheets.members_page_on()
    except Exception:
        return False


# ----------------------------------------------------------------------------
# Public site
# ----------------------------------------------------------------------------
@app.route("/")
def home():
    try:
        notices = sheets.active_notices()
    except Exception:
        notices = []
    # The red "Game Day Rosters Are Posted" button. A manual switch on the
    # Website Controls tab can force it ON or OFF; otherwise (AUTO) it follows
    # the published-rosters + noon-timer logic in game_day_teams().
    try:
        mode = sheets.roster_button_mode()  # 'ON' / 'OFF' / 'AUTO'
        if mode == "OFF":
            teams_posted = False
        elif mode == "ON":
            teams_posted = True
        else:
            teams_posted = sheets.game_day_teams() is not None
    except Exception:
        teams_posted = False
    # A cancellation notice and the "Game Day Rosters Are Posted" button
    # contradict each other, so the cancellation wins and the button comes down
    # by itself. It returns as soon as the notice is switched off.
    try:
        if any(sheets.notice_is_cancellation(n) for n in notices):
            teams_posted = False
    except Exception:
        pass
    try:
        blackboard = sheets.blackboard_posts()
    except Exception:
        blackboard = []
    try:
        board, support = sheets.homepage_board()
    except Exception:
        board, support = [], []
    try:
        sponsor_list = sheets.sponsors()
    except Exception:
        sponsor_list = []
    # Count this homepage visit and read the running total to show in the footer.
    try:
        sheets.record_home_view()
        views = sheets.home_view_count()
    except Exception:
        views = None
    try:
        next_season = sheets.next_season_rosters()
    except Exception:
        next_season = None
    # Team names for the Opening Day scroll: the same list the Rosters page shows.
    opening_day_teams = []
    if _opening_day_on():
        try:
            rosters = sheets.league_season()["rosters"]
            opening_day_teams = sorted(
                {t["team"] for div in rosters.values() for t in div if t.get("team")},
                key=str.lower)
        except Exception:
            opening_day_teams = []
    return render_template("index.html", notices=notices,
                           opening_day_teams=opening_day_teams,
                           teams_posted=teams_posted, blackboard=blackboard,
                           board=board,
                           support=support, sponsors=sponsor_list,
                           views=views,
                           next_season=next_season)


@app.route("/pickup")
def pickup():
    """Live preliminary roster for the next pickup game — who's signed up so
    far, grouped by division, with a countdown to the signup deadline."""
    try:
        game = sheets.pickup_next_game()
    except Exception:
        game = None
    try:
        card_slugs = set(sheets.player_cards())
    except Exception:
        card_slugs = set()
    return render_template("pages/pickup.html",
                           page_title="Next Pickup Game", game=game,
                           card_slugs=card_slugs)


@app.route("/teams")
def teams():
    # The Website Controls "Game Day Button" switch drives this page:
    #   OFF  → un-published ("not posted yet").
    #   ON   → show the board's hand-built teams (the SAME reader that powers the
    #          working /teams/manual page), falling back to the automated roster
    #          if no manual teams are posted. Shown regardless of the time of day.
    #   AUTO → the automated roster with the usual noon auto-hide (default).
    try:
        mode = sheets.roster_button_mode()
        if mode == "OFF":
            data = None
        elif mode == "ON":
            data = (sheets.manual_game_day_teams()
                    or sheets.game_day_teams(enforce_date_window=False))
        else:
            data = sheets.game_day_teams()
    except Exception:
        data = None
    try:
        cards = sheets.player_cards()
    except Exception:
        cards = {}
    return render_template("teams.html", teams=data, card_slugs=set(cards),
                           cards=cards)


@app.route("/teams/cards")
def team_cards():
    """A 'binder page' view: every team's players shown as baseball cards in a
    grid, grouped by team. Reuses the same card data as the individual player
    cards. Preview route — not linked from the nav yet."""
    want = (request.args.get("team") or "").strip().lower()
    try:
        cards = sheets.player_cards()
    except Exception:
        cards = {}
    order = {"RED": 0, "WHITE": 1, "BLUE": 2}
    groups = {}
    for p in cards.values():
        key = (p.get("division", ""), p.get("team", ""))
        groups.setdefault(key, []).append(p)
    teams = []
    for (div, team), players in groups.items():
        players.sort(key=lambda x: (x.get("last", "").lower(), x.get("name", "").lower()))
        teams.append({"division": div, "team": team, "players": players})
    teams.sort(key=lambda t: (order.get(t["division"], 9), t["team"].lower()))
    if want:  # a single team was requested (clicked from the Rosters page)
        teams = [t for t in teams if t["team"].strip().lower() == want]
    return render_template("pages/team-cards.html", teams=teams, single=bool(want))


@app.route("/teams/gameday-cards")
def gameday_team_cards():
    """One game-day team (Home or Visitor of a given field) shown as player
    cards, colored by side and reflecting that day's team — not the league
    division. Photos come from the player's card; captain/position from the
    game-day roster."""
    field_want = (request.args.get("field") or "").strip().lower()
    side = (request.args.get("side") or "").strip().lower()
    if side not in ("home", "visitor"):
        side = "home"
    try:
        mode = sheets.roster_button_mode()
        if mode == "OFF":
            data = None
        elif mode == "ON":
            data = (sheets.manual_game_day_teams()
                    or sheets.game_day_teams(enforce_date_window=False))
        else:
            data = sheets.game_day_teams()
    except Exception:
        data = None
    try:
        cards = sheets.player_cards()
    except Exception:
        cards = {}
    roster, fieldname = [], ""
    if data:
        for f in data.get("fields", []):
            if f.get("name", "").strip().lower() == field_want:
                roster = f.get(side) or []
                fieldname = f.get("name", "")
                break
    players = []
    for e in roster:
        nm = e.get("name", "")
        parts = nm.split()
        card = cards.get(e.get("slug", ""), {})
        players.append({
            "name": nm, "slug": e.get("slug", ""),
            "first": parts[0] if parts else nm,
            "last": parts[-1] if parts else nm,
            "pos": e.get("pos", ""), "captain": e.get("captain", False),
            "photo_url": card.get("photo_url", ""), "has_card": bool(card),
        })
    return render_template("pages/gameday-cards.html",
                           players=players, side=side, fieldname=fieldname,
                           gday=(data or {}).get("date", ""),
                           park=(data or {}).get("park", ""))


@app.route("/teams/debug")
def teams_debug():
    """Temporary: shows raw sheet rows so we can diagnose parsing issues."""
    import json
    try:
        ws = sheets._teams_worksheet()
        rows = ws.get_all_values()
        return "<pre>" + json.dumps(rows[:10], indent=2) + "</pre>"
    except Exception as e:
        return "<pre>ERROR: " + str(e) + "</pre>"


@app.route("/league/debug")
def league_debug():
    """Temporary diagnostic for the league (Control Sheet) data: lists every tab
    with its header row (headers only, no data) plus what league_season() parsed.
    Helps spot a mis-named tab or a clobbered header row. Remove once verified."""
    out = {}
    try:
        out["service_account_email"] = sheets.service_account_email()
    except Exception:
        pass
    try:
        sh = sheets._control_sheet(readonly=True)
        tabs = sheets._control_tabs(sh)
        out["tabs"] = [{"title": t, "rows": len(v),
                        "header": [str(c) for c in (v[0] if v else [])]}
                       for t, v in tabs]
    except Exception as e:
        out["tabs_error"] = "%s: %s" % (type(e).__name__, e)
    try:
        sheets._season_cache["ts"] = 0.0   # force a fresh read, ignore the cache
        s = sheets.league_season()
        out["parsed"] = {
            "schedule": len(s["schedule"]),
            "results": len(s["results"]),
            "rosters": {k: len(v) for k, v in s["rosters"].items()},
            "standings": {k: len(v) for k, v in s["standings"].items()},
        }
    except Exception as e:
        out["parsed_error"] = "%s: %s" % (type(e).__name__, e)
    try:
        sheets._profiles_cache["ts"] = 0.0   # force a fresh read
        profs = sheets.player_profiles()
        out["profiles"] = {
            "count": len(profs),
            "slugs": sorted(profs.keys()),
            "with_photo": sorted(s for s, p in profs.items() if p.get("photo_id")),
        }
    except Exception as e:
        out["profiles_error"] = "%s: %s" % (type(e).__name__, e)
    # Site Settings tab + the season/countdown values parsed from it. Any row
    # whose label contains "password" is redacted — this page has no login,
    # so it must never echo a secret back.
    try:
        sheets._site_settings_cache["ts"] = 0.0   # force a fresh read
        raw = sheets._site_settings()
        out["site_settings"] = {
            k: ("(redacted)" if "password" in k else v) for k, v in raw.items()
        }
        out["season_mode"] = sheets.season_mode()
        out["season_name"] = sheets.season_name()
        out["season_first_pitch_matched"] = sheets._setting(
            "Season First Pitch", "First Pitch")
        out["season_first_pitch_parsed"] = sheets.season_first_pitch()
    except Exception as e:
        out["site_settings_error"] = "%s: %s" % (type(e).__name__, e)
    # Can the service account actually READ each submitted photo? 200 = yes
    # (and shows the type); 403/404 = the upload folder isn't shared with it.
    try:
        import requests
        creds = sheets._drive_creds()
        checks = []
        for slug, p in sheets.player_profiles().items():
            pid = p.get("photo_id")
            if not pid:
                continue
            m = requests.get("https://www.googleapis.com/drive/v3/files/%s" % pid,
                             params={"fields": "name,mimeType", "supportsAllDrives": "true"},
                             headers={"Authorization": "Bearer " + creds.token},
                             timeout=10)
            info = {"slug": slug, "drive_status": m.status_code}
            if m.status_code == 200:
                info["mime"] = m.json().get("mimeType")
            checks.append(info)
        out["photo_check"] = checks
    except Exception as e:
        out["photo_check_error"] = "%s: %s" % (type(e).__name__, e)
    return jsonify(out)


@app.route("/league/player/<slug>")
def player_profile(slug):
    try:
        player = sheets.player_cards().get(slug)
    except Exception:
        player = None
    if not player:
        abort(404)
    return render_template("pages/player-profile.html",
                           page_title=player["name"], player=player)


_PROFILE_PHOTO_RE = re.compile(r"^[A-Za-z0-9_-]{10,}$")


@app.route("/league/player/photo/<file_id>")
def player_photo(file_id):
    if not _PROFILE_PHOTO_RE.match(file_id):
        abort(404)
    try:
        data, ctype = sheets.fetch_profile_photo_bytes(file_id)
    except Exception:
        data, ctype = None, None
    if not data:
        abort(404)
    from flask import Response
    resp = Response(data, mimetype=ctype or "image/jpeg")
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


@app.route("/league/player/cutout/<file_id>")
def player_cutout(file_id):
    """Serve a background-removed (see-through) version of a player photo, so the
    card shows them standing in the stadium. If a cut-out isn't available (feature
    off, service error, etc.) this falls back to the ordinary Google photo, so a
    card always has an image and is never broken by this feature."""
    if not _PROFILE_PHOTO_RE.match(file_id):
        abort(404)
    png = None
    try:
        if file_id in sheets._profile_photo_ids():
            png = cutout.cutout_png(file_id)
    except Exception:
        png = None
    if png:
        from flask import Response
        resp = Response(png, mimetype="image/png")
        resp.headers["Cache-Control"] = "public, max-age=86400"
        return resp
    return redirect("https://lh3.googleusercontent.com/d/%s=w800" % file_id)


@app.route("/league/cutout/status")
def cutout_status():
    """Plain-language health check for the photo cut-out feature. No secrets are
    shown — only whether a key is present and whether a test cut-out succeeds.
    Add ?slug=<player-slug> to actually try one photo and see any error."""
    out = cutout.status()
    try:
        profs = sheets.player_profiles()
        out["photos_on_file"] = sum(1 for p in profs.values() if p.get("photo_id"))
        slug = (request.args.get("slug") or "").strip()
        if slug and slug in profs:
            fid = profs[slug].get("photo_id", "")
            if fid:
                out["test_slug"] = slug
                out["test_cutout_ok"] = bool(cutout.cutout_png(fid))
                out.update(cutout.status(fid))
    except Exception as e:
        out["error"] = "%s: %s" % (type(e).__name__, e)
    return jsonify(out)


@app.route("/teams/preview")
def teams_preview():
    """Design preview using sample data — remove this route before next season."""
    data = {
        "date": "Monday, June 23, 2026",
        "park": "Maplewood Park",
        "info": "BP Starts at 8:30 AM",
        "total_players": 41,
        "fields": [
            {
                "name": "Maplewood West — 9:00 AM",
                "home": [
                    {"name": "Harold Fravel",   "pos": "OF",      "captain": True},
                    {"name": "Lewie Bergman",   "pos": "2B, MF",  "captain": False},
                    {"name": "Mike Clementi",   "pos": "3B, OF",  "captain": False},
                    {"name": "Tom Cosentino",   "pos": "SS, MF",  "captain": False},
                    {"name": "Steven Klein",    "pos": "IF, OF",  "captain": False},
                    {"name": "Steve Kurman",    "pos": "P",       "captain": False},
                    {"name": "Joe Mercurio",    "pos": "OF, IF",  "captain": False},
                    {"name": "Antonio Papa",    "pos": "OF, IF",  "captain": False},
                    {"name": "Dave Pelsor",     "pos": "P",       "captain": False},
                    {"name": "Vic Troiano",     "pos": "P, 2B",   "captain": False},
                ],
                "visitor": [
                    {"name": "Steve Gibelli",     "pos": "IF",      "captain": True},
                    {"name": "John Berilla",      "pos": "OF, IF",  "captain": False},
                    {"name": "John Cariero",      "pos": "OF",      "captain": False},
                    {"name": "Norm Falick",       "pos": "2B, MF",  "captain": False},
                    {"name": "Jorge Garcia",      "pos": "1B, 2B",  "captain": False},
                    {"name": "Gilbert Morejon",   "pos": "SS, MF",  "captain": False},
                    {"name": "Chris Okolichany",  "pos": "OF, P",   "captain": False},
                    {"name": "Mick Sipula",       "pos": "OF, IF",  "captain": False},
                    {"name": "Don Spieller",      "pos": "OF",      "captain": False},
                    {"name": "John Sullivan",     "pos": "P, OF",   "captain": False},
                    {"name": "Steve Tanis",       "pos": "OF, IF",  "captain": False},
                ],
            },
            {
                "name": "Maplewood East — 9:00 AM",
                "home": [
                    {"name": "Chase St James",  "pos": "P, IF",   "captain": True},
                    {"name": "Joe Baldwin",     "pos": "OF",      "captain": False},
                    {"name": "John Buckman",    "pos": "1B, P",   "captain": False},
                    {"name": "Robert Davis",    "pos": "P, 1B",   "captain": False},
                    {"name": "Sid Dinerstein",  "pos": "OF, IF",  "captain": False},
                    {"name": "Ken Mair",        "pos": "SS, OF",  "captain": False},
                    {"name": "Jeff McCrave",    "pos": "OF",      "captain": False},
                    {"name": "Mike Richmond",   "pos": "OF",      "captain": False},
                    {"name": "Barry Skolnik",   "pos": "P",       "captain": False},
                    {"name": "Dick Wendling",   "pos": "IF, OF",  "captain": False},
                ],
                "visitor": [
                    {"name": "Arnold Jungkind",   "pos": "OF, 1B, P", "captain": True},
                    {"name": "Allen Adams",       "pos": "OF, IF",    "captain": False},
                    {"name": "Doug Adams",        "pos": "OF, 1B",    "captain": False},
                    {"name": "Jeff Barron",       "pos": "IF",        "captain": False},
                    {"name": "Norm Haltrich",     "pos": "OF",        "captain": False},
                    {"name": "Scott Johnson",     "pos": "2B, MF",    "captain": False},
                    {"name": "Mike McClanahan",   "pos": "P",         "captain": False},
                    {"name": "Ralph Randazzo",    "pos": "OF",        "captain": False},
                    {"name": "Ricky Steckler",    "pos": "IF",        "captain": False},
                    {"name": "Paul Straubinger",  "pos": "P, IF, OF", "captain": False},
                ],
            },
        ],
    }
    return render_template("teams.html", teams=data, card_slugs=set(), cards={})


@app.route("/teams/manual")
def teams_manual():
    """TEST page: the board's PRACTICE teams, from the separate '(TEST)' tab that
    the "Practice publish (TEST)" button writes. Gated by the 'Manual Test Button'
    switch — ON shows the practice teams, OFF (or never published / taken down)
    reads "not posted yet." Runs completely alongside the public /teams page
    (different tab, different switch) so a practice run never affects the real
    rosters. Intentionally NOT linked from the homepage or nav."""
    try:
        data = (sheets.manual_test_game_day_teams()
                if sheets.manual_test_button_on() else None)
    except Exception:
        data = None
    try:
        cards = sheets.player_cards()
    except Exception:
        cards = {}
    return render_template("teams.html", teams=data, card_slugs=set(cards),
                           cards=cards,
                           banner="TEST PAGE · Manual team sheet — not the official rosters")


@app.route("/players")
def players():
    try:
        rosters = sheets.division_rosters()
    except Exception:
        rosters = {"RED": [], "WHITE": [], "BLUE": []}
    try:
        card_slugs = set(sheets.player_cards())
    except Exception:
        card_slugs = set()
    return render_template("pages/players.html",
                           page_title="Players by Division", rosters=rosters,
                           card_slugs=card_slugs)


@app.route("/members")
def members():
    """Public list of members registered for the current season, so anyone can
    check that their renewal went through. Names and membership category only —
    never contact details, and never a list of who has not signed up."""
    if not _members_page_visible():
        return redirect("/")

    season = ""
    seasons = []
    members_list = []
    try:
        seasons = sheets.registered_members_seasons()
        season = sheets.registered_members_season()

        # ?season=2026 lets a member look back at an earlier year. Only a
        # season the matrix actually has is accepted, so a made-up value in the
        # address falls back to the current one instead of showing an empty page.
        asked = (request.args.get("season") or "").strip()
        if asked in seasons:
            season = asked

        if season:
            members_list = sheets.registered_members(season)
    except Exception:
        pass

    counts = {"new": 0, "renewing": 0, "85+5": 0}
    for m in members_list:
        counts[m["category"]] = counts.get(m["category"], 0) + 1

    return render_template("pages/members.html",
                           page_title=("%s Registered Members" % season) if season
                                      else "Registered Members",
                           season=season, seasons=seasons,
                           members=members_list, counts=counts)


@app.route("/survey-results")
def survey_results():
    """Public live results for the Pickup Game Player Survey — a big, simple
    bar chart of the two options. Reads the form's responses sheet via the
    service account; shows a friendly placeholder until that's configured."""
    try:
        survey = sheets.survey_results()
    except Exception:
        survey = {"configured": False, "total": 0, "other": 0,
                  "last_response": None, "tie": False, "options": []}
    return render_template("pages/survey-results.html",
                           page_title="Pickup Game Survey — Results", survey=survey)


# Organized-league sections (fall/winter season, ~mid-Oct through March).
# Each will read its data from the league Google Sheet once that's set up; until
# then they show a friendly "season runs October-March" placeholder so the page
# never looks broken or empty. Tuple is (page title, short eyebrow label).
LEAGUE_SECTIONS = {
    "teams":     ("Teams by Division", "Organized League"),
    "rosters":   ("Team Rosters",      "Organized League"),
    "schedules": ("League Schedule",  "Organized League"),
    "standings": ("League Standings", "Organized League"),
}


@app.route("/league/next-season")
def next_season_page():
    """Preview of the NEXT season's team rosters, posted while the current
    season is still being played. Sent back to the Rosters page when nothing
    is posted."""
    try:
        nxt = sheets.next_season_rosters()
    except Exception:
        nxt = None
    if not nxt:
        return redirect("/league/rosters")
    return render_template("pages/next-season.html",
                           page_title="%s Rosters" % nxt["name"],
                           section_eyebrow="Preview", nxt=nxt)


@app.route("/league/next-season-schedule")
def next_season_schedule_page():
    """Preview of the NEXT season's game schedule, posted while the current
    season is still being played. Sent back to the Schedule page when nothing
    is posted."""
    try:
        nxt = sheets.next_season_schedule()
    except Exception:
        nxt = None
    if not nxt:
        return redirect("/league/schedules")
    return render_template("pages/next-season-schedule.html",
                           page_title="%s Schedule" % nxt["name"],
                           section_eyebrow="Preview", nxt=nxt)


@app.route("/league/past-seasons")
def past_seasons():
    """Public archive of finished seasons. ?season=Fall%202026 picks one;
    with no choice the newest saved season is shown."""
    try:
        seasons = sheets.archived_seasons()
    except Exception:
        seasons = []
    chosen = None
    wanted = (request.args.get("season") or "").strip()
    if seasons:
        try:
            chosen = sheets.archived_season(wanted or seasons[0]["name"])
        except Exception:
            chosen = None
        if wanted and chosen is None:
            abort(404)
    return render_template("pages/past-seasons.html",
                           page_title="Past Seasons", section_eyebrow="Organized League",
                           seasons=seasons, chosen=chosen)


@app.route("/league/calendar/<division>/<team_slug>.ics")
def league_team_calendar(division, team_slug):
    """One team's league games as a calendar file. Players either subscribe to this
    address (their calendar re-checks it by itself, so changes follow) or download
    it once. It only ever holds what the public Schedule page already shows."""
    from flask import Response
    division = division.upper()
    if division not in ("RED", "WHITE", "BLUE"):
        abort(404)
    try:
        games = sheets.league_season()["schedule"]
    except Exception:
        games = []
    team = calendar_feed.find_team(games, division, team_slug.lower())
    if not team:
        abort(404)
    text = calendar_feed.team_calendar(
        games, division, team,
        schedule_url=sheets.CANCEL_WEBSITE_URL + "/league/schedules")
    resp = Response(text, mimetype="text/calendar")
    resp.headers["Content-Disposition"] = (
        '%s; filename="jssa-%s.ics"'
        % ("attachment" if request.args.get("download") else "inline",
           calendar_feed.slug(team)))
    resp.headers["Cache-Control"] = "public, max-age=900"
    return resp


@app.route("/league/leaders")
def league_leaders():
    """Division leaders from the managers' game stats: batting average, hits,
    home runs, RBI, runs, doubles, plus the top hitter on each team. Players a
    manager has hidden are left out. Switched by the 'Leaders Page' row."""
    if not _leaders_page_visible():
        return redirect("/")
    try:
        leaders = lineups.division_leaders()
    except Exception:
        leaders = {d: {"teams": [], "games": 0, "has_data": False,
                       "categories": [], "team_best": []}
                   for d in ("RED", "WHITE", "BLUE")}
    try:
        show_numbers = sheets.leaders_show_numbers()
    except Exception:
        show_numbers = True
    return render_template("pages/league-leaders.html",
                           page_title="League Leaders",
                           section_eyebrow="League Games",
                           leaders=leaders, show_numbers=show_numbers,
                           qualify=lineups.QUALIFY_AB_PER_GAME)


@app.route("/league/leaders/sample")
def league_leaders_sample():
    """A SAMPLE of the League Leaders page, with made-up players, teams and
    numbers, so managers can see what it will look like. Always available (it
    doesn't depend on the 'Leaders Page' switch), reads no sheet, isn't in any
    menu, and is kept out of search engines."""
    import sample_leaders
    resp = make_response(render_template(
        "pages/league-leaders.html", page_title="League Leaders (Sample)",
        section_eyebrow="League Games", leaders=sample_leaders.sample_leaders(),
        show_numbers=True, qualify=lineups.QUALIFY_AB_PER_GAME, sample=True))
    resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


@app.route("/league/<section>")
def league_section(section):
    if section == "results":
        # The old Game Results page is folded into the schedule's "Completed games".
        return redirect("/league/schedules#completed")
    meta = LEAGUE_SECTIONS.get(section)
    if meta is None:
        abort(404)
    title, eyebrow = meta
    try:
        season = sheets.league_season()
    except Exception:
        season = {"standings": {"RED": [], "WHITE": [], "BLUE": []},
                  "schedule": [], "results": [],
                  "rosters": {"RED": [], "WHITE": [], "BLUE": []},
                  "teams": {"RED": [], "WHITE": [], "BLUE": []}}
    # The schedule page lists games by date and then time of day, whatever order
    # the rows happen to be in on the sheet (9:00 AM before 10:30 AM each day).
    # Done on a copy: the scoring tools rely on the sheet's own row order.
    if section == "schedules":
        season = dict(season, schedule=sorted(season["schedule"],
                                              key=sheets.game_sort_key))
        upcoming, done = sheets.split_schedule(season["schedule"])
        season["schedule_upcoming"], season["schedule_done"] = upcoming, done
    # Does this section have any data to show yet? If not, the template falls
    # back to the friendly "off-season" message.
    has_data = {
        "rosters":   any(season["rosters"].values()),
        "schedules": bool(season["schedule"]),
        "standings": any(season["standings"].values()),
        "teams":     any(season.get("teams", season["rosters"]).values()),
    }.get(section, False)
    template = "pages/league-section.html"
    section_template = {
        "teams":     "pages/league-teams.html",
        "rosters":   "pages/league-rosters.html",
        "schedules": "pages/league-schedule.html",
        "standings": "pages/league-standings.html",
    }.get(section)
    if section_template and has_data:
        template = section_template
    cards = {}
    if section == "rosters":
        try:
            cards = sheets.player_cards()
        except Exception:
            cards = {}
    nxt = None
    if section == "rosters":
        try:
            nxt = sheets.next_season_rosters()
        except Exception:
            nxt = None
    next_sched = None
    if section == "schedules":
        try:
            next_sched = sheets.next_season_schedule()
        except Exception:
            next_sched = None
    return render_template(template,
                           page_title=title, section_eyebrow=eyebrow,
                           section=section, season=season, cards=cards,
                           next_season_preview=nxt,
                           next_schedule_preview=next_sched)


@app.route("/healthz")
def healthz():
    return jsonify(status="ok")


_PHOTO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,}$")


@app.route("/highlights/photo/<file_id>")
def highlights_photo(file_id):
    if not _PHOTO_ID_RE.match(file_id):
        abort(404)
    try:
        data, ctype = sheets.fetch_photo_bytes(file_id)
    except Exception:
        data, ctype = None, None
    if not data:
        abort(404)
    from flask import Response
    resp = Response(data, mimetype=ctype or "image/jpeg")
    resp.headers["Cache-Control"] = "public, max-age=3600"
    return resp


@app.route("/highlights/debug")
def highlights_debug():
    """Read-only check of what the photo upload folder actually contains —
    counts and file types, no ids or names. Handy when uploads aren't showing."""
    try:
        return jsonify(sheets.highlights_debug())
    except Exception as e:
        return jsonify(error=type(e).__name__), 500


# Interior content pages (rebuilt natively from the league's Google Docs).
PAGES = {
    "bylaws":           "JSSA Bylaws",
    "playing-rules":    "Playing Rules",
    "code-of-conduct":  "Code of Conduct",
    "liability-waiver": "Liability Waiver",
    "hall-of-fame":     "Hall of Fame",
    "pickup-games":     "Pickup Games Explained",
    "in-memoriam":      "In Memoriam",
}


# ---------------------------------------------------------------------------
# In Memoriam
# ---------------------------------------------------------------------------
# The brothers remembered on /in-memoriam. They are built into the site so the
# page still stands if Google Sheets is unreachable. Anything added through
# /admin/memoriam is merged in on top: a new name joins the page, and a name
# that matches a man already here fills in his photo, date or tribute rather
# than listing him twice.
IN_MEMORIAM_ROSTER = [
    {"name": "Ron Seely",         "when": "September 2025"},
    {"name": "Sheldon Notgarnie", "when": "December 2023"},
    {"name": "Walter Sparks",     "when": "May 2023",
     "image": "/static/memoriam/walter-sparks.jpg"},
    {"name": "Joe Lipinsky",      "when": "February 2023",
     "image": "/static/memoriam/joe-lipinsky.jpg"},
    {"name": "Rick Hendee",       "when": "May 2022"},
    {"name": "Gerry Elias",       "when": "February 2022"},
    {"name": "George Farnworth",  "when": "February 2022"},
    {"name": "Dick Nucci",        "when": "February 2021"},
    {"name": "Mark Starr",        "when": "February 2021"},
    {"name": "James Rae",         "when": "September 2020", "nick": "JayRae"},
    {"name": "Jim Gassman",       "when": "June 2020",      "nick": "Gas Man"},
    {"name": "Ted Battistone",    "when": "April 2020",     "nick": "Teddy"},
    {"name": "Vinnie Lombardo",   "when": "August 2019"},
]

# What an admin entry may fill in or override on a man already on the page.
MEM_MERGE_FIELDS = ("when", "image", "tribute")


def _mem_key(name):
    """Match names forgivingly: case and spacing shouldn't make a duplicate."""
    return " ".join(str(name or "").split()).lower()


def _mem_year(when):
    """The year out of 'September 2025'. Blank if there isn't one to find."""
    parts = str(when or "").strip().split()
    if parts and len(parts[-1]) == 4 and parts[-1].isdigit():
        return parts[-1]
    return ""


def memoriam_years(entries):
    """The roster with admin entries merged in, grouped by year, newest first.

    Returns [(year, [man, ...]), ...]. Men with no readable date collect under
    a final "Remembered" group rather than dropping off the page.
    """
    men, by_name = [], {}
    for man in IN_MEMORIAM_ROSTER:
        row = dict(man)
        men.append(row)
        by_name[_mem_key(row["name"])] = row

    for entry in entries or []:
        name = str(entry.get("name") or "").strip()
        if not name:
            continue
        row = by_name.get(_mem_key(name))
        if row is None:
            row = {"name": name}
            men.append(row)
            by_name[_mem_key(name)] = row
        for field in MEM_MERGE_FIELDS:
            value = str(entry.get(field) or "").strip()
            if value:
                row[field] = value

    groups = {}
    for row in men:
        groups.setdefault(_mem_year(row.get("when")), []).append(row)

    out = [(year, groups[year])
           for year in sorted((y for y in groups if y), reverse=True)]
    if "" in groups:
        out.append(("Remembered", groups[""]))
    return out


# ---------------------------------------------------------------------------
# Champions — permanent record of fall & winter season champions (/champions)
# ---------------------------------------------------------------------------
# BUILT_IN_CHAMPIONS keeps the page from ever looking empty. A champion added
# in the admin (Board Portal > Champions) for the same season, year and
# division replaces the built-in one (so you can add the record, etc.).
BUILT_IN_CHAMPIONS = [
    {"season": "Fall", "year": "2026", "division": "RED", "team": "Bad Moon Rising",
     "title": "Regular Season Champions", "record": "", "manager": "Gary Newman",
     "players": "Back row: Paul Brown, Alan Hazard, Tim Brown, Chris Cannon, Joe Elicone, Mike Parenti, Vic Rotondi\n"
                "Front row: Mike Igneri, Tom Cosentino, Chris Okolichany, Gary Newman, Tony Crease",
     "image": "/static/fall-2026-red-champions.jpg", "note": ""},
]
_DIV_ORDER = {"RED": 0, "WHITE": 1, "BLUE": 2}


def _champ_sort_key(season, year):
    m = re.match(r"\s*(\d{4})", str(year or ""))
    y = int(m.group(1)) if m else 0
    return (y, 1 if str(season).strip().lower() == "winter" else 0)


def champion_seasons():
    """Champions grouped by season, newest first, divisions Red/White/Blue."""
    try:
        extra = sheets.champion_entries()
    except Exception:
        extra = []
    # Includes title (e.g. "Regular Season Champions" vs "Playoff Champions")
    # so a division can have more than one champion per season without one
    # entry silently replacing the other.
    key = lambda c: (c["season"].lower(), c["year"], c["division"], c["title"].lower())
    merged = {key(c): dict(c) for c in BUILT_IN_CHAMPIONS}
    for c in extra:
        merged[key(c)] = c
    groups = {}
    for c in merged.values():
        c = dict(c)
        c["lines"] = []
        for ln in str(c.get("players") or "").split("\n"):
            ln = ln.strip()
            if not ln:
                continue
            label, sep, rest = ln.partition(":")
            if sep and len(label) <= 20 and rest.strip():
                c["lines"].append((label.strip(), rest.strip()))
            else:
                c["lines"].append(("", ln))
        groups.setdefault((c["season"], c["year"]), []).append(c)
    out = []
    for (season, year), items in groups.items():
        items.sort(key=lambda c: (_DIV_ORDER.get(c["division"], 9),
                                   "playoff" in c["title"].lower()))
        out.append({"label": ("%s %s" % (season, year)).strip(),
                    "sort": _champ_sort_key(season, year), "champs": items})
    out.sort(key=lambda g: g["sort"], reverse=True)
    return out


@app.route("/champions")
def champions_page():
    return render_template("pages/champions.html", page_title="JSSA Champions",
                           seasons=champion_seasons())


# ----------------------------------------------------------------------------
# Volunteer-umpire sign-up. A public form; each sign-up becomes one row on the
# "Umpire Sign-Ups" tab for the commissioner to review.
# ----------------------------------------------------------------------------
UMPIRE_DIVISIONS = ("Red", "White", "Blue")
UMPIRE_POSITIONS = ("Behind the plate", "On the bases", "Either one")
UMPIRE_EXPERIENCE = ("New to umpiring", "Some experience", "Very experienced")

# Reading the Liability Waiver / Code of Conduct and checking the box at the
# bottom of each page sets one of these session keys, which is what lets the
# matching checkbox on the sign-up form show as checked when they're sent
# back. UMPIRE_ACK_SLUGS maps the page slug to the short name used in the
# session key and in the /umpire-signup/ack/<which> URL.
UMPIRE_ACK_SLUGS = {"liability-waiver": "liability", "code-of-conduct": "conduct"}
UMPIRE_ACK_SESSION_KEYS = {"liability": "ump_ack_liability", "conduct": "ump_ack_conduct"}


def clean_umpire_form(form):
    """(values, errors) from a submitted sign-up. Errors are plain sentences
    keyed by field; values are trimmed and length-limited."""
    def one(key, limit):
        return " ".join((form.get(key) or "").split())[:limit]

    v = {"name": one("name", 80), "phone": one("phone", 30),
         "email": one("email", 120), "notes": (form.get("notes") or "").strip()[:600],
         "position": one("position", 30), "experience": one("experience", 30),
         "divisions": [d for d in UMPIRE_DIVISIONS if d in form.getlist("divisions")],
         "waiver_liability": form.get("waiver_liability") == "yes",
         "waiver_conduct": form.get("waiver_conduct") == "yes"}
    err = {}
    if len(v["name"].split()) < 2:
        err["name"] = "Please enter your first and last name."
    if len(re.sub(r"\D", "", v["phone"])) < 10:
        err["phone"] = "Please enter a phone number with area code."
    if not re.match(r"^[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+$", v["email"]):
        err["email"] = "Please enter a valid email address, like name@example.com."
    if not v["divisions"]:
        err["divisions"] = "Please check at least one division."
    if v["position"] not in UMPIRE_POSITIONS:
        err["position"] = "Please choose where you would like to umpire."
    if v["experience"] not in UMPIRE_EXPERIENCE:
        err["experience"] = "Please choose your experience level."
    if not v["waiver_liability"]:
        err["waiver_liability"] = "Please review and accept the Liability Waiver."
    if not v["waiver_conduct"]:
        err["waiver_conduct"] = "Please review and accept the Code of Conduct."
    return v, err


@app.route("/umpire-signup", methods=["GET", "POST"])
def umpire_signup():
    ack_liability = session.get(UMPIRE_ACK_SESSION_KEYS["liability"], False)
    ack_conduct = session.get(UMPIRE_ACK_SESSION_KEYS["conduct"], False)
    ctx = {"page_title": "Volunteer Umpire Sign-Up",
           "values": {"waiver_liability": ack_liability, "waiver_conduct": ack_conduct},
           "errors": {}, "divisions": UMPIRE_DIVISIONS, "positions": UMPIRE_POSITIONS,
           "experience": UMPIRE_EXPERIENCE, "done": False, "problem": ""}
    if request.method == "POST":
        if request.form.get("website"):
            # A hidden box real people never see; only automatic form-fillers
            # fill it in. Look like a success and save nothing.
            ctx["done"] = True
            return render_template("pages/umpire-signup.html", **ctx)
        values, errors = clean_umpire_form(request.form)
        ctx["values"], ctx["errors"] = values, errors
        if not errors:
            try:
                sheets.add_umpire_signup(values)
                ctx["done"] = True
                ctx["values"] = {"name": values["name"]}
                session.pop(UMPIRE_ACK_SESSION_KEYS["liability"], None)
                session.pop(UMPIRE_ACK_SESSION_KEYS["conduct"], None)
                # The sign-up is safely saved; telling the board is a bonus and
                # must never turn a saved sign-up into an error for the volunteer.
                note = sheets.notify_umpire_signup(values)
                if not note.get("ok"):
                    app.logger.warning("umpire sign-up email not sent: %s",
                                       note.get("error"))
            except Exception:
                app.logger.exception("umpire sign-up could not be saved")
                ctx["problem"] = ("Sorry, we couldn't save your sign-up just now. "
                                  "Nothing was lost on your end \u2014 please try again in "
                                  "a few minutes, or let the commissioner know.")
    return render_template("pages/umpire-signup.html", **ctx)


@app.route("/umpire-signup/ack/<which>", methods=["POST"])
def umpire_signup_ack(which):
    """The "I have read and accept this ___" box at the bottom of the
    Liability Waiver / Code of Conduct page, reached from the sign-up form.
    Checking it and submitting sends the visitor right back to finish the
    form, with that document now marked accepted."""
    key = UMPIRE_ACK_SESSION_KEYS.get(which)
    if key is None:
        abort(404)
    if request.form.get("ack") == "yes":
        session[key] = True
    return redirect(url_for("umpire_signup"))


@app.route("/<slug>")
def page(slug):
    title = PAGES.get(slug)
    if title is None:
        abort(404)
    ctx = {"page_title": title}
    # The umpire sign-up form links here with ?from=umpire-signup so the
    # waiver / code-of-conduct pages can offer a "check this box to go back
    # and finish the application" box at the bottom. Any other visitor sees
    # the page exactly as before.
    ack_which = UMPIRE_ACK_SLUGS.get(slug)
    if ack_which and request.args.get("from") == "umpire-signup":
        ctx["show_ack"] = True
        ctx["ack_which"] = ack_which
        ctx["ack_label"] = title
    if slug == "in-memoriam":
        try:
            added = sheets.in_memoriam_entries()
        except Exception:
            added = []
        ctx["mem_years"] = memoriam_years(added)
    elif slug == "hall-of-fame":
        try:
            ctx["inductees"] = sheets.hof_entries()
        except Exception:
            ctx["inductees"] = []
    elif slug == "playing-rules":
        ctx.update(division_rules_context())
    return render_template(f"pages/{slug}.html", **ctx)


# ----------------------------------------------------------------------------
# Division playing rules — the public side. Each division's current rules are
# either written in the portal (rendered here as a page) or a link to the
# division's own Google Doc. Archived seasons stay reachable under "Past
# seasons" so no season's rules are ever lost.
# ----------------------------------------------------------------------------
def pretty_date(iso):
    """2026-09-21 -> September 21, 2026. Left alone if it isn't a plain date."""
    try:
        d = datetime.date.fromisoformat(str(iso or "").strip())
    except Exception:
        return str(iso or "")
    return "%s %d, %d" % (d.strftime("%B"), d.day, d.year)


def division_rules_context():
    """Current rules per division plus the archived seasons, ready for the
    Playing Rules page. Never raises — an empty list just means no cards."""
    try:
        rows = sheets.division_rules()
    except Exception:
        rows = []
    current, archived = [], []
    for row in rows:
        entry = dict(row)
        entry["slug"] = sheets.division_slug(row.get("division"))
        entry["updated_display"] = pretty_date(row.get("updated_at"))
        is_current = row.get("status") == "current"
        if row.get("source") == "link":
            entry["href"] = row.get("url")
        elif is_current:
            entry["href"] = url_for("division_rules_page", div=entry["slug"])
        else:
            # A past season keeps its own address so it stays readable.
            entry["href"] = url_for("division_rules_archive", div=entry["slug"],
                                    season_id=row.get("id"))
        (current if is_current else archived).append(entry)
    by_division = {r["division"].lower(): r for r in current}
    divisions = [{"name": d, "slug": sheets.division_slug(d),
                  "rules": by_division.get(d.lower())}
                 for d in sheets.DIVISIONS]
    return {"divisions": divisions, "archived_rules": archived}


@app.route("/playing-rules/<div>")
def division_rules_page(div):
    """One division's current rules. A division that keeps its rules in a
    Google Doc sends the reader straight there instead."""
    row = None
    try:
        row = sheets.current_division_rules(div)
    except Exception:
        row = None
    if not row:
        abort(404)
    if row.get("source") == "link" and row.get("url"):
        return redirect(row["url"])
    return render_template("pages/division-rules.html",
                           page_title="%s Division Rules" % row["division"],
                           rules=row,
                           blocks=sheets.rules_blocks(row.get("body")),
                           updated_display=pretty_date(row.get("updated_at")),
                           slug=sheets.division_slug(row["division"]))


@app.route("/playing-rules/<div>/<season_id>")
def division_rules_archive(div, season_id):
    """An archived season's rules, reached from "Past seasons"."""
    row = None
    try:
        row = sheets.find_division_rules(season_id)
    except Exception:
        row = None
    if not row or sheets.division_slug(row.get("division")) != sheets.division_slug(div):
        abort(404)
    if row.get("source") == "link" and row.get("url"):
        return redirect(row["url"])
    return render_template("pages/division-rules.html",
                           page_title="%s Division Rules" % row["division"],
                           rules=row,
                           blocks=sheets.rules_blocks(row.get("body")),
                           updated_display=pretty_date(row.get("updated_at")),
                           slug=sheets.division_slug(row["division"]))


# ----------------------------------------------------------------------------
# Admin area
# ----------------------------------------------------------------------------
def login_required(view):
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("admin"):
            return redirect(url_for("admin_login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def _normalize_password(s):
    """Fold away the differences that trip board members up: capitalization and
    any spaces. So 'JCP softball', 'jcp softball', 'JCPsoftball' and 'jcpsoftball'
    all match. Returns a lowercase, space-free string."""
    return "".join(str(s or "").split()).lower()


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    error = None
    admin_password = sheets.admin_password()
    if request.method == "POST":
        pw = request.form.get("password", "")
        if admin_password and hmac.compare_digest(
                _normalize_password(pw), _normalize_password(admin_password)):
            session["admin"] = True
            dest = request.args.get("next") or url_for("admin_dashboard")
            return redirect(dest)
        error = "Incorrect password."
    return render_template("admin/login.html",
                           error=error,
                           configured=bool(admin_password))


@app.route("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))


@app.route("/admin")
@login_required
def admin_dashboard():
    configured = sheets.is_configured()
    notices = []
    error = None
    portal_links = []
    if configured:
        try:
            notices = sheets.list_notices()
            for n in notices:
                n["shutoff"] = sheets.notice_shutoff_info(n)
        except Exception as e:
            error = str(e)
        try:
            portal_links = sheets.get_portal_links()
        except Exception:
            portal_links = []
    try:
        views = sheets.home_view_count()
    except Exception:
        views = None
    return render_template("admin/dashboard.html",
                           configured=configured, notices=notices,
                           error=error, views=views, portal_links=portal_links,
                           default_hours=sheets.default_announcement_hours())


@app.route("/admin/scores")
@login_required
def admin_scores():
    try:
        all_games = sheets.schedule_games_for_scoring()
    except Exception:
        all_games = []

    # Sort each division's games into: needs a score / already played /
    # cancelled-or-postponed / still in the future (see split_games_for_scoring).
    divisions = ("RED", "WHITE", "BLUE")
    groups = {d: sheets.split_games_for_scoring(
                  [g for g in all_games if g.get("division") == d])
              for d in divisions}
    # Only games that really need a score are counted on the picker.
    counts = {d: {"unscored": len(groups[d]["needs_score"]),
                  "total": sum(len(v) for v in groups[d].values())}
              for d in divisions}

    division = (request.args.get("division") or "").strip().upper()
    if division not in divisions:
        # Step 1: ask which division to score.
        return render_template("admin/scores_pick.html", counts=counts,
                               saved=request.args.get("saved"))

    # Step 2: show just that division's games.
    return render_template("admin/scores.html", division=division,
                           saved=request.args.get("saved"), **groups[division])


@app.route("/admin/scores/save", methods=["POST"])
@login_required
def admin_scores_save():
    row = request.form.get("row", "").strip()
    score_home = request.form.get("score_home", "").strip()
    score_away = request.form.get("score_away", "").strip()
    division = (request.form.get("division") or "").strip().upper()
    ok = False
    if row.isdigit() and score_home != "" and score_away != "":
        try:
            # Safety net: a Cancelled/Postponed game is never given a score here
            # (saving would turn it into "Final" and count it in the standings).
            game = next((g for g in sheets.schedule_games_for_scoring()
                         if g.get("row") == int(row)), None)
            if game and sheets._game_called_off(game.get("status")):
                return redirect(url_for("admin_scores", division=division or None,
                                        saved="2"))
            ok = sheets.set_game_score(int(row), score_home, score_away)
        except Exception:
            ok = False
    return redirect(url_for("admin_scores", division=division or None,
                            saved=("1" if ok else "0")))


@app.route("/admin/directory")
@login_required
def admin_directory():
    try:
        directory = sheets.player_directory()
    except Exception:
        directory = {"headers": [], "players": []}
    return render_template("admin/directory.html", directory=directory)


# ----------------------------------------------------------------------------
# Member divisions — move a player RED / WHITE / BLUE without ever handing the
# board edit access to the protected Pickup Game Management workbook. Open to
# any signed-in board member: it used to need a second "Divisions Password",
# which the board found too hard to remember, so that lock was removed.
# ----------------------------------------------------------------------------
@app.route("/admin/divisions/unlock", methods=["GET", "POST"])
def admin_divisions_unlock():
    # The Divisions Password was retired; keep old bookmarks working.
    return redirect(url_for("admin_divisions"))


@app.route("/admin/divisions")
@login_required
def admin_divisions():
    try:
        roster = sheets.member_divisions()
    except Exception as e:
        roster = {"players": [], "error": str(e)}
    try:
        board = [m["name"] for m in sheets.board_members()]
    except Exception:
        board = []
    try:
        changes = sheets.division_change_log()
    except Exception:
        changes = []
    return render_template(
        "admin/divisions.html",
        page_title="Member Division Assignments",
        roster=roster, board=board, changes=changes,
        divisions=sheets.MEMBER_DIVISIONS,
        result=session.pop("division_result", None))


@app.route("/admin/divisions/save", methods=["POST"])
@login_required
def admin_divisions_save():
    # The member picker carries "<row>|<email>" so the save works without any
    # JavaScript, and so we can check the row still holds the same person.
    member = request.form.get("member", "")
    row, _, email = member.partition("|")
    ok, message = sheets.set_member_division(
        row, email, request.form.get("name", ""),
        request.form.get("division", ""),
        request.form.get("changed_by", ""),
    )
    session["division_result"] = {"ok": bool(ok), "message": message}
    return redirect(url_for("admin_divisions"))


@app.route("/admin/communications")
@login_required
def admin_communications():
    try:
        audiences = sheets.comm_audiences()
    except Exception:
        audiences = {"all": [], "divisions": {"RED": [], "WHITE": [], "BLUE": []},
                     "board": []}
    return render_template("admin/communications.html", audiences=audiences)


@app.route("/admin/email-usage")
@login_required
def admin_email_usage():
    try:
        configured = bool(sheets.get_email_usage_urls())
    except Exception:
        configured = False
    return render_template("admin/email-usage.html", configured=configured)


def _fetch_email_usage(url):
    """Fetch one account's Apps Script reporter. Always returns a dict so one
    unreachable account never breaks the page."""
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            data = json.loads(r.read().decode("utf-8"))
        if isinstance(data, dict):
            return data
        return {"ok": False, "error": "unexpected response"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


@app.route("/admin/email-usage.json")
@login_required
def admin_email_usage_json():
    # The accounts to watch come from the control sheet's "Email Accounts" tab,
    # so the whole feature is set up from the spreadsheet — no Render access.
    try:
        entries = sheets.get_email_usage_urls()
    except Exception:
        entries = []
    if not entries:
        return jsonify({"ok": True, "configured": False, "accounts": []})
    urls = [e["url"] for e in entries]
    # A handful of accounts — fetch them at once so the page stays snappy.
    with ThreadPoolExecutor(max_workers=max(1, len(urls))) as ex:
        accounts = list(ex.map(_fetch_email_usage, urls))
    # Fall back to the sheet's label if a reporter didn't send its own account.
    for acct, entry in zip(accounts, entries):
        if isinstance(acct, dict) and not acct.get("account") and entry.get("label"):
            acct["account"] = entry["label"]
    return jsonify({"ok": True, "configured": True, "accounts": accounts})


# ----------------------------------------------------------------------------
# Cancel a day's games — the board's one-switch weather call
# ----------------------------------------------------------------------------
# Normally today, but the page can also be pointed at tomorrow, so a washout
# can be called the afternoon before — after the 3 PM pickup sign-up deadline,
# when the list of who is actually playing is final.
def _cancel_day(raw):
    """("today"|"tomorrow", date). Anything unrecognised means today."""
    today = datetime.datetime.now(sheets._EASTERN).date()
    if (raw or "").strip().lower() == "tomorrow":
        return "tomorrow", today + datetime.timedelta(days=1)
    return "today", today


_LINKS_UNLOCK_SECS = 30 * 60
_links_misses = {}


def links_unlocked(view):
    """Manager Private Links needs its own password on top of the board login,
    so ordinary board members can't see (or email) the managers' links."""
    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if time.time() - float(session.get("links_ok_at", 0) or 0) > _LINKS_UNLOCK_SECS:
            return redirect(url_for("admin_manager_links_unlock"))
        return view(*args, **kwargs)
    return wrapped


@app.route("/admin/manager-links/unlock", methods=["GET", "POST"])
@login_required
def admin_manager_links_unlock():
    pw_on_file = sheets.manager_links_password()
    error = None
    if request.method == "POST":
        ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "?").split(",")[0].strip()
        now = time.time()
        misses = [t for t in _links_misses.get(ip, []) if now - t < 15 * 60]
        _links_misses[ip] = misses
        if len(misses) >= 5:
            error = "Too many tries. Please wait about 15 minutes."
        elif pw_on_file and hmac.compare_digest(
                _normalize_password(request.form.get("password", "")),
                _normalize_password(pw_on_file)):
            session["links_ok_at"] = now
            return redirect(url_for("admin_manager_links"))
        else:
            misses.append(now)
            error = "Incorrect password."
    return render_template("admin/manager-links-unlock.html", error=error,
                           configured=bool(pw_on_file), page_title="Manager Links")


def _base_url():
    return (request.headers.get("X-Forwarded-Proto", request.scheme).split(",")[0].strip()
            + "://" + request.host)


@app.route("/admin/manager-links")
@login_required
@links_unlocked
def admin_manager_links():
    """Each team's private manager sign-in link: see them, make or replace one,
    email every manager their own, and turn the general sign-in page off."""
    try:
        try:
            log = lineups._read_email_log()
        except Exception:
            log = None
        status, error = lineups.manager_link_status(_base_url(), log), None
        open_on = lineups.open_signin_on()
    except Exception as e:
        status, error, open_on, log = [], str(e), True, {}
    return render_template("admin/manager-links.html", status=status, error=error, log_ok=(log is not None),
                           open_on=open_on, result=session.pop("links_result", None),
                           page_title="Manager Links")


@app.route("/admin/manager-links/create", methods=["POST"])
@login_required
@links_unlocked
def admin_manager_links_create():
    try:
        n = lineups.ensure_team_links()
        session["links_result"] = {"msg": "%d new link%s created." % (n, "" if n == 1 else "s")}
    except Exception as e:
        session["links_result"] = {"msg": "Something went wrong: %s" % e, "bad": True}
    return redirect(url_for("admin_manager_links"))


@app.route("/admin/manager-links/new", methods=["POST"])
@login_required
@links_unlocked
def admin_manager_links_new():
    div, team = request.form.get("division", ""), request.form.get("team", "")
    try:
        if not any(t["team"] == team and t["division"] == div for t in lineups.all_teams()):
            raise ValueError("unknown team")
        lineups.make_team_link(div, team)
        session["links_result"] = {"msg": "New link made for %s. The old one no longer works." % team}
    except Exception as e:
        session["links_result"] = {"msg": "Something went wrong: %s" % e, "bad": True}
    return redirect(url_for("admin_manager_links"))


@app.route("/admin/manager-links/mark", methods=["POST"])
@login_required
@links_unlocked
def admin_manager_links_mark():
    """Record that a team's current link was already emailed (e.g. before the record existed)."""
    div, team = request.form.get("division", ""), request.form.get("team", "")
    try:
        if not any(t["team"] == team and t["division"] == div for t in lineups.all_teams()):
            raise ValueError("unknown team")
        lineups.mark_emailed(div, team)
        session["links_result"] = {"msg": "Noted: %s has already been emailed. The button will skip them." % team}
    except Exception as e:
        session["links_result"] = {"msg": "Something went wrong: %s" % e, "bad": True}
    return redirect(url_for("admin_manager_links"))


@app.route("/admin/manager-links/send", methods=["POST"])
@login_required
@links_unlocked
def admin_manager_links_send():
    try:
        r = lineups.send_manager_links(_base_url(), resend=(request.form.get("again") == "1"))
        bits = ["%d email%s sent." % (r["sent"], "" if r["sent"] == 1 else "s")]
        if r["note"]: bits.append(r["note"])
        if r["skipped"]: bits.append("%d already emailed earlier (skipped)." % len(r["skipped"]))
        if r["waiting"]:
            bits.append("Gmail's daily sending limit was reached. Still waiting to be emailed: %s. "
                        "Press the button again after the limit resets (usually the next day) and only these will be sent."
                        % ", ".join(r["waiting"]))
        if r["no_email"]: bits.append("No email on file for: %s." % ", ".join(r["no_email"]))
        if r["failed"]: bits.append("Couldn't send to: %s." % ", ".join(r["failed"]))
        if r.get("error"): bits.append("The email sender said: %s" % r["error"])
        session["links_result"] = {"msg": " ".join(bits), "bad": bool(r["no_email"] or r["failed"] or r["waiting"] or (not r["sent"] and not r["skipped"]))}
    except Exception as e:
        session["links_result"] = {"msg": "Something went wrong: %s" % e, "bad": True}
    return redirect(url_for("admin_manager_links"))


@app.route("/admin/manager-links/open", methods=["POST"])
@login_required
@links_unlocked
def admin_manager_links_open():
    on = request.form.get("on") == "1"
    try:
        lineups.set_open_signin(on)
        session["links_result"] = {"msg": "The general sign-in page is now %s." % ("ON" if on else "OFF")}
    except Exception as e:
        session["links_result"] = {"msg": "Something went wrong: %s" % e, "bad": True}
    return redirect(url_for("admin_manager_links"))


@app.route("/admin/stats-tracker")
@login_required
def admin_stats_tracker():
    """Which teams have entered stats for their recent games, and who a
    reminder would go to. Nothing here sends."""
    try:
        tracker = lineups.stats_tracker()
        targets = lineups.reminder_targets(tracker)
        error = None
    except Exception as e:
        tracker, targets, error = [], [], str(e)
    try:
        upcoming = lineups.upcoming_status()
    except Exception:
        upcoming = []
    return render_template("admin/stats-tracker.html", tracker=tracker, targets=targets,
                           upcoming=upcoming, pw=lineups.pretty_when,
                           error=error, result=session.pop("remind_result", None),
                           page_title="Game Stats Tracker")


@app.route("/admin/stats-tracker/remind", methods=["POST"])
@login_required
def admin_stats_remind():
    base = _base_url()
    try:
        session["remind_result"] = lineups.send_reminders(base)
    except Exception as e:
        session["remind_result"] = {"sent": 0, "no_email": [], "failed": [],
                                    "note": "Something went wrong: %s" % e}
    return redirect(url_for("admin_stats_tracker"))


@app.route("/admin/cancel")
@login_required
def admin_cancel():
    """Show who would be notified BEFORE anything is sent. Nothing here sends."""
    which, day = _cancel_day(request.args.get("day"))
    title = "Cancel Today's Games" if which == "today" else "Cancel Tomorrow's Games"
    try:
        plan = sheets.todays_cancellation_plan(day)
    except Exception as e:
        return render_template("admin/cancel.html", plan=None, error=str(e),
                               preview=None, page_title=title, which_day=which,
                               day_word=which)
    try:
        preview = sheets.cancellation_preview(plan)
    except Exception:
        preview = None
    return render_template("admin/cancel.html", plan=plan, error=None,
                           preview=preview, page_title=title, which_day=which,
                           day_word=which)


@app.route("/admin/cancel/send", methods=["POST"])
@login_required
def admin_cancel_send():
    which, day = _cancel_day(request.form.get("day"))
    # Typing CANCEL is the deliberate step — no one calls off a game by
    # brushing a button on their phone.
    if (request.form.get("confirm") or "").strip().upper() != "CANCEL":
        return redirect(url_for("admin_cancel", err="confirm", day=which))
    reason = (request.form.get("reason") or "").strip()
    location = (request.form.get("location") or "").strip()
    sent_by = (request.form.get("sent_by") or "").strip()
    banner_only = request.form.get("banner_only") == "1"
    shutoff = (request.form.get("shutoff") or "").strip()
    try:
        # Rebuild the plan for the chosen day here rather than trusting the
        # form — the page may have sat open since before the sign-up deadline.
        plan = sheets.todays_cancellation_plan(day)
        result = sheets.send_cancellation(reason, location, sent_by,
                                          plan=plan,
                                          banner_only=banner_only,
                                          shutoff=shutoff)
    except Exception as e:
        result = {"ok": False, "emailed": 0, "missed": [], "banner": False,
                  "note": "Something went wrong: %s" % e}
    session["cancel_result"] = {
        "ok": bool(result.get("ok")),
        "emailed": int(result.get("emailed") or 0),
        "missed": list(result.get("missed") or [])[:60],
        "note": str(result.get("note") or ""),
    }
    return redirect(url_for("admin_cancel", sent="1", day=which))


@app.route("/admin/notices/add", methods=["POST"])
@login_required
def admin_add():
    # This form only posts announcements now. Game-day cancellations go through
    # /admin/cancel, which posts the weather banner AND emails the players —
    # posting a weather notice by hand here skipped the emails.
    ntype = "announcement"
    message = request.form.get("message", "").strip()
    created_by = request.form.get("created_by", "").strip()
    url = request.form.get("url", "").strip()
    link_text = request.form.get("link_text", "").strip()
    if message:
        try:
            # Every announcement turns itself off: after the hours typed on the
            # form, or the site default if that box was left alone or unreadable.
            expires_at = sheets.announcement_expiry(request.form.get("hours", ""))
            sheets.add_notice(ntype, message, created_by, url, link_text,
                              expires_at=expires_at)
        except Exception:
            pass
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/notices/<nid>/toggle", methods=["POST"])
@login_required
def admin_toggle(nid):
    active = request.form.get("active") == "1"
    try:
        sheets.set_active(nid, active)
    except Exception:
        pass
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/notices/<nid>/shutoff", methods=["POST"])
@login_required
def admin_shutoff(nid):
    """Change the time a weather banner comes down by itself."""
    try:
        sheets.set_notice_shutoff(nid, request.form.get("shutoff", ""))
    except Exception:
        pass
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/notices/<nid>/hours", methods=["POST"])
@login_required
def admin_hours(nid):
    """Restart an announcement's countdown: off in this many hours from now."""
    try:
        sheets.set_announcement_hours(nid, request.form.get("hours", ""))
    except Exception:
        pass
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/notices/<nid>/edit", methods=["POST"])
@login_required
def admin_edit(nid):
    message = request.form.get("message", "").strip()
    if message:
        try:
            sheets.update_notice(nid, message)
        except Exception:
            pass
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/notices/<nid>/delete", methods=["POST"])
@login_required
def admin_delete(nid):
    try:
        sheets.delete_notice(nid)
    except Exception:
        pass
    return redirect(url_for("admin_dashboard"))



# ----------------------------------------------------------------------------
# Blackboard admin
# ----------------------------------------------------------------------------
@app.route("/admin/blackboard")
@login_required
def admin_blackboard():
    configured = sheets.is_configured()
    posts = []
    error = None
    if configured:
        try:
            posts = sheets.list_bb_posts()
        except Exception as e:
            error = str(e)
    editing = None
    edit_id = request.args.get("edit")
    if edit_id:
        for p in posts:
            if str(p.get("id")) == str(edit_id):
                editing = p
                break
    return render_template("admin/blackboard.html",
                           configured=configured, posts=posts,
                           error=error, editing=editing,
                           pickup_post_id=sheets.PICKUP_POST_ID)


@app.route("/admin/blackboard/add", methods=["POST"])
@login_required
def admin_bb_add():
    try:
        sheets.add_bb_post(request.form)
    except Exception:
        pass
    return redirect(url_for("admin_blackboard"))


@app.route("/admin/blackboard/<bid>/update", methods=["POST"])
@login_required
def admin_bb_update(bid):
    try:
        sheets.update_bb_post(bid, request.form)
    except Exception:
        pass
    return redirect(url_for("admin_blackboard"))


@app.route("/admin/blackboard/<bid>/toggle", methods=["POST"])
@login_required
def admin_bb_toggle(bid):
    active = request.form.get("active") == "1"
    try:
        sheets.set_bb_active(bid, active)
    except Exception:
        pass
    return redirect(url_for("admin_blackboard"))


@app.route("/admin/blackboard/<bid>/move", methods=["POST"])
@login_required
def admin_bb_move(bid):
    direction = "up" if request.form.get("direction") == "up" else "down"
    try:
        sheets.move_bb_post(bid, direction)
    except Exception:
        pass
    return redirect(url_for("admin_blackboard") + "#posts")


@app.route("/admin/blackboard/<bid>/delete", methods=["POST"])
@login_required
def admin_bb_delete(bid):
    try:
        sheets.delete_bb_post(bid)
    except Exception:
        pass
    return redirect(url_for("admin_blackboard"))



# ----------------------------------------------------------------------------
# In Memoriam admin
# ----------------------------------------------------------------------------
@app.route("/admin/memoriam")
@login_required
def admin_memoriam():
    configured = sheets.is_configured()
    entries, error = [], None
    if configured:
        try:
            entries = sheets.list_mem_entries()
        except Exception as e:
            error = str(e)

    # Which saved entry, if any, belongs to each man. First one wins, so a
    # name entered twice edits the same row rather than making a second.
    saved_by_name = {}
    for e in entries:
        saved_by_name.setdefault(_mem_key(e.get("name")), e)

    # The 13 built-in brothers, each with whatever has been saved for him, so
    # the panel can offer a direct "write his tribute" link per man.
    roster = []
    for man in IN_MEMORIAM_ROSTER:
        saved = saved_by_name.get(_mem_key(man["name"])) or {}
        roster.append({
            "name": man["name"],
            "when": saved.get("when") or man.get("when", ""),
            "tribute": saved.get("tribute", ""),
            "has_photo": bool(saved.get("image") or man.get("image")),
            "entry_id": saved.get("id", ""),
        })

    # Mark the saved entries that fill in a built-in man rather than adding one.
    roster_names = {_mem_key(m["name"]): m["name"] for m in IN_MEMORIAM_ROSTER}
    for e in entries:
        e["fills_in"] = roster_names.get(_mem_key(e.get("name")), "")

    editing = None
    edit_id = request.args.get("edit")
    if edit_id:
        for e in entries:
            if str(e.get("id")) == str(edit_id):
                editing = e
                break

    # "Write his tribute" on a built-in man: start the form with his name in
    # it. If he already has a saved row, edit that one instead of making a second.
    prefill_man = None
    add_name = (request.args.get("add") or "").strip()
    if add_name and editing is None:
        saved = saved_by_name.get(_mem_key(add_name))
        if saved:
            return redirect(url_for("admin_memoriam", edit=saved.get("id")))
        for man in IN_MEMORIAM_ROSTER:
            if _mem_key(man["name"]) == _mem_key(add_name):
                prefill_man = man
                break
        editing = {"id": "", "name": prefill_man["name"] if prefill_man else add_name,
                   "when": "", "image": "", "tribute": "", "order": ""}

    return render_template("admin/manage-memoriam.html",
                           configured=configured, entries=entries,
                           error=error, editing=editing,
                           roster=roster, prefill_man=prefill_man)


@app.route("/admin/memoriam/add", methods=["POST"])
@login_required
def admin_mem_add():
    try:
        sheets.add_mem_entry(request.form)
    except Exception:
        pass
    return redirect(url_for("admin_memoriam"))


@app.route("/admin/memoriam/<eid>/update", methods=["POST"])
@login_required
def admin_mem_update(eid):
    try:
        sheets.update_mem_entry(eid, request.form)
    except Exception:
        pass
    return redirect(url_for("admin_memoriam"))


@app.route("/admin/memoriam/<eid>/toggle", methods=["POST"])
@login_required
def admin_mem_toggle(eid):
    active = request.form.get("active") == "1"
    try:
        sheets.set_mem_active(eid, active)
    except Exception:
        pass
    return redirect(url_for("admin_memoriam"))


@app.route("/admin/memoriam/<eid>/delete", methods=["POST"])
@login_required
def admin_mem_delete(eid):
    try:
        sheets.delete_mem_entry(eid)
    except Exception:
        pass
    return redirect(url_for("admin_memoriam"))


# ----------------------------------------------------------------------------
# Champions admin
# ----------------------------------------------------------------------------
@app.route("/admin/champions")
@login_required
def admin_champions():
    configured = sheets.is_configured()
    entries, error = [], None
    if configured:
        try:
            entries = sheets.list_champion_entries()
        except Exception as e:
            error = str(e)
    editing = None
    edit_id = request.args.get("edit")
    if edit_id:
        for e in entries:
            if str(e.get("id")) == str(edit_id):
                editing = e
                break
    return render_template("admin/manage-champions.html",
                           configured=configured, entries=entries,
                           error=error, editing=editing)


@app.route("/admin/champions/add", methods=["POST"])
@login_required
def admin_champions_add():
    try:
        sheets.add_champion_entry(request.form)
    except Exception:
        pass
    return redirect(url_for("admin_champions"))


@app.route("/admin/champions/<eid>/update", methods=["POST"])
@login_required
def admin_champions_update(eid):
    try:
        sheets.update_champion_entry(eid, request.form)
    except Exception:
        pass
    return redirect(url_for("admin_champions"))


@app.route("/admin/champions/<eid>/toggle", methods=["POST"])
@login_required
def admin_champions_toggle(eid):
    try:
        sheets.set_champion_active(eid, request.form.get("active") == "1")
    except Exception:
        pass
    return redirect(url_for("admin_champions"))


@app.route("/admin/champions/<eid>/delete", methods=["POST"])
@login_required
def admin_champions_delete(eid):
    try:
        sheets.delete_champion_entry(eid)
    except Exception:
        pass
    return redirect(url_for("admin_champions"))


# ----------------------------------------------------------------------------
# Hall of Fame admin
# ----------------------------------------------------------------------------
@app.route("/admin/hof")
@login_required
def admin_hof():
    configured = sheets.is_configured()
    entries, error = [], None
    if configured:
        try:
            entries = sheets.list_hof_entries()
        except Exception as e:
            error = str(e)
    editing = None
    edit_id = request.args.get("edit")
    if edit_id:
        for e in entries:
            if str(e.get("id")) == str(edit_id):
                editing = e
                break
    return render_template("admin/manage-hof.html",
                           configured=configured, entries=entries,
                           error=error, editing=editing)


@app.route("/admin/hof/add", methods=["POST"])
@login_required
def admin_hof_add():
    try:
        sheets.add_hof_entry(request.form)
    except Exception:
        pass
    return redirect(url_for("admin_hof"))


@app.route("/admin/hof/<eid>/update", methods=["POST"])
@login_required
def admin_hof_update(eid):
    try:
        sheets.update_hof_entry(eid, request.form)
    except Exception:
        pass
    return redirect(url_for("admin_hof"))


@app.route("/admin/hof/<eid>/toggle", methods=["POST"])
@login_required
def admin_hof_toggle(eid):
    active = request.form.get("active") == "1"
    try:
        sheets.set_hof_active(eid, active)
    except Exception:
        pass
    return redirect(url_for("admin_hof"))


@app.route("/admin/hof/<eid>/delete", methods=["POST"])
@login_required
def admin_hof_delete(eid):
    try:
        sheets.delete_hof_entry(eid)
    except Exception:
        pass
    return redirect(url_for("admin_hof"))



# ----------------------------------------------------------------------------
# Board of Directors admin
# ----------------------------------------------------------------------------
@app.route("/admin/board")
@login_required
def admin_board():
    configured = sheets.is_configured()
    members, error = [], None
    if configured:
        try:
            members = sheets.list_board_members()
        except Exception as e:
            error = str(e)
    editing = None
    edit_id = request.args.get("edit")
    if edit_id:
        for m in members:
            if str(m.get("id")) == str(edit_id):
                editing = m
                break
    return render_template("admin/manage-board.html",
                           configured=configured, members=members,
                           error=error, editing=editing)


@app.route("/admin/board/add", methods=["POST"])
@login_required
def admin_board_add():
    try:
        sheets.add_board_member(request.form)
    except Exception:
        pass
    return redirect(url_for("admin_board"))


@app.route("/admin/board/<mid>/update", methods=["POST"])
@login_required
def admin_board_update(mid):
    try:
        sheets.update_board_member(mid, request.form)
    except Exception:
        pass
    return redirect(url_for("admin_board"))


@app.route("/admin/board/<mid>/toggle", methods=["POST"])
@login_required
def admin_board_toggle(mid):
    active = request.form.get("active") == "1"
    try:
        sheets.set_board_active(mid, active)
    except Exception:
        pass
    return redirect(url_for("admin_board"))


@app.route("/admin/board/<mid>/delete", methods=["POST"])
@login_required
def admin_board_delete(mid):
    try:
        sheets.delete_board_member(mid)
    except Exception:
        pass
    return redirect(url_for("admin_board"))



# ----------------------------------------------------------------------------
# Sponsors admin
# ----------------------------------------------------------------------------
@app.route("/admin/sponsors")
@login_required
def admin_sponsors():
    """Sponsors are managed in one place: the 'Patron Form Responses' tab of
    the Website Control Sheet (still called 'Sponsor Form Responses' until it
    is renamed). This page just points there."""
    sheet_url, tab_name = sheets.sponsor_sheet_link()
    return render_template("admin/manage-sponsors.html", page_title="Patrons",
                           sheet_url=sheet_url, tab_name=tab_name)


# ----------------------------------------------------------------------------
# Division rules admin — reached from the Board Portal like every other content
# page. Any board member who can sign into the portal can write or update any
# division's rules; the divisions sort out among themselves who writes what.
# ----------------------------------------------------------------------------
@app.route("/admin/rules")
@login_required
def admin_rules():
    mine = list(sheets.DIVISIONS)
    configured = sheets.is_configured()
    rows, error = [], None
    if configured:
        try:
            rows = [dict(r, updated_display=pretty_date(r.get("updated_at")))
                    for r in sheets.list_division_rules()
                    if r["division"] in mine]
        except Exception as e:
            error = str(e)
    editing = None
    edit_id = request.args.get("edit")
    if edit_id:
        for r in rows:
            if r["id"] == str(edit_id):
                editing = r
                break
    return render_template("admin/manage-rules.html",
                           page_title="Division Rules",
                           configured=configured, rows=rows, error=error,
                           editing=editing, divisions=mine,
                           saved=request.args.get("saved"),
                           problem=request.args.get("problem"),
                           max_chars=sheets.RULES_MAX_CHARS)


def _rules_problem(form):
    """Plain-English reason the form can't be saved, or '' if it's fine."""
    division = (form.get("division") or "").strip()
    if division not in sheets.DIVISIONS:
        return "Please choose a division."
    if not (form.get("season") or "").strip():
        return "Please give the rules a season name, such as Fall 2026."
    source = (form.get("source") or "written").strip()
    if source == "link":
        url = (form.get("url") or "").strip()
        if not url.lower().startswith("https://"):
            return "Please paste the document's full web address, starting with https://"
    else:
        body = (form.get("body") or "").strip()
        if not body:
            return "Please type or paste the rules before saving."
        if len(body) > sheets.RULES_MAX_CHARS:
            return ("These rules are too long to store (%s characters, limit %s). "
                    "Split them up, or keep them in a Google Doc and paste the "
                    "link instead." % (len(body), sheets.RULES_MAX_CHARS))
    return ""


@app.route("/admin/rules/save", methods=["POST"])
@login_required
def admin_rules_save():
    problem = _rules_problem(request.form)
    if problem:
        return redirect(url_for("admin_rules", problem=problem,
                                edit=request.form.get("id") or None))
    rule_id = (request.form.get("id") or "").strip()
    try:
        if rule_id:
            sheets.update_division_rules(rule_id, request.form)
        else:
            sheets.add_division_rules(request.form)
    except Exception as e:
        return redirect(url_for("admin_rules", problem="Couldn't save: %s" % e))
    return redirect(url_for("admin_rules", saved="1"))


@app.route("/admin/rules/<rid>/status", methods=["POST"])
@login_required
def admin_rules_status(rid):
    try:
        sheets.set_division_rules_status(rid, request.form.get("status", "archived"))
    except Exception:
        pass
    return redirect(url_for("admin_rules", saved="1"))


@app.route("/admin/rules/<rid>/new-season", methods=["POST"])
@login_required
def admin_rules_new_season(rid):
    """Copy this season's rules into a new season to amend — the workflow the
    divisions actually use each year."""
    season = (request.form.get("season") or "").strip()
    if not season:
        return redirect(url_for("admin_rules",
                                problem="Please name the new season, such as Fall 2026."))
    try:
        new_id = sheets.start_new_season(rid, season,
                                         request.form.get("updated_by", ""))
    except Exception as e:
        return redirect(url_for("admin_rules", problem="Couldn't start the season: %s" % e))
    return redirect(url_for("admin_rules", edit=new_id, saved="1"))


@app.route("/admin/rules/<rid>/delete", methods=["POST"])
@login_required
def admin_rules_delete(rid):
    try:
        sheets.delete_division_rules(rid)
    except Exception:
        pass
    return redirect(url_for("admin_rules", saved="1"))


# ----------------------------------------------------------------------------
# Schedule editor (admin — any signed-in board member)
# ----------------------------------------------------------------------------
@app.route("/admin/schedule/unlock", methods=["GET", "POST"])
def admin_schedule_unlock():
    # The Schedule Password was retired; keep old bookmarks working.
    return redirect(url_for("admin_schedule"))


@app.route("/admin/schedule")
@login_required
def admin_schedule():
    division = (request.args.get("division") or "RED").strip().upper()
    if division not in ("RED", "WHITE", "BLUE"):
        division = "RED"
    games = [g for g in sheets.schedule_editor_games() if g["division"] == division]
    try:
        changes = sheets.schedule_change_log()
    except Exception:
        changes = []
    teams = sheets.schedule_team_options()
    return render_template(
        "admin/schedule.html", page_title="Edit Schedule & Umpires",
        division=division, games=games, teams=teams[division],
        fields=sheets.game_field_options(), statuses=sheets.SCHEDULE_STATUSES,
        game_types=sheets.GAME_TYPES,
        umpires=sheets.umpire_options()[division],
        changes=changes, saved=request.args.get("saved"),
        problem=request.args.get("problem"),
        changed_by=session.get("schedule_by", ""))


@app.route("/admin/schedule/save", methods=["POST"])
@login_required
def admin_schedule_save():
    division = (request.form.get("division") or "RED").strip().upper()
    by = (request.form.get("changed_by") or "").strip()
    if by:
        session["schedule_by"] = by
    expected = {k: request.form.get("was_" + k, "")
                for k in ("date", "time", "home", "away")}
    ok, message = sheets.update_schedule_game(
        request.form.get("row", ""), expected, request.form, by or "Admin")
    return redirect(url_for("admin_schedule", division=division,
                            **({"saved": message} if ok else {"problem": message})))


@app.route("/admin/schedule/add", methods=["POST"])
@login_required
def admin_schedule_add():
    division = (request.form.get("division") or "RED").strip().upper()
    by = (request.form.get("changed_by") or "").strip()
    if by:
        session["schedule_by"] = by
    ok, message = sheets.add_schedule_game(request.form, by or "Admin")
    return redirect(url_for("admin_schedule", division=division,
                            **({"saved": message} if ok else {"problem": message})))


# ----------------------------------------------------------------------------
# Umpire list (admin) — who the schedule editor offers for each division
# ----------------------------------------------------------------------------
@app.route("/admin/umpires")
@login_required
def admin_umpires():
    division = (request.args.get("division") or "RED").strip().upper()
    if division not in ("RED", "WHITE", "BLUE"):
        division = "RED"
    return render_template(
        "admin/umpires.html", page_title="Umpire List", division=division,
        lists=sheets.umpire_options(), saved=request.args.get("saved"),
        problem=request.args.get("problem"))


@app.route("/admin/umpires/<any(add, remove):action>", methods=["POST"])
@login_required
def admin_umpires_change(action):
    division = (request.form.get("division") or "").strip().upper()
    change = sheets.add_umpire if action == "add" else sheets.remove_umpire
    ok, message = change(request.form.get("name", ""), division)
    return redirect(url_for("admin_umpires", division=division,
                            **({"saved": message} if ok else {"problem": message})))


# ----------------------------------------------------------------------------
# Past Seasons archive (admin) — save a finished season for good
# ----------------------------------------------------------------------------
@app.route("/admin/archive")
@login_required
def admin_archive():
    configured = sheets.archive_configured()
    seasons, live, error = [], None, None
    if configured:
        try:
            seasons = sheets.archived_seasons()
        except Exception as e:
            error = str(e)
        try:
            cur = sheets.league_season()
            games = cur.get("schedule", [])
            live = {"games": len(games),
                    "scored": sum(1 for g in games if g["score_home"] != ""
                                  and g["score_away"] != ""),
                    "teams": sum(len(v) for v in cur.get("rosters", {}).values())}
        except Exception:
            live = None
    return render_template("admin/archive.html", page_title="Past Seasons",
                           configured=configured, seasons=seasons, live=live,
                           error=error, saved=request.args.get("saved"),
                           problem=request.args.get("problem"),
                           suggestion=re.sub(r"\s+Season$", "", sheets.season_name() or "", flags=re.I) if configured else "")


@app.route("/admin/archive/save", methods=["POST"])
@login_required
def admin_archive_save():
    name = sheets.clean_season_name(request.form.get("season"))
    try:
        result = sheets.archive_current_season(name)
    except ValueError as e:
        return redirect(url_for("admin_archive", problem=str(e)))
    except Exception as e:
        return redirect(url_for("admin_archive",
                                problem="Couldn't save the season: %s" % e))
    return redirect(url_for("admin_archive", saved=(
        "%s saved: %d games (%d with final scores) and %d players on %d teams."
        % (name, result["games"], result["scored"], result["players"], result["teams"]))))


@app.route("/admin/archive/delete", methods=["POST"])
@login_required
def admin_archive_delete():
    name = sheets.clean_season_name(request.form.get("season"))
    try:
        sheets.delete_archived_season(name)
    except Exception as e:
        return redirect(url_for("admin_archive", problem="Couldn't remove it: %s" % e))
    return redirect(url_for("admin_archive", saved="%s removed from the archive." % name))


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)
