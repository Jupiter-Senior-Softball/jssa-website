"""
sheets.py — read/write the website's content sheet via a Google service account.

Design notes
------------
* Points at a DEDICATED "JSSA Website Content" spreadsheet (SHEET_ID), NOT the
  league's member sheet. The service account therefore never has access to
  member emails or passwords — only website content.
* All website notices live on one tab (WebsiteNotices), auto-created if missing.
* The homepage's active-notice lookup is cached briefly so we don't hit the
  Google API on every page view.
* Everything degrades gracefully: if the service account / sheet id aren't
  configured yet, is_configured() returns False and the public site runs
  normally with no dynamic banner.

Required environment variables (set in Render):
    GOOGLE_SERVICE_ACCOUNT_JSON  — full JSON of the service-account key
    SHEET_ID                     — id of the "JSSA Website Content" spreadsheet
"""

import os
import json
import time
import uuid
import datetime
import threading
import re

SHEET_ID = os.environ.get("SHEET_ID", "").strip()
_SA_JSON = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()

NOTICES_TAB = "WebsiteNotices"
HEADERS = ["id", "type", "message", "active", "created_by", "created_at", "url", "link_text",
           "expires_at"]

_CACHE_TTL = 300  # seconds (5 min — reduces API quota pressure)
_cache = {"notices": [], "ts": 0.0}
_lock = threading.Lock()


def is_configured():
    """True only when both the service account and sheet id are present."""
    return bool(SHEET_ID and _SA_JSON)


def service_account_email():
    """The service account's email (client_email) — the address to share Drive
    folders/sheets with so the site can read them. This is a public identifier,
    NOT a secret (the private key is never exposed)."""
    try:
        return json.loads(_SA_JSON).get("client_email", "") if _SA_JSON else ""
    except Exception:
        return ""


def _worksheet():
    """Return the WebsiteNotices worksheet, creating it (with headers) if needed."""
    import gspread
    from google.oauth2.service_account import Credentials

    info = json.loads(_SA_JSON)
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    creds = Credentials.from_service_account_info(info, scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(SHEET_ID)
    try:
        ws = sh.worksheet(NOTICES_TAB)
        _ensure_headers(ws, HEADERS)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=NOTICES_TAB, rows=200, cols=len(HEADERS))
        ws.update([HEADERS], "A1")
    return ws


def _ensure_headers(ws, headers):
    """Make sure the sheet's header row contains every column we expect.
    Any missing columns (e.g. a newly added 'url') are appended on the end so
    older sheets keep working without manual editing."""
    try:
        existing = ws.row_values(1)
    except Exception:
        existing = []
    missing = [h for h in headers if h not in existing]
    if not existing:
        ws.update([headers], "A1")
    elif missing:
        ws.update([existing + missing], "A1")


def _is_true(value):
    return str(value).strip().upper() in ("TRUE", "1", "YES", "Y")


def list_notices():
    """All notices, newest first. Returns a list of dicts."""
    if not is_configured():
        return []
    ws = _worksheet()
    records = ws.get_all_records(expected_headers=HEADERS)
    return list(reversed(records))


# Weather / cancellation banners come down by themselves. Each weather post
# carries a "shuts off at" time (the `expires_at` column, stored in UTC). It
# defaults to 1:00 PM Eastern and the person posting can change it. Nothing runs
# on a timer: the homepage simply skips a notice whose time has passed.
NOTICE_TZ = "America/New_York"
DEFAULT_SHUTOFF = "13:00"


def _notice_tz():
    import zoneinfo
    return zoneinfo.ZoneInfo(NOTICE_TZ)


def parse_shutoff_time(text):
    """'13:00' or '1:00 PM' -> (13, 0), or None if it isn't a time."""
    t = str(text or "").strip().upper().replace(".", "")
    for fmt in ("%H:%M", "%I:%M %p", "%I:%M%p", "%I %p"):
        try:
            d = datetime.datetime.strptime(t, fmt)
            return d.hour, d.minute
        except ValueError:
            pass
    return None


def _parse_expiry(text):
    """The stored expires_at -> an aware UTC datetime, or None (never expires)."""
    t = str(text or "").strip()
    if not t:
        return None
    try:
        d = datetime.datetime.fromisoformat(t.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=datetime.timezone.utc)


def shutoff_for_new_post(hhmm, now=None, on_date=None):
    """The expires_at to store for a notice posted now, with the shutoff given
    as a time of day (blank = the 1:00 PM default). If that time has already
    passed today, the banner stays up until 11:59 PM tonight instead, so a late
    post is never taken down the instant it appears and never lingers into
    tomorrow. Returns (utc ISO string, fell_back).

    `on_date` pins the shutoff to a particular day. A cancellation posted the
    afternoon before has to stay up past midnight and through the next
    morning — without this it would come down tonight, hours before the
    players it is warning ever look at the site."""
    hm = parse_shutoff_time(hhmm) or parse_shutoff_time(DEFAULT_SHUTOFF)
    now = now or datetime.datetime.now(datetime.timezone.utc)
    local = now.astimezone(_notice_tz())

    if on_date and on_date > local.date():
        target = datetime.datetime.combine(
            on_date, datetime.time(hm[0], hm[1]), tzinfo=_notice_tz())
        return (target.astimezone(datetime.timezone.utc)
                .isoformat(timespec="seconds").replace("+00:00", "Z"), False)

    target = local.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
    fell_back = target <= local
    if fell_back:
        target = local.replace(hour=23, minute=59, second=0, microsecond=0)
    return (target.astimezone(datetime.timezone.utc)
            .isoformat(timespec="seconds").replace("+00:00", "Z"), fell_back)


def notice_expired(rec, now=None):
    exp = _parse_expiry(rec.get("expires_at"))
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return bool(exp and now >= exp)


def notice_shutoff_info(rec):
    """For the admin list: {'value': '13:00', 'label': '1:00 PM', 'expired': bool}
    — or None for a notice with no automatic shutoff."""
    exp = _parse_expiry(rec.get("expires_at"))
    if not exp:
        return None
    local = exp.astimezone(_notice_tz())
    return {"value": local.strftime("%H:%M"),
            "label": local.strftime("%I:%M %p").lstrip("0"),
            # Announcements can stay up for days, so they need the date too.
            "when": "%s, %s %d at %s" % (local.strftime("%a"), local.strftime("%b"),
                                         local.day,
                                         local.strftime("%I:%M %p").lstrip("0")),
            "expired": notice_expired(rec)}


# Announcements turn themselves off too, but on a countdown rather than at a
# time of day: "stay up for N hours from when it was posted". N defaults to the
# "Announcement Hours" row on the Site Settings tab (12 if there is no row),
# and whoever posts can raise or lower it for that one announcement.
FALLBACK_ANNOUNCEMENT_HOURS = 12
MAX_ANNOUNCEMENT_HOURS = 24 * 365


def parse_hours(text):
    """'48', '36.5', '72 hours' -> a number of hours, or None if it isn't a
    sensible one (blank, zero, negative, not a number, more than a year)."""
    m = re.match(r"^\s*(\d+(?:\.\d+)?)", str(text or "").replace(",", ""))
    if not m:
        return None
    hours = float(m.group(1))
    if hours <= 0 or hours > MAX_ANNOUNCEMENT_HOURS:
        return None
    return int(hours) if hours == int(hours) else hours


def default_announcement_hours():
    """How long a new announcement stays up unless the poster says otherwise."""
    try:
        raw = _setting("Announcement Hours", "Announcement Default Hours",
                       "Announcement Turn Off Hours")
    except Exception:
        raw = ""
    return parse_hours(raw) or FALLBACK_ANNOUNCEMENT_HOURS


def announcement_expiry(hours=None, now=None):
    """The expires_at to store for an announcement that should stay up `hours`
    from now. Blank or unreadable hours = the site default."""
    hours = parse_hours(hours) or default_announcement_hours()
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return ((now + datetime.timedelta(hours=hours))
            .astimezone(datetime.timezone.utc)
            .isoformat(timespec="seconds").replace("+00:00", "Z"))


def set_announcement_hours(notice_id, hours, now=None):
    """Restart an announcement's countdown: it comes down `hours` from now.
    Returns False (and writes nothing) if hours isn't a sensible number."""
    if parse_hours(hours) is None:
        return False
    ws = _worksheet()
    col = HEADERS.index("expires_at") + 1
    for i, rec in enumerate(ws.get_all_records(expected_headers=HEADERS)):
        if str(rec.get("id")) == str(notice_id):
            ws.update_cell(i + 2, col, announcement_expiry(hours, now=now))
            break
    _invalidate()
    return True


MAX_SLIDES = 6   # most notices the sliding banner will rotate through


def active_notices():
    """
    Every notice that should show in the site banner, in display order:
    weather/cancellation notices first, then announcements (newest first).
    Notices past their shutoff time are skipped. The banner slides through them
    when there is more than one.
    Cached for _CACHE_TTL seconds; last good value is kept on error.
    """
    now = time.time()
    with _lock:
        if now - _cache["ts"] < _CACHE_TTL:
            return _notices_if_current(_cache["notices"])

    try:
        notices = []
        if is_configured():
            actives = [r for r in list_notices()
                       if _is_true(r.get("active")) and not notice_expired(r)
                       and str(r.get("message") or "").strip()]
            weather = [r for r in actives if str(r.get("type")) == "weather"]
            others = [r for r in actives if str(r.get("type")) != "weather"]
            for r in (weather + others)[:MAX_SLIDES]:
                notices.append({
                    "type": str(r.get("type") or "announcement"),
                    "message": str(r.get("message") or ""),
                    "url": str(r.get("url") or "").strip(),
                    "link_text": str(r.get("link_text") or "").strip(),
                    "expires_at": str(r.get("expires_at") or "").strip(),
                })
        with _lock:
            _cache["notices"] = notices
            _cache["ts"] = now
        return _notices_if_current(notices)
    except Exception:
        # On any API hiccup, keep showing the last known value rather than break.
        return _notices_if_current(_cache["notices"])


def active_notice():
    """The single most important notice (or None). Kept for callers that only
    need to know what is showing first, e.g. cancellation checks."""
    notices = active_notices()
    return notices[0] if notices else None


def _notices_if_current(notices):
    """Cached notices may outlive their shutoff time (the cache lasts minutes):
    drop each one the moment its time passes rather than when the cache refreshes."""
    return [n for n in (notices or []) if not notice_expired(n)]


def _invalidate():
    with _lock:
        _cache["ts"] = 0.0


def add_notice(ntype, message, created_by, url="", link_text="", expires_at=""):
    ntype = "weather" if ntype == "weather" else "announcement"
    row = [
        uuid.uuid4().hex[:8],
        ntype,
        message,
        "TRUE",
        created_by or "Admin",
        datetime.datetime.utcnow().isoformat(timespec="seconds") + "Z",
        url.strip() if url else "",
        link_text.strip() if link_text else "",
        expires_at or "",
    ]
    ws = _worksheet()
    ws.append_row(row, value_input_option="USER_ENTERED")
    _invalidate()


def set_active(notice_id, active):
    ws = _worksheet()
    records = ws.get_all_records(expected_headers=HEADERS)
    col = HEADERS.index("active") + 1
    for i, rec in enumerate(records):
        if str(rec.get("id")) == str(notice_id):
            ws.update_cell(i + 2, col, "TRUE" if active else "FALSE")
            exp_col = HEADERS.index("expires_at") + 1
            if active and str(rec.get("type")) != "weather":
                # An announcement turned back on gets a fresh countdown, so it
                # still turns itself off without anyone remembering to.
                ws.update_cell(i + 2, exp_col, announcement_expiry())
            elif active and str(rec.get("expires_at") or "").strip():
                # Turning a notice back on means "show it" — don't let an old
                # shutoff time hide it again straight away.
                ws.update_cell(i + 2, exp_col, "")
            break
    _invalidate()


def set_notice_shutoff(notice_id, hhmm):
    """Change when a notice comes down, as a time of day on the day it was
    posted. Blank removes the automatic shutoff. A time already past takes the
    notice down. Returns False if the time can't be understood."""
    hhmm = str(hhmm or "").strip()
    hm = parse_shutoff_time(hhmm) if hhmm else None
    if hhmm and hm is None:
        return False
    ws = _worksheet()
    col = HEADERS.index("expires_at") + 1
    for i, rec in enumerate(ws.get_all_records(expected_headers=HEADERS)):
        if str(rec.get("id")) != str(notice_id):
            continue
        value = ""
        if hm:
            posted = _parse_expiry(rec.get("created_at")) or datetime.datetime.now(
                datetime.timezone.utc)
            day = posted.astimezone(_notice_tz())
            target = day.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)
            value = (target.astimezone(datetime.timezone.utc)
                     .isoformat(timespec="seconds").replace("+00:00", "Z"))
        ws.update_cell(i + 2, col, value)
        break
    _invalidate()
    return True


def delete_notice(notice_id):
    ws = _worksheet()
    records = ws.get_all_records(expected_headers=HEADERS)
    for i, rec in enumerate(records):
        if str(rec.get("id")) == str(notice_id):
            ws.delete_rows(i + 2)
            break
    _invalidate()


def update_notice(notice_id, message):
    """Change the wording of an existing notice in place."""
    ws = _worksheet()
    records = ws.get_all_records(expected_headers=HEADERS)
    col = HEADERS.index("message") + 1
    for i, rec in enumerate(records):
        if str(rec.get("id")) == str(notice_id):
            ws.update_cell(i + 2, col, message)
            break
    _invalidate()


# ----------------------------------------------------------------------------
# Game Day Teams — read-only display of the league's PUBLIC teams sheet.
#
# Points at a SEPARATE, already-public spreadsheet ("JSSA Public Member View —
# Schedule & Teams"). We only ever read the roster block (names, positions,
# Home/Visitor, captain flags). We never read or display emails — the public
# sheet has none next to players, and member emails live in Tom's private
# back-end sheets that this app never touches.
# ----------------------------------------------------------------------------
TEAMS_SHEET_ID = os.environ.get(
    "TEAMS_SHEET_ID", "1oHgGae0aXVVsr7t9hmDmoLxZWO5p9rLFPebSsXoFfAA"
).strip()
TEAMS_TAB = os.environ.get("TEAMS_TAB", "Game_Day_Teams").strip()

# The master member list (Players by Division) lives in its own spreadsheet,
# separate from the game-day schedule sheet above. Defaults to the league's
# master roster sheet; override with ROSTER_SHEET_ID in Render if it ever moves.
ROSTER_SHEET_ID = os.environ.get(
    "ROSTER_SHEET_ID", "1YHKk8GLM9kqzSoWFxuUtFCH-B6crZ7SP5m4vogJVBwg"
).strip()

_teams_cache = {"data": None, "ts": 0.0}
_TEAMS_TTL = 120  # seconds — 2 min so a fresh publish shows up quickly


def teams_is_configured():
    return bool(TEAMS_SHEET_ID and _SA_JSON)


def _open_teams_spreadsheet():
    """Open the public Game Day spreadsheet (read-only). Shared by the roster
    reader and the Website Controls reader below."""
    import gspread
    from google.oauth2.service_account import Credentials

    info = json.loads(_SA_JSON)
    # Read-only scope is all we need for the public teams sheet.
    scopes = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
    creds = Credentials.from_service_account_info(info, scopes=scopes)
    gc = gspread.authorize(creds)
    return gc.open_by_key(TEAMS_SHEET_ID)


def _teams_worksheet():
    sh = _open_teams_spreadsheet()
    try:
        return sh.worksheet(TEAMS_TAB)
    except Exception:
        # Fall back to the first tab if the name ever changes.
        return sh.get_worksheet(0)


def _clean(s):
    return str(s or "").strip()


def _is_field_label(text):
    """A column header that names a playing field/venue slot."""
    t = _clean(text).lower()
    return t.startswith("field") or "maplewood" in t


def _parse_marker(cell):
    """
    Turn a field-column cell into (side, is_captain) or None.
    Examples: 'H' -> ('Home', False); 'V Captain' -> ('Visitor', True).
    """
    t = _clean(cell)
    if not t:
        return None
    up = t.upper()
    side = None
    if up.startswith("H"):
        side = "Home"
    elif up.startswith("V"):
        side = "Visitor"
    if side is None:
        return None
    is_captain = "CAPTAIN" in up
    return side, is_captain


def _is_stale_gameday(date_str):
    """True if a game-day header date is in the past, or is today and it's past
    noon Eastern (games are over). Used to auto-hide stale rosters. Unparseable
    dates are treated as not stale (show whatever's there)."""
    try:
        game_date = datetime.datetime.strptime(date_str, "%A, %B %d, %Y").date()
        now_et = datetime.datetime.now(tz=_EASTERN)  # handles daylight saving
        today = now_et.date()
        if game_date < today:
            return True
        if game_date == today and now_et.hour >= 12:
            return True
    except ValueError:
        pass
    return False


def _parse_teams_block(rows, enforce_date_window=True):
    """
    Parse the topmost game-day block from the worksheet's raw rows.
    Returns a structured dict or None.

    enforce_date_window: when True (the live automated page) a roster whose game
    date is in the past — or today after noon — is hidden. The manual TEST page
    passes False so the board can always see what they just published while
    experimenting, no matter the time of day.
    """
    # 1) Find the title row ("JSSA Game Day Teams").
    start = None
    for i, row in enumerate(rows):
        if row and "game day teams" in _clean(row[0]).lower():
            start = i
            break
    if start is None:
        return None

    # 2) Pull the human-readable date / park / info lines that follow the title,
    #    up until the counts row or the column-header row.
    date_str, park_str, info_str = "", "", ""
    header_idx = None
    time_row = None
    field_cols = []  # (col_index, label)

    j = start + 1
    info_lines = []
    while j < len(rows):
        row = rows[j]
        first = _clean(row[0]) if row else ""
        low = first.lower()

        # Optional game-time row: ["", "Game Time", <one time per field column>].
        # The label sits in the SECOND cell with the first left blank, so an older
        # copy of this parser simply skips the row instead of showing it.
        if not first and len(row) > 1 and _clean(row[1]).lower().startswith("game time"):
            time_row = row
            j += 1
            continue

        # Column header row: "Today's Players | Preferred Positions | Field ..."
        if low.startswith("today's player") or low.startswith("todays player"):
            header_idx = j
            for ci, cell in enumerate(row):
                if _is_field_label(cell):
                    field_cols.append((ci, _clean(cell)))
            break

        # Counts row like "48,16,0,16,16" — skip it.
        digits = [c for c in row if _clean(c)]
        if first and first.replace(",", "").isdigit():
            j += 1
            continue

        if first:
            info_lines.append(first)
        j += 1

    if header_idx is None or not field_cols:
        return None

    # Assign date / park / extra info from the collected lines.
    if len(info_lines) >= 1:
        date_str = info_lines[0]
    if len(info_lines) >= 2:
        park_str = info_lines[1]
    extras = [ln for ln in info_lines[2:] if ln]
    # Drop the prediction-game promo & "emails discontinued" reminder lines.
    extras = [
        e for e in extras
        if "prediction" not in e.lower() and "email" not in e.lower()
    ]
    info_str = " · ".join(extras)

    # 3) Build a field container per field column.
    fields = []
    col_to_field = {}
    for ci, label in field_cols:
        f = {"name": label, "home": [], "visitor": [],
             "time": _clean_time(time_row[ci]) if time_row and len(time_row) > ci else ""}
        col_to_field[ci] = f
        fields.append(f)

    # 4) Walk player rows until a blank/terminating row.
    k = header_idx + 1
    while k < len(rows):
        row = rows[k]
        name = _clean(row[0]) if row else ""
        if not name:
            break
        # Stop if we hit the next block's title (shouldn't happen for topmost).
        if "game day teams" in name.lower():
            break

        positions = _clean(row[1]) if len(row) > 1 else ""

        placed = False
        for ci, fld in col_to_field.items():
            cell = row[ci] if len(row) > ci else ""
            parsed = _parse_marker(cell)
            if parsed:
                side, is_captain = parsed
                entry = {
                    "name": name,
                    "slug": _slug(name),
                    "pos": positions,
                    "captain": is_captain,
                }
                (fld["home"] if side == "Home" else fld["visitor"]).append(entry)
                placed = True
                break
        k += 1
        if not placed:
            # Row had a name but no recognizable side marker; skip quietly.
            continue

    # Sort each side so captains come first, then alphabetical by last name.
    for f in fields:
        for key in ("home", "visitor"):
            f[key].sort(key=lambda e: (not e["captain"],
                                        e["name"].split()[-1].lower(),
                                        e["name"].lower()))

    total = sum(len(f["home"]) + len(f["visitor"]) for f in fields)

    # Hide stale rosters (past, or today after noon) unless the caller opted out.
    # The Google Sheets API ignores tab visibility, so the header date is the
    # signal.
    if enforce_date_window and _is_stale_gameday(date_str):
        return None

    # The published location line (A3 on the Game Day Teams tab) can go stale if
    # a publish doesn't refresh it. The pickup schedule's "Game Field" is the
    # live source of truth for the venue, so prefer it when we can read it.
    try:
        live_venue = pickup_game_venue(date_str)
        if live_venue:
            park_str = live_venue
    except Exception:
        pass

    # Every field carries its own start time. A time the board set on the sheet
    # wins; a field with none shows the schedule's time for that date.
    if any(not f["time"] for f in fields):
        try:
            scheduled = pickup_game_time(date_str)
        except Exception:
            scheduled = ""
        if scheduled:
            for f in fields:
                if not f["time"]:
                    f["time"] = scheduled

    return {
        "date": date_str,
        "park": park_str,
        "info": info_str,
        "fields": fields,
        "total_players": total,
    }


def game_day_teams(enforce_date_window=True):
    """
    Structured current-game roster, or None if unavailable.

    The raw roster block is cached briefly so we don't hit the Google API on every
    page view; the stale-date filter is applied AFTER the cache, so the same cache
    serves both the normal (auto-hide) callers and a forced 'show it now' caller.
    Pass enforce_date_window=False (e.g. when the 'Game Day Button' switch is
    forced ON) to show the posted roster regardless of the time of day.
    """
    now = time.time()
    with _lock:
        fresh = _teams_cache["ts"] > 0 and now - _teams_cache["ts"] < _TEAMS_TTL
        block = _teams_cache["data"] if fresh else None

    if not fresh:
        try:
            block = None
            if teams_is_configured():
                ws = _teams_worksheet()
                rows = ws.get_all_values()
                block = _parse_teams_block(rows, enforce_date_window=False)
            with _lock:
                _teams_cache["data"] = block
                _teams_cache["ts"] = now
        except Exception:
            # On any hiccup, fall back to the last good value (may be None).
            with _lock:
                block = _teams_cache["data"]

    if block and enforce_date_window and _is_stale_gameday(block.get("date", "")):
        return None
    return block


# ----------------------------------------------------------------------------
# Manual (board-run) teams — a completely separate, opt-in lane.
# ----------------------------------------------------------------------------
# The board can build a game day BY HAND instead of using the automated
# assignment system. Their hand-built roster is published (by a button in the
# Emergency Backup spreadsheet) to its OWN tab — MANUAL_TEAMS_TAB — in the same
# public Game Day spreadsheet. The website reads it at /teams/manual.
#
# This is deliberately kept 100% independent of game_day_teams() above:
#   • different tab (never the live Game_Day_Teams tab)
#   • different cache
#   • its own page (/teams/manual), not linked from the homepage
# so the manual system can be tested alongside the automated one without either
# touching the other. Nothing here changes what the public /teams page shows.

MANUAL_TEAMS_TAB = os.environ.get("MANUAL_TEAMS_TAB", "Manual_Game_Day_Teams").strip()
_manual_teams_cache = {"data": None, "ts": 0.0}


def _manual_teams_worksheet():
    """The Manual_Game_Day_Teams tab in the public Game Day spreadsheet, or None
    if it doesn't exist yet (before the board has ever published a manual sheet).
    Unlike _teams_worksheet(), this does NOT fall back to the first tab — we never
    want to accidentally read the automated roster here."""
    sh = _open_teams_spreadsheet()
    try:
        return sh.worksheet(MANUAL_TEAMS_TAB)
    except Exception:
        return None


def manual_game_day_teams():
    """Structured roster from the hand-built Manual_Game_Day_Teams tab, or None.
    Mirrors game_day_teams() but for the manual lane, with its own cache and with
    the date window disabled so a fresh test is always visible."""
    now = time.time()
    with _lock:
        if _manual_teams_cache["ts"] > 0 and now - _manual_teams_cache["ts"] < _TEAMS_TTL:
            return _manual_teams_cache["data"]

    data = None
    try:
        if teams_is_configured():
            ws = _manual_teams_worksheet()
            if ws is not None:
                rows = ws.get_all_values()
                data = _parse_teams_block(rows, enforce_date_window=False)
        with _lock:
            _manual_teams_cache["data"] = data
            _manual_teams_cache["ts"] = now
        return data
    except Exception:
        return _manual_teams_cache["data"]


# The PRACTICE / TEST lane. The board's "Practice publish (TEST)" button writes
# to its OWN tab (never the real Manual_Game_Day_Teams tab) and flips the
# "Manual Test Button" switch ON. The private /teams/manual page shows this so
# the board can check a layout without touching the real public /teams page.
MANUAL_TEST_TEAMS_TAB = os.environ.get(
    "MANUAL_TEST_TEAMS_TAB", "Manual_Game_Day_Teams (TEST)").strip()
_manual_test_teams_cache = {"data": None, "ts": 0.0}


def _manual_test_teams_worksheet():
    """The 'Manual_Game_Day_Teams (TEST)' practice tab, or None if it doesn't
    exist yet. Like _manual_teams_worksheet(), it never falls back to another
    tab, so a missing practice tab simply reads as 'nothing posted.'"""
    sh = _open_teams_spreadsheet()
    try:
        return sh.worksheet(MANUAL_TEST_TEAMS_TAB)
    except Exception:
        return None


def manual_test_game_day_teams():
    """Structured roster from the practice '(TEST)' tab, or None. Mirrors
    manual_game_day_teams() but for the practice lane, with its own cache."""
    now = time.time()
    with _lock:
        c = _manual_test_teams_cache
        if c["ts"] > 0 and now - c["ts"] < _TEAMS_TTL:
            return c["data"]

    data = None
    try:
        if teams_is_configured():
            ws = _manual_test_teams_worksheet()
            if ws is not None:
                rows = ws.get_all_values()
                data = _parse_teams_block(rows, enforce_date_window=False)
        with _lock:
            _manual_test_teams_cache["data"] = data
            _manual_test_teams_cache["ts"] = now
        return data
    except Exception:
        return _manual_test_teams_cache["data"]


# ----------------------------------------------------------------------------
# Website Controls — small manual switches Tom flips in the Google Sheet
# ----------------------------------------------------------------------------
# These live on a "Website Controls" tab in the public Game Day sheet, laid out
# as plain "Setting | Value" rows. Right now there's one switch: the homepage
# "Game Day Rosters Are Posted" button. Missing tab or blank value falls back to
# AUTO, so the site behaves exactly as before until the tab is added.

WEBSITE_CONTROLS_TAB = os.environ.get(
    "WEBSITE_CONTROLS_TAB", "Website Controls").strip()
_controls_cache = {"data": None, "ts": 0.0}
_CONTROLS_TTL = 60  # seconds — picks up a flipped switch fast, easy on the API


def _website_controls():
    """{setting (lowercased): value} read from the Website Controls tab, or {}
    if the tab is missing / the API hiccups."""
    now = time.time()
    with _lock:
        c = _controls_cache
        if c["data"] is not None and now - c["ts"] < _CONTROLS_TTL:
            return c["data"]
    out = {}
    try:
        if teams_is_configured():
            ws = _open_teams_spreadsheet().worksheet(WEBSITE_CONTROLS_TAB)
            for row in ws.get_all_values():
                if len(row) >= 2 and str(row[0]).strip():
                    key = str(row[0]).strip().lower()
                    val = str(row[1]).strip()
                    out[key] = val
                    # Also store the letters-and-digits-only form of the label,
                    # so a setting still resolves when the row is typed with an
                    # apostrophe, a hyphen or extra spacing ("Member's Page").
                    squashed = re.sub(r"[^a-z0-9]", "", key)
                    if squashed and squashed not in out:
                        out[squashed] = val
    except Exception:
        out = {}
    with _lock:
        _controls_cache["data"] = out
        _controls_cache["ts"] = now
    return out


def _control_value(name):
    """Look up a Website Controls row, forgiving how the label was typed.

    Tries the label as written, then its letters-and-digits-only form, so
    "Members Page", "Member's Page" and "members-page" all find the same row.
    A setting silently not applying because of a stray apostrophe is a bad
    afternoon for whoever has to work out why.
    """
    controls = _website_controls()
    key = str(name).strip().lower()
    if key in controls:
        return controls[key]
    return controls.get(re.sub(r"[^a-z0-9]", "", key), "")


def roster_button_mode():
    """How the homepage 'Game Day Rosters Are Posted' button should behave:
        'ON'   — always show
        'OFF'  — always hide
        'AUTO' — follow the published-rosters + noon-timer logic (default)
    Set by the 'Game Day Button' row on the Website Controls tab."""
    val = _website_controls().get("game day button", "").strip().upper()
    return val if val in ("ON", "OFF") else "AUTO"


def manual_test_button_on():
    """True when the private TEST page (/teams/manual) should show the board's
    practice teams. Driven by the 'Manual Test Button' row on the Website
    Controls tab; the board's 'Practice publish (TEST)' turns it ON and 'Take
    teams DOWN' turns it OFF. Defaults to OFF (hidden) if the row is missing."""
    return _website_controls().get("manual test button", "").strip().upper() == "ON"


def season_mode():
    """Which season the homepage is set up for:
        'PICKUP' — the three big pickup-game buttons (spring/summer, default)
        'LEAGUE' — the three big organized-league buttons (fall/winter)
    Set by the 'Season Mode' row on the Website Controls tab. Anything other
    than LEAGUE (blank row, missing tab, typo) falls back to PICKUP, so the
    homepage keeps working exactly as it does today."""
    return "LEAGUE" if _setting("Season Mode").upper() == "LEAGUE" else "PICKUP"


def members_page_on():
    """Whether the public registered-members list and its links are shown.

    Driven by the 'Members Page' row on the Website Controls tab. Defaults to
    OFF, so the page can ship dark and be switched on only when the board is
    ready — and switched straight back off, with no code change and no deploy,
    if it turns out not to be wanted. Picked up within a minute either way.
    """
    return _setting_on(("Members Page",), False)


def leaders_page_on():
    """Whether the public League Leaders page and its menu link are shown.

    Driven by the 'Leaders Page' row on the Website Controls (or Site Settings)
    tab. Defaults to OFF so it can ship dark: add ?leaders=on to the page address
    to preview it, and set the row to ON when the board is ready."""
    return _setting_on(("Leaders Page",), False)


def leaders_show_numbers():
    """Whether the leaders page shows the actual numbers (batting averages, home
    run counts) beside the names. Driven by the 'Leaders Show Numbers' row;
    defaults to ON. Set it to OFF to list names in order without any numbers."""
    return _setting_on(("Leaders Show Numbers",), True)


def season_name():
    """The season label shown above the homepage buttons in LEAGUE mode, e.g.
    'Fall 2026 Season'. Free text from the 'Season Name' row on the Website
    Controls tab; falls back to a generic label if the row is blank."""
    return _setting("Season Name") or "League Season"


def season_first_pitch():
    """ISO8601 datetime (Eastern) for the homepage 'Countdown to First Pitch'
    badge, parsed from the 'Season First Pitch' row on the Site Settings tab
    (e.g. 'October 19, 2026 9:00 AM', '10/19/2026 9:00 AM', or
    '2026-10-19 09:00'). Returns '' if the row is blank or doesn't match one
    of those formats — never raises, so a typo just hides the badge instead
    of breaking the homepage."""
    raw = _clean(_setting("Season First Pitch", "First Pitch"))
    if not raw:
        return ""
    for fmt in ("%B %d, %Y %I:%M %p", "%B %d %Y %I:%M %p",
                "%m/%d/%Y %I:%M %p", "%m/%d/%Y %H:%M",
                "%Y-%m-%d %I:%M %p", "%Y-%m-%d %H:%M"):
        try:
            return datetime.datetime.strptime(raw, fmt).replace(
                tzinfo=_EASTERN).isoformat()
        except ValueError:
            continue
    return ""


def _password(label):
    """A password from the Site Settings tab, else the older Site Passwords tab."""
    val = _site_settings().get(_squash(label), "").strip()
    return val or _site_passwords().get(label, "").strip()


def photo_gallery_on():
    """Whether the homepage 'Highlights' photo section shows. Driven by the
    'Photo Gallery' row on the Site Settings tab. Defaults to ON, so the
    site is unchanged until the row says OFF."""
    return _setting_on(("Photo Gallery",), True)


def admin_password():
    """The Board Portal login password, from the 'Admin Password' row on the
    Site Passwords tab of the PRIVATE control sheet (never the public Game
    Day spreadsheet). Empty string if the row is missing/blank, which leaves
    the portal login disabled (matches the old 'not configured yet' behavior
    from when this lived in Render's ADMIN_PASSWORD env var)."""
    return _password("admin password")


def manager_links_password():
    """The extra password for the Manager Private Links page ('Manager Links
    Password' row on the Site Passwords tab of the PRIVATE control sheet, like
    the Admin Password row). Empty if the row is missing: the page then stays
    locked for everyone, so board members can never see the links by accident."""
    return _password("manager links password")


def commissioner_code():
    """The secret in the 'Commissioner Link Code' row of Site Settings. The
    commissioner page is /manager/c/<code>. Too short (under 4 characters) or
    missing = the page is switched off, so it can never be guessed."""
    code = _password("commissioner link code")
    return code if len(code) >= 4 and re.fullmatch(r"[A-Za-z0-9_-]+", code) else ""


def photo_reader_key():
    """The 'Anthropic API Key' row on the Site Settings tab of the private
    control sheet. Empty = the photo reader is switched off (button hidden)."""
    return _password("anthropic api key")


def divisions_password():
    """RETIRED: Member Division Assignments used to need this second password
    ('Divisions Password' row on the control sheet). The page is now open to
    any signed-in board member and nothing checks this value any more. Kept
    only so the lock is easy to bring back."""
    return _password("divisions password")


# ----------------------------------------------------------------------------
# Pickup Game Schedule — live "next game" preview for the homepage middle card
# and the /pickup preview page.
# ----------------------------------------------------------------------------
# Reads the PUBLIC pickup-game schedule tab (the same grid the middle homepage
# card links to). Its layout:
#   * A header block, one COLUMN per game: rows labeled Game Date / Start Time /
#     Game Field / RED / WHITE / BLUE / TOTAL.
#   * A player header row: Email | First Name | Last Name | Division | Position |
#     <one column per game date>.
#   * One row per player below that, with an "X" under each game date they
#     signed up for.
# We only ever READ it, and we NEVER return player emails. Cached briefly so it
# feels live without hammering the API, and fails safe to None so the homepage
# card simply falls back to its plain "see the schedule" link.

SCHEDULE_TAB_GID = os.environ.get("SCHEDULE_TAB_GID", "883277822").strip()
SCHEDULE_URL = ("https://docs.google.com/spreadsheets/d/%s/edit?gid=%s#gid=%s"
                % (TEAMS_SHEET_ID, SCHEDULE_TAB_GID, SCHEDULE_TAB_GID))
SIGNUP_DEADLINE_HOUR = 15  # 3:00 PM the day before each game

_schedule_cache = {"data": None, "ts": 0.0}
_SCHEDULE_TTL = 120  # seconds — 2 min so fresh signups show up quickly

# Real Eastern time: automatically switches between EDT (UTC-4) and EST (UTC-5)
# when daylight saving starts/ends, so the 3 PM deadline is always 3 PM on the clock.
import zoneinfo as _zoneinfo
_EASTERN = _zoneinfo.ZoneInfo("America/New_York")


def _schedule_worksheet():
    """The public pickup-game schedule tab. Prefer the known gid; fall back to
    whichever tab carries the player header (First/Last/Division/Position)."""
    sh = _open_teams_spreadsheet()
    try:
        if SCHEDULE_TAB_GID.isdigit():
            return sh.get_worksheet_by_id(int(SCHEDULE_TAB_GID))
    except Exception:
        pass
    for ws in sh.worksheets():
        try:
            for r in ws.get_all_values():
                low = [_clean(c).lower() for c in r]
                if "first name" in low and "division" in low and "position" in low:
                    return ws
        except Exception:
            continue
    return sh.get_worksheet(0)


def _month_day(s):
    """(month, day) from a date-ish label like 'Wednesday, July 22, 2026',
    'Wed, July 22' or '7/22/2026'. None if it can't be read."""
    s = _clean(s)
    if not s:
        return None
    m = re.match(r"^(\d{1,2})/(\d{1,2})", s)
    if m:
        return (int(m.group(1)), int(m.group(2)))
    t = s.split(",", 1)[1] if "," in s else s   # drop a leading weekday word
    t = t.replace(",", "").strip()
    for fmt in ("%B %d %Y", "%b %d %Y", "%B %d", "%b %d"):
        try:
            d = datetime.datetime.strptime(t, fmt)
            return (d.month, d.day)
        except ValueError:
            continue
    return None


def _clean_time(text):
    """A start time in one standard form ('9:00 AM'), whatever way it was typed
    ('9am', '9:00 am', '10:30AM', '9:00:00 AM'). '' when it is not a time, so a
    typo is never shown to the public as a game time."""
    t = _clean(text).upper().replace(".", "")
    # Google Sheets turns "10:30 AM" typed into a cell into a real clock time, and
    # may hand it back as 24-hour "10:30:00" (no AM/PM). Accept that too: 13:30 is
    # 1:30 PM, and a bare 9:00 / 10:30 is read as morning.
    m24 = re.match(r"^(\d{1,2}):(\d{2})(?::\d{2})?$", t)
    if m24:
        h24, mi = int(m24.group(1)), int(m24.group(2))
        if not (0 <= h24 <= 23 and 0 <= mi <= 59):
            return ""
        return "%d:%02d %s" % (h24 % 12 or 12, mi, "AM" if h24 < 12 else "PM")
    m = re.match(r"^(\d{1,2})(?::(\d{2}))?(?::\d{2})?\s*([AP])M?$", t)
    if not m:
        return ""
    hour, minute = int(m.group(1)), int(m.group(2) or 0)
    if not (1 <= hour <= 12 and 0 <= minute <= 59):
        return ""
    return "%d:%02d %sM" % (hour, minute, m.group(3))


def _pickup_schedule_value(labels, date_str=None, fallback_first=True):
    """One value from the LIVE pickup schedule's header block (the rows above the
    player list: Game Date / Start Time / Game Field), for the game on date_str.
    `labels` are the lower-case row labels to look for. With no date match this
    returns the earliest game's value when fallback_first is set, else ''.
    Returns '' on any problem — callers keep what was published."""
    try:
        rows = _schedule_worksheet().get_all_values()
    except Exception:
        return ""
    phdr, cols = None, {}
    for i, r in enumerate(rows):
        low = [_clean(c).lower() for c in r]
        if "first name" in low and "last name" in low and "division" in low:
            phdr = i
            cols = {n: ci for ci, n in enumerate(low)}
            break
    if phdr is None:
        return ""
    idxs = [cols[k] for k in
            ("first name", "last name", "division", "position", "preferred positions")
            if k in cols]
    base = max(idxs) if idxs else 0
    header = rows[phdr]
    # The labelled row lives in the header block above the player rows.
    value_row = None
    for r in rows[:phdr]:
        lbl = ""
        for c in r:
            if _clean(c):
                lbl = _clean(c).lower()
                break
        if lbl in labels:
            value_row = r
            break
    if value_row is None:
        return ""
    want = _month_day(date_str) if date_str else None
    first_value = ""
    for ci in range(base + 1, len(header)):
        label = _clean(header[ci])
        if not label:
            continue
        val = _clean(value_row[ci]) if len(value_row) > ci else ""
        if not val:
            continue
        if not first_value:
            first_value = val
        if want and _month_day(label) == want:
            return val
    return first_value if fallback_first else ""


def pickup_game_venue(date_str=None):
    """The 'Game Field' (venue) from the LIVE pickup schedule, matched to
    date_str when given, otherwise the earliest game's venue. Returns '' if it
    can't be determined.

    The Game Day Teams page's location line comes from a published snapshot cell
    that can go stale if a publish doesn't refresh it. The pickup schedule's
    'Game Field' row is the live source of truth, so we prefer it. Fail-safe:
    any problem returns '' and the caller keeps the published value."""
    return _pickup_schedule_value(("game field", "field"), date_str)


def pickup_game_time(date_str):
    """The 'Start Time' for the game on date_str from the LIVE pickup schedule,
    in standard form ('9:00 AM'), or '' if that date is not on the schedule or
    the cell is not a time. Never guesses another day's time."""
    return _clean_time(
        _pickup_schedule_value(("start time",), date_str, fallback_first=False))


def _parse_schedule_date(label, today):
    """Turn a 'Wed, June 24' style label into a real date near `today`. The
    label carries no year, so we pick the year that lands the date closest to
    today (handles a December->January season rollover). Returns a date or None."""
    s = _clean(label)
    if not s:
        return None
    if "," in s:
        s = s.split(",", 1)[1]  # drop the weekday ("Wed, ")
    s = s.strip()
    parsed = None
    for fmt in ("%B %d", "%b %d"):
        try:
            parsed = datetime.datetime.strptime(s, fmt)
            break
        except ValueError:
            continue
    if parsed is None:
        return None
    candidates = []
    for y in (today.year - 1, today.year, today.year + 1):
        try:
            candidates.append(parsed.replace(year=y).date())
        except ValueError:
            pass  # e.g. Feb 29 in a non-leap year
    if not candidates:
        return None
    return min(candidates, key=lambda d: abs((d - today).days))


def _parse_game_date(label, today):
    """Turn a game-date label into a real date. Handles the numeric formats the
    Control Sheet schedule uses (e.g. '9/5/2026', '08/08/2026', '2026-09-05')
    and falls back to the 'Wed, June 24' word style used elsewhere. Returns a
    date or None."""
    s = _clean(label)
    if not s:
        return None
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%m-%d-%Y"):
        try:
            return datetime.datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return _parse_schedule_date(label, today)


def _parse_schedule_grid(rows, ref):
    """Find the next upcoming game and who's signed up, from the raw schedule
    rows. `ref` is 'now' in Eastern time. Returns the next-game dict or None."""
    today = ref.date()

    # 1) Locate the player header row and its key columns.
    phdr = None
    cols = {}
    for i, r in enumerate(rows):
        low = [_clean(c).lower() for c in r]
        if "first name" in low and "last name" in low and "division" in low:
            phdr = i
            cols = {name: ci for ci, name in enumerate(low)}
            break
    if phdr is None:
        return None
    first_i = cols.get("first name")
    last_i = cols.get("last name")
    div_i = cols.get("division")
    pos_i = cols.get("position", cols.get("preferred positions"))
    if first_i is None or last_i is None or div_i is None:
        return None
    base = max(c for c in (first_i, last_i, div_i, pos_i) if c is not None)

    # 2) Date columns: every labeled column past the player fields.
    header = rows[phdr]
    date_cols = []  # (col_index, label, date)
    for ci in range(base + 1, len(header)):
        label = _clean(header[ci])
        if not label:
            continue
        d = _parse_schedule_date(label, today)
        if d is not None:
            date_cols.append((ci, label, d))
    if not date_cols:
        return None

    # 3) Next game = the first game still ahead of us. A game stays "next" until
    #    NOON Eastern on its own game day (the same cutoff the Game Day roster
    #    button uses). After noon on game day it's treated as finished, so the
    #    page rolls forward to the next game and counts down to that deadline.
    def _still_upcoming(d):
        if d > today:
            return True
        return d == today and ref.hour < 12
    upcoming = [dc for dc in date_cols if _still_upcoming(dc[2])]
    if not upcoming:
        return None
    gc, glabel, gdate = upcoming[0]

    # 4) Start time / field for that column, from the top header block.
    def block_row(*keys):
        for r in rows[:phdr]:
            lbl = ""
            for c in r:
                if _clean(c):
                    lbl = _clean(c).lower()
                    break
            if lbl in keys:
                return r
        return None
    time_row = block_row("start time")
    field_row = block_row("game field", "field")
    game_time = _clean(time_row[gc]) if time_row and len(time_row) > gc else ""
    game_field = _clean(field_row[gc]) if field_row and len(field_row) > gc else ""

    # 5) Everyone with an "X" in that column, grouped by division.
    buckets = {"RED": [], "WHITE": [], "BLUE": []}
    total = 0
    for r in rows[phdr + 1:]:
        if len(r) <= gc or not _clean(r[gc]):
            continue  # blank cell = not signed up for this game
        if _clean(r[gc]).lower() == "league":
            continue  # greyed "League" label: in a league game that day, NOT signed up for pickup
        first = _clean(r[first_i]) if len(r) > first_i else ""
        last = _clean(r[last_i]) if len(r) > last_i else ""
        name = (first + " " + last).strip()
        if not name:
            continue
        div = _norm_div(r[div_i]) if len(r) > div_i else ""
        pos = _clean(r[pos_i]) if pos_i is not None and len(r) > pos_i else ""
        total += 1
        if div in buckets:
            buckets[div].append({"name": name, "slug": _slug(name), "first": first,
                                 "last": last, "pos": pos})
    for d in buckets:
        buckets[d].sort(key=lambda e: (e["last"].lower(), e["first"].lower()))

    counts = {"RED": len(buckets["RED"]), "WHITE": len(buckets["WHITE"]),
              "BLUE": len(buckets["BLUE"]), "TOTAL": total}

    # 6) Signup deadline: 3:00 PM Eastern the day BEFORE the game.
    deadline = (datetime.datetime(gdate.year, gdate.month, gdate.day,
                                  SIGNUP_DEADLINE_HOUR, 0, 0, tzinfo=_EASTERN)
                - datetime.timedelta(days=1))

    return {
        "date_label": glabel,
        "weekday": gdate.strftime("%A"),
        "date_human": gdate.strftime("%B ") + str(gdate.day),
        "date_iso": gdate.isoformat(),
        "time": game_time,
        "field": game_field,
        "deadline_iso": deadline.isoformat(),
        "deadline_human": (deadline.strftime("%A, %B ") + str(deadline.day)
                           + " at 3:00 PM"),
        "deadline_passed": ref >= deadline,
        "counts": counts,
        "players": buckets,
        "schedule_url": SCHEDULE_URL,
    }


def pickup_next_game():
    """Next upcoming pickup game with its live signups, or None. Shaped for both
    the homepage middle card and the /pickup preview page:
        {date_label, weekday, date_human, date_iso, time, field,
         deadline_iso, deadline_human, deadline_passed,
         counts: {RED, WHITE, BLUE, TOTAL},
         players: {RED:[{name,first,last,pos}], WHITE:[...], BLUE:[...]},
         schedule_url}
    Cached briefly; last good value kept on a hiccup."""
    now = time.time()
    with _lock:
        c = _schedule_cache
        if c["data"] is not None and now - c["ts"] < _SCHEDULE_TTL:
            return c["data"]
    try:
        data = None
        if teams_is_configured():
            ws = _schedule_worksheet()
            rows = ws.get_all_values()
            data = _parse_schedule_grid(rows, datetime.datetime.now(tz=_EASTERN))
        with _lock:
            _schedule_cache["data"] = data
            _schedule_cache["ts"] = now
        return data
    except Exception:
        return _schedule_cache["data"]


# ----------------------------------------------------------------------------
# Blackboard posts (homepage "Blackboard" section)
# ----------------------------------------------------------------------------
# Lives on a "Blackboard" tab in the same JSSA Website Content sheet, auto-created
# if missing. Each row is one post. Edit the sheet -> the homepage updates; no
# code change or redeploy. With no posts switched on, the homepage simply leaves
# the Blackboard section out.

BLACKBOARD_TAB = "Blackboard"
BB_HEADERS = ["id", "when", "title", "body", "image",
              "link_url", "link_text", "sign", "side", "active", "order"]

_bb_cache = {"data": None, "ts": 0.0}

# The pickup-games sign-up card used to be built into the homepage. It is now an
# ordinary Blackboard post so the board can switch it off for the off-season and
# back on later. The first time the site reads the Blackboard tab and finds no
# row with this id, it adds this one (switched on, at the bottom of the list).
# After that the sheet row is the only copy: edits and on/off happen in /admin.
PICKUP_POST_ID = "pickup-games"
PICKUP_POST = {
    "id": PICKUP_POST_ID,
    "when": "Pickup Games · Mon · Wed · Fri",
    "title": "Sign up for the legendary pickup games",
    "body": ("Sign up for the JSSA's Monday, Wednesday, and Friday pickup games. "
             "The deadline is 3 PM the day before each game day."),
    "image": "/static/pickup-games-signup.jpg",
    "link_url": ("https://script.google.com/macros/s/AKfycbzLLz9E-qjJwXbgAkaGjhH0PT_"
                 "3oa13uzrl9T5dT1omGCL6Ocw1lYELg8xFBM7zuapN7g/exec"),
    "link_text": "Sign up now",
    "sign": "",
    "side": "right",
    "active": "TRUE",
    "order": 0,
}


def _bb_with_pickup_post(ws, records):
    """Make sure the pickup-games post has a row; returns the records with it.
    If the row can't be written right now the post is still returned, so the
    homepage keeps showing it, and the next read tries again."""
    if any(str(r.get("id")).strip() == PICKUP_POST_ID for r in records):
        return records
    try:
        ws.append_row([PICKUP_POST[h] for h in BB_HEADERS],
                      value_input_option="USER_ENTERED")
    except Exception:
        pass
    return list(records) + [dict(PICKUP_POST)]


_DRIVE_RE = re.compile(r"(?:/d/|[?&]id=)([A-Za-z0-9_-]{25,})")


def _to_int(v):
    try:
        return int(str(v).strip() or 0)
    except Exception:
        return 0


def _img_url(s):
    """Normalize a sheet image value into something an <img> can load.
    Accepts a Google Drive share link, a bare Drive file id, a /static path,
    or any full http(s) URL. Returns '' for blank."""
    s = (s or "").strip()
    if not s:
        return ""
    if s.startswith("/"):
        return s
    low = s.lower()
    if ("drive.google" in low) or ("docs.google" in low):
        m = _DRIVE_RE.search(s)
        if m:
            return "https://lh3.googleusercontent.com/d/%s=w1000" % m.group(1)
        return s
    if low.startswith("http"):
        return s
    if re.fullmatch(r"[A-Za-z0-9_-]{25,}", s):
        return "https://lh3.googleusercontent.com/d/%s=w1000" % s
    return s


def _bb_worksheet():
    import gspread
    from google.oauth2.service_account import Credentials

    info = json.loads(_SA_JSON)
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    creds = Credentials.from_service_account_info(info, scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(SHEET_ID)
    try:
        ws = sh.worksheet(BLACKBOARD_TAB)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=BLACKBOARD_TAB, rows=100, cols=len(BB_HEADERS))
        ws.update([BB_HEADERS], "A1")
    return ws


def blackboard_posts():
    """Active Blackboard posts, newest first (highest 'order' column first).
    New posts auto-receive the highest order number, so they appear at the top.
    Cached for _CACHE_TTL seconds; last good value kept on error."""
    now = time.time()
    with _lock:
        if _bb_cache["data"] is not None and now - _bb_cache["ts"] < _CACHE_TTL:
            return _bb_cache["data"]

    try:
        posts = []
        if is_configured():
            ws = _bb_worksheet()
            rows = ws.get_all_records(expected_headers=BB_HEADERS)
            rows = _bb_with_pickup_post(ws, rows)
            seen_pickup = False
            for r in rows:
                if str(r.get("id")).strip() == PICKUP_POST_ID:
                    # Only the first row counts (the one the admin switch flips).
                    if seen_pickup:
                        continue
                    seen_pickup = True
                if not _is_true(r.get("active")):
                    continue
                title = str(r.get("title") or "").strip()
                body = str(r.get("body") or "").strip()
                if not (title or body):
                    continue
                posts.append({
                    "when": str(r.get("when") or "").strip(),
                    "title": title,
                    "body": body,
                    "image": _img_url(str(r.get("image") or "")),
                    "link_url": str(r.get("link_url") or "").strip(),
                    "link_text": str(r.get("link_text") or "").strip(),
                    "sign": str(r.get("sign") or "").strip(),
                    "side": (str(r.get("side") or "").strip().lower() or "left"),
                    "order": _to_int(r.get("order")),
                })
            posts.sort(key=lambda p: p["order"], reverse=True)
        with _lock:
            _bb_cache["data"] = posts
            _bb_cache["ts"] = now
        return posts
    except Exception:
        return _bb_cache["data"] or []


# ----------------------------------------------------------------------------
# Blackboard admin (manage posts from inside the site's /admin area)
# ----------------------------------------------------------------------------
def _bb_invalidate():
    with _lock:
        _bb_cache["ts"] = 0.0


def list_bb_posts():
    """All Blackboard posts (active and inactive), ordered. For the admin list."""
    if not is_configured():
        return []
    ws = _bb_worksheet()
    records = ws.get_all_records(expected_headers=BB_HEADERS)
    records = _bb_with_pickup_post(ws, records)
    out = [{k: rec.get(k, "") for k in BB_HEADERS} for rec in records]
    # Same order the homepage uses: highest 'order' number at the top.
    out.sort(key=lambda r: _to_int(r.get("order")), reverse=True)
    return out


def move_bb_post(post_id, direction):
    """Move a post one place up or down the list (direction "up" or "down").
    The posts are then renumbered top to bottom so no two share a number;
    only rows whose number actually changes are written. Returns True if the
    post moved."""
    ws = _bb_worksheet()
    records = ws.get_all_records(expected_headers=BB_HEADERS)
    # (sheet row number, record), in the order the homepage shows them.
    rows = sorted(((i + 2, rec) for i, rec in enumerate(records)),
                  key=lambda x: _to_int(x[1].get("order")), reverse=True)
    pos = next((n for n, (_, rec) in enumerate(rows)
                if str(rec.get("id")) == str(post_id)), None)
    if pos is None:
        return False
    swap = pos - 1 if direction == "up" else pos + 1
    if swap < 0 or swap >= len(rows):
        return False
    rows[pos], rows[swap] = rows[swap], rows[pos]
    col = BB_HEADERS.index("order") + 1
    for n, (rownum, rec) in enumerate(rows):
        new_order = len(rows) - n
        if str(rec.get("order")).strip() != str(new_order):
            ws.update_cell(rownum, col, new_order)
    _bb_invalidate()
    return True


def _bb_next_order(records):
    mx = 0
    for r in records:
        mx = max(mx, _to_int(r.get("order")))
    return mx + 1


def _bb_clean_side(v):
    s = (v or "").strip().lower()
    return "right" if s == "right" else "left"


def add_bb_post(fields):
    ws = _bb_worksheet()
    records = ws.get_all_records(expected_headers=BB_HEADERS)
    order = fields.get("order")
    order = _to_int(order) if str(order or "").strip() else _bb_next_order(records)
    row = [
        uuid.uuid4().hex[:8],
        (fields.get("when") or "").strip(),
        (fields.get("title") or "").strip(),
        (fields.get("body") or "").strip(),
        (fields.get("image") or "").strip(),
        (fields.get("link_url") or "").strip(),
        (fields.get("link_text") or "").strip(),
        (fields.get("sign") or "").strip(),
        _bb_clean_side(fields.get("side")),
        "TRUE",
        order,
    ]
    ws.append_row(row, value_input_option="USER_ENTERED")
    _bb_invalidate()


def update_bb_post(post_id, fields):
    ws = _bb_worksheet()
    records = ws.get_all_records(expected_headers=BB_HEADERS)
    for i, rec in enumerate(records):
        if str(rec.get("id")) == str(post_id):
            rownum = i + 2
            new_vals = {
                "when": (fields.get("when") or "").strip(),
                "title": (fields.get("title") or "").strip(),
                "body": (fields.get("body") or "").strip(),
                "image": (fields.get("image") or "").strip(),
                "link_url": (fields.get("link_url") or "").strip(),
                "link_text": (fields.get("link_text") or "").strip(),
                "sign": (fields.get("sign") or "").strip(),
                "side": _bb_clean_side(fields.get("side")),
            }
            if str(fields.get("order") or "").strip():
                new_vals["order"] = _to_int(fields.get("order"))
            for key, val in new_vals.items():
                ws.update_cell(rownum, BB_HEADERS.index(key) + 1, val)
            break
    _bb_invalidate()


def set_bb_active(post_id, active):
    ws = _bb_worksheet()
    records = ws.get_all_records(expected_headers=BB_HEADERS)
    col = BB_HEADERS.index("active") + 1
    for i, rec in enumerate(records):
        if str(rec.get("id")) == str(post_id):
            ws.update_cell(i + 2, col, "TRUE" if active else "FALSE")
            break
    _bb_invalidate()


def delete_bb_post(post_id):
    if str(post_id) == PICKUP_POST_ID:
        # Deleting it would only make the site add it back, switched on.
        # It gets turned off instead.
        return set_bb_active(post_id, False)
    ws = _bb_worksheet()
    records = ws.get_all_records(expected_headers=BB_HEADERS)
    for i, rec in enumerate(records):
        if str(rec.get("id")) == str(post_id):
            ws.delete_rows(i + 2)
            break
    _bb_invalidate()


# ----------------------------------------------------------------------------
# Highlights photos — read the Google Form's upload folder via the service acct
# ----------------------------------------------------------------------------
# The form drops uploaded photos into a Drive folder. Share that folder (Viewer)
# with the service account, then set PHOTOS_FOLDER_ID. We list the newest images
# and serve their bytes through the app (the files stay private to Drive).

# The public "game photos" album the upload form feeds into. Normally supplied
# by the PHOTOS_FOLDER_ID env var, but we fall back to the known album folder so
# Highlights work even where that var isn't set (e.g. no Render access). This is
# the same public album the homepage "See all photos" button links to — not a
# secret. To switch albums, change this id (or set the env var, which wins).
_DEFAULT_PHOTOS_FOLDER_ID = "1bxCZ2BXHqZzNYS92CChaQEsQQY5unV0WvNQsdFpraDKOX_GdY4crTg1lpAcuHtEb5xxKGApZ"
PHOTOS_FOLDER_ID = (os.environ.get("PHOTOS_FOLDER_ID", "").strip()
                    or _DEFAULT_PHOTOS_FOLDER_ID)
_DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
_PHOTOS_TTL = 300
_photos_cache = {"ids": None, "ts": 0.0}
# id -> {"mime": ..., "thumb": ...}, refreshed whenever we re-list the folder.
_photos_meta = {}

# Image types every browser can render directly. Anything else (notably the
# HEIC/HEIF that iPhones produce by default) is served via Drive's auto-made
# JPEG thumbnail instead, so those photos still show up on the site.
_WEB_IMAGE_MIMES = {"image/jpeg", "image/jpg", "image/png",
                    "image/gif", "image/webp", "image/bmp"}


def photos_configured():
    return bool(PHOTOS_FOLDER_ID and _SA_JSON)


def _drive_creds():
    from google.oauth2.service_account import Credentials
    from google.auth.transport.requests import Request
    info = json.loads(_SA_JSON)
    creds = Credentials.from_service_account_info(info, scopes=_DRIVE_SCOPES)
    creds.refresh(Request())
    return creds


def _photo_parent_ids(creds):
    """The upload folder plus its immediate subfolders.

    Google Forms file-upload questions don't drop photos straight into the
    responses folder — they nest them inside a per-question SUBFOLDER. So we
    search the configured folder AND one level of subfolders, which catches the
    uploads no matter which layout the form ends up using.
    """
    parents = [PHOTOS_FOLDER_ID]
    try:
        import requests
        params = {
            "q": ("'%s' in parents and "
                  "mimeType = 'application/vnd.google-apps.folder' and "
                  "trashed = false") % PHOTOS_FOLDER_ID,
            "pageSize": 50,
            "fields": "files(id)",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }
        r = requests.get("https://www.googleapis.com/drive/v3/files",
                         params=params,
                         headers={"Authorization": "Bearer " + creds.token},
                         timeout=12)
        if r.status_code == 200:
            parents += [f["id"] for f in r.json().get("files", [])]
    except Exception:
        pass
    return parents


def highlight_photo_ids(limit=12):
    """Drive file ids of the newest images in the upload folder, newest first.
    Cached; last good value kept on error."""
    now = time.time()
    with _lock:
        if _photos_cache["ids"] is not None and now - _photos_cache["ts"] < _PHOTOS_TTL:
            return _photos_cache["ids"]
    try:
        ids = []
        meta = {}
        if photos_configured():
            import requests
            creds = _drive_creds()
            parents = _photo_parent_ids(creds)
            clause = " or ".join("'%s' in parents" % p for p in parents)
            params = {
                "q": ("(%s) and mimeType contains 'image/' "
                      "and trashed = false") % clause,
                "orderBy": "createdTime desc",
                "pageSize": limit,
                "fields": "files(id,mimeType,thumbnailLink)",
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            }
            r = requests.get("https://www.googleapis.com/drive/v3/files",
                             params=params,
                             headers={"Authorization": "Bearer " + creds.token},
                             timeout=12)
            if r.status_code == 200:
                files = r.json().get("files", [])
                ids = [f["id"] for f in files]
                meta = {f["id"]: {"mime": (f.get("mimeType") or "").lower(),
                                  "thumb": f.get("thumbnailLink") or ""}
                        for f in files}
        with _lock:
            _photos_cache["ids"] = ids
            _photos_cache["ts"] = now
            _photos_meta.clear()
            _photos_meta.update(meta)
        return ids
    except Exception:
        return _photos_cache["ids"] or []


def fetch_photo_bytes(file_id):
    """Return (bytes, content_type) for one image id, or (None, None).
    Only serves ids that are currently in the highlights set (safety).

    JPEG/PNG/etc. stream straight from Drive (unchanged). HEIC/HEIF and other
    formats browsers can't display are served as Drive's JPEG thumbnail so the
    photo still renders instead of showing as a broken image.
    """
    if not photos_configured():
        return None, None
    if file_id not in highlight_photo_ids():
        return None, None
    info = _photos_meta.get(file_id, {})
    mime = info.get("mime", "")
    thumb = info.get("thumb", "")
    try:
        import requests
        creds = _drive_creds()
        if mime and mime not in _WEB_IMAGE_MIMES and thumb:
            # Ask Drive for a large version of its generated JPEG thumbnail.
            big = re.sub(r"=s\d+(-c)?$", "=s1600", thumb)
            t = requests.get(big,
                             headers={"Authorization": "Bearer " + creds.token},
                             timeout=20)
            if t.status_code == 200 and t.content:
                return t.content, t.headers.get("Content-Type", "image/jpeg")
            # Thumbnail unavailable — fall through to the raw bytes below.
        r = requests.get("https://www.googleapis.com/drive/v3/files/%s" % file_id,
                         params={"alt": "media", "supportsAllDrives": "true"},
                         headers={"Authorization": "Bearer " + creds.token},
                         timeout=20)
        if r.status_code != 200:
            return None, None
        return r.content, r.headers.get("Content-Type", "image/jpeg")
    except Exception:
        return None, None


def highlights_debug():
    """Non-sensitive snapshot of what the service account sees in the upload
    folder, for troubleshooting. Deliberately omits file/folder ids, names and
    keys — just enough (counts, file types, dates) to spot the problem."""
    out = {"configured": photos_configured(),
           "has_folder_id": bool(PHOTOS_FOLDER_ID),
           "has_service_account": bool(_SA_JSON),
           "parent_folders": 0, "images_found": 0, "files": []}
    if not photos_configured():
        return out
    try:
        import requests
        creds = _drive_creds()
        parents = _photo_parent_ids(creds)
        out["parent_folders"] = len(parents)
        clause = " or ".join("'%s' in parents" % p for p in parents)
        params = {
            "q": ("(%s) and mimeType contains 'image/' "
                  "and trashed = false") % clause,
            "orderBy": "createdTime desc",
            "pageSize": 25,
            "fields": "files(name,mimeType,createdTime)",
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }
        r = requests.get("https://www.googleapis.com/drive/v3/files",
                         params=params,
                         headers={"Authorization": "Bearer " + creds.token},
                         timeout=12)
        out["api_status"] = r.status_code
        if r.status_code == 200:
            files = r.json().get("files", [])
            out["images_found"] = len(files)
            out["files"] = [
                {"ext": (f.get("name") or "").rsplit(".", 1)[-1].lower()[:8],
                 "type": f.get("mimeType"),
                 "created": f.get("createdTime")}
                for f in files
            ]
        else:
            out["api_body"] = r.text[:300]
    except Exception as e:
        out["error"] = type(e).__name__
    return out


# ----------------------------------------------------------------------------
# In Memoriam + Hall of Fame — admin-managed entries appended to those pages
# ----------------------------------------------------------------------------
# Each lives on its own tab in the same JSSA Website Content sheet, auto-created
# if missing, and older tabs grow any newly added column on their own (see
# _ensure_headers). Hall of Fame entries render in addition to the ones built
# into that page. In Memoriam merges instead: an entry whose name matches a man
# already on the page fills in his photo, date or tribute rather than listing
# him twice (see memoriam_years in app.py). Same graceful-fallback behavior as
# the Blackboard: if the sheet/API hiccups, the pages still show their built-ins.

MEMORIAM_TAB = "InMemoriam"
MEM_HEADERS = ["id", "name", "when", "image", "order", "active", "tribute"]
HOF_TAB = "HallOfFame"
HOF_HEADERS = ["id", "year", "name", "body", "image", "order", "active"]

_mem_cache = {"data": None, "ts": 0.0}
_hof_cache = {"data": None, "ts": 0.0}


def _simple_worksheet(tab, headers):
    import gspread
    sh = _open_content_spreadsheet()
    try:
        ws = sh.worksheet(tab)
        _ensure_headers(ws, headers)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=tab, rows=200, cols=len(headers))
        ws.update([headers], "A1")
    return ws


def _next_order(records):
    mx = 0
    for r in records:
        mx = max(mx, _to_int(r.get("order")))
    return mx + 1


def _paras(body):
    body = (body or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not body:
        return []
    return [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]


# ---- In Memoriam ----------------------------------------------------------
def _mem_invalidate():
    with _lock:
        _mem_cache["ts"] = 0.0


def in_memoriam_entries():
    """Active admin-added In Memoriam entries, ordered. Public page."""
    now = time.time()
    with _lock:
        if _mem_cache["data"] is not None and now - _mem_cache["ts"] < _CACHE_TTL:
            return _mem_cache["data"]
    try:
        out = []
        if is_configured():
            ws = _simple_worksheet(MEMORIAM_TAB, MEM_HEADERS)
            for r in ws.get_all_records(expected_headers=MEM_HEADERS):
                if not _is_true(r.get("active")):
                    continue
                name = str(r.get("name") or "").strip()
                if not name:
                    continue
                out.append({
                    "name": name,
                    "when": str(r.get("when") or "").strip(),
                    "image": _img_url(str(r.get("image") or "")),
                    "tribute": str(r.get("tribute") or "").strip(),
                    "order": _to_int(r.get("order")),
                })
            out.sort(key=lambda e: e["order"])
        with _lock:
            _mem_cache["data"] = out
            _mem_cache["ts"] = now
        return out
    except Exception:
        return _mem_cache["data"] or []


def list_mem_entries():
    if not is_configured():
        return []
    ws = _simple_worksheet(MEMORIAM_TAB, MEM_HEADERS)
    out = [{k: rec.get(k, "") for k in MEM_HEADERS}
           for rec in ws.get_all_records(expected_headers=MEM_HEADERS)]
    out.sort(key=lambda r: _to_int(r.get("order")))
    return out


def add_mem_entry(fields):
    ws = _simple_worksheet(MEMORIAM_TAB, MEM_HEADERS)
    records = ws.get_all_records(expected_headers=MEM_HEADERS)
    order = fields.get("order")
    order = _to_int(order) if str(order or "").strip() else _next_order(records)
    row = {
        "id": uuid.uuid4().hex[:8],
        "name": (fields.get("name") or "").strip(),
        "when": (fields.get("when") or "").strip(),
        "image": (fields.get("image") or "").strip(),
        "order": order,
        "active": "TRUE",
        "tribute": (fields.get("tribute") or "").strip(),
    }
    ws.append_row([row[h] for h in MEM_HEADERS],
                  value_input_option="USER_ENTERED")
    _mem_invalidate()


def update_mem_entry(entry_id, fields):
    ws = _simple_worksheet(MEMORIAM_TAB, MEM_HEADERS)
    for i, rec in enumerate(ws.get_all_records(expected_headers=MEM_HEADERS)):
        if str(rec.get("id")) == str(entry_id):
            vals = {
                "name": (fields.get("name") or "").strip(),
                "when": (fields.get("when") or "").strip(),
                "image": (fields.get("image") or "").strip(),
                "tribute": (fields.get("tribute") or "").strip(),
            }
            if str(fields.get("order") or "").strip():
                vals["order"] = _to_int(fields.get("order"))
            for k, v in vals.items():
                ws.update_cell(i + 2, MEM_HEADERS.index(k) + 1, v)
            break
    _mem_invalidate()


def set_mem_active(entry_id, active):
    ws = _simple_worksheet(MEMORIAM_TAB, MEM_HEADERS)
    col = MEM_HEADERS.index("active") + 1
    for i, rec in enumerate(ws.get_all_records(expected_headers=MEM_HEADERS)):
        if str(rec.get("id")) == str(entry_id):
            ws.update_cell(i + 2, col, "TRUE" if active else "FALSE")
            break
    _mem_invalidate()


def delete_mem_entry(entry_id):
    ws = _simple_worksheet(MEMORIAM_TAB, MEM_HEADERS)
    for i, rec in enumerate(ws.get_all_records(expected_headers=MEM_HEADERS)):
        if str(rec.get("id")) == str(entry_id):
            ws.delete_rows(i + 2)
            break
    _mem_invalidate()


# ---- Hall of Fame ---------------------------------------------------------
def _hof_invalidate():
    with _lock:
        _hof_cache["ts"] = 0.0


def hof_entries():
    """Active admin-added Hall of Fame inductees, ordered. Public page."""
    now = time.time()
    with _lock:
        if _hof_cache["data"] is not None and now - _hof_cache["ts"] < _CACHE_TTL:
            return _hof_cache["data"]
    try:
        out = []
        if is_configured():
            ws = _simple_worksheet(HOF_TAB, HOF_HEADERS)
            for r in ws.get_all_records(expected_headers=HOF_HEADERS):
                if not _is_true(r.get("active")):
                    continue
                name = str(r.get("name") or "").strip()
                if not name:
                    continue
                out.append({
                    "year": str(r.get("year") or "").strip(),
                    "name": name,
                    "body_paras": _paras(str(r.get("body") or "")),
                    "image": _img_url(str(r.get("image") or "")),
                    "order": _to_int(r.get("order")),
                })
            out.sort(key=lambda e: e["order"])
        with _lock:
            _hof_cache["data"] = out
            _hof_cache["ts"] = now
        return out
    except Exception:
        return _hof_cache["data"] or []


def list_hof_entries():
    if not is_configured():
        return []
    ws = _simple_worksheet(HOF_TAB, HOF_HEADERS)
    out = [{k: rec.get(k, "") for k in HOF_HEADERS}
           for rec in ws.get_all_records(expected_headers=HOF_HEADERS)]
    out.sort(key=lambda r: _to_int(r.get("order")))
    return out


def add_hof_entry(fields):
    ws = _simple_worksheet(HOF_TAB, HOF_HEADERS)
    records = ws.get_all_records(expected_headers=HOF_HEADERS)
    order = fields.get("order")
    order = _to_int(order) if str(order or "").strip() else _next_order(records)
    ws.append_row([
        uuid.uuid4().hex[:8],
        (fields.get("year") or "").strip(),
        (fields.get("name") or "").strip(),
        (fields.get("body") or "").strip(),
        (fields.get("image") or "").strip(),
        order, "TRUE",
    ], value_input_option="USER_ENTERED")
    _hof_invalidate()


def update_hof_entry(entry_id, fields):
    ws = _simple_worksheet(HOF_TAB, HOF_HEADERS)
    for i, rec in enumerate(ws.get_all_records(expected_headers=HOF_HEADERS)):
        if str(rec.get("id")) == str(entry_id):
            vals = {
                "year": (fields.get("year") or "").strip(),
                "name": (fields.get("name") or "").strip(),
                "body": (fields.get("body") or "").strip(),
                "image": (fields.get("image") or "").strip(),
            }
            if str(fields.get("order") or "").strip():
                vals["order"] = _to_int(fields.get("order"))
            for k, v in vals.items():
                ws.update_cell(i + 2, HOF_HEADERS.index(k) + 1, v)
            break
    _hof_invalidate()


def set_hof_active(entry_id, active):
    ws = _simple_worksheet(HOF_TAB, HOF_HEADERS)
    col = HOF_HEADERS.index("active") + 1
    for i, rec in enumerate(ws.get_all_records(expected_headers=HOF_HEADERS)):
        if str(rec.get("id")) == str(entry_id):
            ws.update_cell(i + 2, col, "TRUE" if active else "FALSE")
            break
    _hof_invalidate()


def delete_hof_entry(entry_id):
    ws = _simple_worksheet(HOF_TAB, HOF_HEADERS)
    for i, rec in enumerate(ws.get_all_records(expected_headers=HOF_HEADERS)):
        if str(rec.get("id")) == str(entry_id):
            ws.delete_rows(i + 2)
            break
    _hof_invalidate()


# ----------------------------------------------------------------------------
# Champions — the permanent record of fall and winter season champions
# ----------------------------------------------------------------------------
# Lives on its own "Champions" tab (auto-created) in the content sheet. The
# public page is /champions. Entries are admin-managed at /admin/champions.
# app.py merges these with a small built-in list so the page never looks empty.

CHAMPS_TAB = "Champions"
CHAMP_HEADERS = ["id", "season", "year", "division", "team", "title", "record",
                 "manager", "players", "image", "note", "order", "active"]
_champ_cache = {"data": None, "ts": 0.0}


def _champ_invalidate():
    with _lock:
        _champ_cache["ts"] = 0.0


def champion_entries():
    """Active champions for the public page (raw rows; app.py groups them)."""
    now = time.time()
    with _lock:
        if _champ_cache["data"] is not None and now - _champ_cache["ts"] < _CACHE_TTL:
            return _champ_cache["data"]
    try:
        out = []
        if is_configured():
            ws = _simple_worksheet(CHAMPS_TAB, CHAMP_HEADERS)
            for r in ws.get_all_records(expected_headers=CHAMP_HEADERS):
                if not _is_true(r.get("active")):
                    continue
                team = str(r.get("team") or "").strip()
                if not team:
                    continue
                out.append({
                    "season": str(r.get("season") or "").strip(),
                    "year": str(r.get("year") or "").strip(),
                    "division": str(r.get("division") or "").strip().upper(),
                    "team": team,
                    "title": str(r.get("title") or "").strip(),
                    "record": str(r.get("record") or "").strip(),
                    "manager": str(r.get("manager") or "").strip(),
                    "players": str(r.get("players") or "").replace("\r", "").strip(),
                    "image": _img_url(str(r.get("image") or "")),
                    "note": str(r.get("note") or "").strip(),
                })
        with _lock:
            _champ_cache["data"] = out
            _champ_cache["ts"] = now
        return out
    except Exception:
        return _champ_cache["data"] or []


def list_champion_entries():
    if not is_configured():
        return []
    ws = _simple_worksheet(CHAMPS_TAB, CHAMP_HEADERS)
    out = [{k: rec.get(k, "") for k in CHAMP_HEADERS}
           for rec in ws.get_all_records(expected_headers=CHAMP_HEADERS)]
    out.sort(key=lambda r: _to_int(r.get("order")))
    return out


_CHAMP_FIELDS = ["season", "year", "division", "team", "title", "record",
                 "manager", "players", "image", "note"]


def add_champion_entry(fields):
    ws = _simple_worksheet(CHAMPS_TAB, CHAMP_HEADERS)
    records = ws.get_all_records(expected_headers=CHAMP_HEADERS)
    row = {k: (fields.get(k) or "").strip() for k in _CHAMP_FIELDS}
    ws.append_row([uuid.uuid4().hex[:8]] + [row[k] for k in _CHAMP_FIELDS]
                  + [_next_order(records), "TRUE"],
                  value_input_option="USER_ENTERED")
    _champ_invalidate()


def update_champion_entry(entry_id, fields):
    ws = _simple_worksheet(CHAMPS_TAB, CHAMP_HEADERS)
    for i, rec in enumerate(ws.get_all_records(expected_headers=CHAMP_HEADERS)):
        if str(rec.get("id")) == str(entry_id):
            for k in _CHAMP_FIELDS:
                ws.update_cell(i + 2, CHAMP_HEADERS.index(k) + 1,
                               (fields.get(k) or "").strip())
            break
    _champ_invalidate()


def set_champion_active(entry_id, active):
    ws = _simple_worksheet(CHAMPS_TAB, CHAMP_HEADERS)
    col = CHAMP_HEADERS.index("active") + 1
    for i, rec in enumerate(ws.get_all_records(expected_headers=CHAMP_HEADERS)):
        if str(rec.get("id")) == str(entry_id):
            ws.update_cell(i + 2, col, "TRUE" if active else "FALSE")
            break
    _champ_invalidate()


def delete_champion_entry(entry_id):
    ws = _simple_worksheet(CHAMPS_TAB, CHAMP_HEADERS)
    for i, rec in enumerate(ws.get_all_records(expected_headers=CHAMP_HEADERS)):
        if str(rec.get("id")) == str(entry_id):
            ws.delete_rows(i + 2)
            break
    _champ_invalidate()


# ----------------------------------------------------------------------------
# Board of Directors — admin-managed, seeded with the current board
# ----------------------------------------------------------------------------
# On first use the tab is auto-created and filled with the 12 members currently
# on the homepage, so the site looks identical on day one. The homepage reads
# this tab; if it's empty or the API hiccups, board_members() returns [] and the
# homepage falls back to its built-in list. Editing/deleting here updates the site.

BOARD_TAB = "BoardMembers"
BOARD_HEADERS = ["id", "name", "role", "division", "order", "active", "email", "team"]
# 'team' is blank for the Board of Directors, or "support" for the Board Support
# Team. 'email' is optional: blank means "use the member directory's address".
_SUPPORT_SEED = [("Dave Nero", "Treasurer"), ("Tom Cosentino", "Website Administrator")]
_board_upgrade_lock = threading.Lock()
_board_cache = {"data": None, "ts": 0.0}

_BOARD_SEED = [
    ("Richie Sewell",  "Commissioner",       ""),
    ("John Cariero",   "Vice Commissioner",  ""),
    ("Steven Klein",   "Executive Director", ""),
    ("Mike Igneri",    "Director",           "red"),
    ("Joe Santos",     "Director",           "red"),
    ("Rick Tuyn",      "Director",           "red"),
    ("Jay Stollman",   "Director",           "white"),
    ("Vic Troiano",    "Director",           "white"),
    ("Dick Wendling",  "Director",           "white"),
    ("Ron Bialosky",   "Director",           "blue"),
    ("Jeff McCrave",   "Director",           "blue"),
    ("Miriam Ruffolo", "Director",           "blue"),
]


def _board_worksheet():
    import gspread
    from google.oauth2.service_account import Credentials
    info = json.loads(_SA_JSON)
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    creds = Credentials.from_service_account_info(info, scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(SHEET_ID)
    try:
        ws = sh.worksheet(BOARD_TAB)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=BOARD_TAB, rows=200, cols=len(BOARD_HEADERS))
        ws.update([BOARD_HEADERS], "A1")
        seed = [[uuid.uuid4().hex[:8], name, role, div, i, "TRUE", "", ""]
                for i, (name, role, div) in enumerate(_BOARD_SEED, start=1)]
        if seed:
            ws.append_rows(seed, value_input_option="USER_ENTERED")
    _add_support_team(ws)
    return ws


def _add_support_team(ws):
    """One time only: add the 'email' and 'team' columns and the first two
    support team members. The new headings are written LAST, so if anything
    fails part way the next visit simply tries again."""
    with _board_upgrade_lock:
        if "team" in ws.row_values(1):
            return
        if ws.col_count < len(BOARD_HEADERS):
            ws.resize(cols=len(BOARD_HEADERS))
        values = ws.get_all_values()[1:]
        have = {r[1].strip().lower() for r in values if len(r) > 1}
        order = max([_to_int(r[4]) for r in values if len(r) > 4] or [0])
        rows = []
        for name, role in _SUPPORT_SEED:
            if name.lower() not in have:
                order += 1
                rows.append([uuid.uuid4().hex[:8], name, role, "", order, "TRUE", "", "support"])
        if rows:
            ws.append_rows(rows, value_input_option="USER_ENTERED")
        ws.update([BOARD_HEADERS], "A1")


def _board_team(v):
    return "support" if str(v or "").strip().lower() == "support" else ""


def _initials(name):
    words = [w for w in re.split(r"\s+", (name or "").strip())
             if re.search(r"[A-Za-z0-9]", w)]
    s = "".join((re.sub(r"[^A-Za-z0-9]", "", w)[:1] for w in words[:2]))
    return (s or (name or "?")[:1]).upper()


def _board_div(v):
    s = (v or "").strip().lower()
    return s if s in ("red", "white", "blue") else ""


def _board_invalidate():
    with _lock:
        _board_cache["ts"] = 0.0


def board_members():
    """Active Board of Directors, ordered. [] if not set up -> homepage falls back."""
    return [m for m in _board_people() if m["team"] != "support"]


def support_members():
    """Active Board Support Team, ordered."""
    return [m for m in _board_people() if m["team"] == "support"]


def homepage_board():
    """(board, support) for the homepage, each person with an 'email' that is
    split in two ('user', 'domain') so address-harvesting robots don't find it.
    The address typed on the admin page wins; otherwise the member directory's."""
    people = [dict(m) for m in _board_people()]
    try:
        found = [c["email"] for c in board_contacts(board=people)]
    except Exception:
        found = [""] * len(people)
    for m, email in zip(people, found):
        user, at, domain = (m.get("email") or email).strip().partition("@")
        m["user"], m["domain"] = (user, domain) if user and at and domain else ("", "")
    return ([m for m in people if m["team"] != "support"],
            [m for m in people if m["team"] == "support"])


def _board_people():
    """Everyone active on the BoardMembers tab, both teams."""
    now = time.time()
    with _lock:
        if _board_cache["data"] is not None and now - _board_cache["ts"] < _CACHE_TTL:
            return _board_cache["data"]
    try:
        out = []
        if is_configured():
            ws = _board_worksheet()
            for r in ws.get_all_records(expected_headers=BOARD_HEADERS):
                if not _is_true(r.get("active")):
                    continue
                name = str(r.get("name") or "").strip()
                if not name:
                    continue
                role = str(r.get("role") or "").strip()
                div = _board_div(r.get("division"))
                role_display = role + (" \u00b7 " + div.capitalize() if div else "")
                out.append({
                    "name": name,
                    "role": role_display,
                    "division": div,
                    "initials": _initials(name),
                    "order": _to_int(r.get("order")),
                    "email": str(r.get("email") or "").strip(),
                    "team": _board_team(r.get("team")),
                })
            out.sort(key=lambda m: m["order"])
        with _lock:
            _board_cache["data"] = out
            _board_cache["ts"] = now
        return out
    except Exception:
        return _board_cache["data"] or []


def list_board_members():
    if not is_configured():
        return []
    ws = _board_worksheet()
    out = [{k: rec.get(k, "") for k in BOARD_HEADERS}
           for rec in ws.get_all_records(expected_headers=BOARD_HEADERS)]
    out.sort(key=lambda r: _to_int(r.get("order")))
    return out


def add_board_member(fields):
    ws = _board_worksheet()
    records = ws.get_all_records(expected_headers=BOARD_HEADERS)
    order = fields.get("order")
    order = _to_int(order) if str(order or "").strip() else _next_order(records)
    ws.append_row([
        uuid.uuid4().hex[:8],
        (fields.get("name") or "").strip(),
        (fields.get("role") or "").strip(),
        _board_div(fields.get("division")),
        order, "TRUE",
        (fields.get("email") or "").strip(),
        _board_team(fields.get("team")),
    ], value_input_option="USER_ENTERED")
    _board_invalidate()


def update_board_member(member_id, fields):
    ws = _board_worksheet()
    for i, rec in enumerate(ws.get_all_records(expected_headers=BOARD_HEADERS)):
        if str(rec.get("id")) == str(member_id):
            vals = {
                "name": (fields.get("name") or "").strip(),
                "role": (fields.get("role") or "").strip(),
                "division": _board_div(fields.get("division")),
            }
            if "email" in fields:
                vals["email"] = (fields.get("email") or "").strip()
            if "team" in fields:
                vals["team"] = _board_team(fields.get("team"))
            if str(fields.get("order") or "").strip():
                vals["order"] = _to_int(fields.get("order"))
            for k, v in vals.items():
                ws.update_cell(i + 2, BOARD_HEADERS.index(k) + 1, v)
            break
    _board_invalidate()


def set_board_active(member_id, active):
    ws = _board_worksheet()
    col = BOARD_HEADERS.index("active") + 1
    for i, rec in enumerate(ws.get_all_records(expected_headers=BOARD_HEADERS)):
        if str(rec.get("id")) == str(member_id):
            ws.update_cell(i + 2, col, "TRUE" if active else "FALSE")
            break
    _board_invalidate()


def delete_board_member(member_id):
    ws = _board_worksheet()
    for i, rec in enumerate(ws.get_all_records(expected_headers=BOARD_HEADERS)):
        if str(rec.get("id")) == str(member_id):
            ws.delete_rows(i + 2)
            break
    _board_invalidate()


# ----------------------------------------------------------------------------
# Homepage visit counter — a simple public "how many people came" number
# ----------------------------------------------------------------------------
# Lives on a "SiteStats" tab in the same JSSA Website Content sheet (auto-created
# if missing) as a single row: metric=homepage_views, value=<count>. The Google
# Sheet IS the permanent store, so the number survives restarts and deploys.
#
# We never read/write the sheet on every page view (too slow, and it would burn
# through Google's API quota). Instead each visit just bumps an in-memory tally;
# a background thread adds those buffered views to the sheet every so often. The
# number shown on the page is the saved total plus anything not yet written.

SITESTATS_TAB = "SiteStats"
STATS_HEADERS = ["metric", "value"]
_VIEWS_METRIC = "homepage_views"

_views_lock = threading.Lock()
_views = {"base": None, "pending": 0, "ts": 0.0, "flushed_ts": 0.0,
          "flushing": False}
_VIEWS_TTL = 300            # re-read the saved total from the sheet at most every 5 min
_VIEWS_FLUSH_EVERY = 10     # write to the sheet once this many new views pile up
_VIEWS_FLUSH_SECONDS = 120  # ...or this long has passed with views still buffered
_VIEWS_START = 230          # the counter's starting number; real visits stack on top


def _views_sheet_row():
    """Return (worksheet, row_number, current_value) for the homepage_views row,
    creating the tab and/or the row (starting at _VIEWS_START) if they don't
    exist yet."""
    ws = _simple_worksheet(SITESTATS_TAB, STATS_HEADERS)
    records = ws.get_all_records(expected_headers=STATS_HEADERS)
    for i, rec in enumerate(records):
        if str(rec.get("metric")).strip() == _VIEWS_METRIC:
            return ws, i + 2, _to_int(rec.get("value"))
    ws.append_row([_VIEWS_METRIC, _VIEWS_START], value_input_option="USER_ENTERED")
    return ws, len(records) + 2, _VIEWS_START


def _flush_views():
    """Background worker: add the buffered views to the sheet's saved total.
    On any failure the buffered count is kept so we try again on the next view."""
    try:
        with _views_lock:
            pending = _views["pending"]
            _views["pending"] = 0
        if pending <= 0:
            return
        try:
            ws, row, current = _views_sheet_row()
            # Never let the stored total fall below the starting number.
            new_total = max(current, _VIEWS_START) + pending
            ws.update_cell(row, STATS_HEADERS.index("value") + 1, new_total)
            with _views_lock:
                _views["base"] = new_total
                _views["ts"] = time.time()
                _views["flushed_ts"] = time.time()
        except Exception:
            with _views_lock:
                _views["pending"] += pending  # put it back; retry later
    finally:
        with _views_lock:
            _views["flushing"] = False


def record_home_view():
    """Count one homepage visit. Buffers in memory and saves to the sheet in the
    background, so it never slows the page down or hammers the Google API."""
    if not is_configured():
        return
    now = time.time()
    start_flush = False
    with _views_lock:
        _views["pending"] += 1
        due = (_views["pending"] >= _VIEWS_FLUSH_EVERY or
               now - _views["flushed_ts"] >= _VIEWS_FLUSH_SECONDS)
        if due and not _views["flushing"]:
            _views["flushing"] = True
            start_flush = True
    if start_flush:
        threading.Thread(target=_flush_views, daemon=True).start()


def home_view_count():
    """Total homepage visits to display: the starting number (or saved total, if
    higher) plus any buffered views not yet written. Returns 0 if the content
    sheet isn't configured."""
    if not is_configured():
        return 0
    now = time.time()
    with _views_lock:
        if _views["base"] is not None and now - _views["ts"] < _VIEWS_TTL:
            return max(_views["base"], _VIEWS_START) + _views["pending"]
    try:
        _ws, _row, current = _views_sheet_row()
        with _views_lock:
            _views["base"] = current
            _views["ts"] = now
            return max(current, _VIEWS_START) + _views["pending"]
    except Exception:
        with _views_lock:
            if _views["base"] is not None:
                return max(_views["base"], _VIEWS_START) + _views["pending"]
            return _VIEWS_START


# ----------------------------------------------------------------------------
# Division rosters — the league's master member list, grouped by division
# ----------------------------------------------------------------------------
# Lives on the same schedule spreadsheet as the game-day teams. We locate the
# roster header row ("First Name / Last Name / Division / Position") on any tab,
# read names + positions, and group by RED/WHITE/BLUE. Email addresses are in
# that sheet but are NEVER read or returned here. Cached; fails safe to {}.

_roster_cache = {"data": None, "ts": 0.0}
_ROSTER_TTL = 300  # seconds


def _norm_div(v):
    s = (v or "").strip().upper()
    if s.startswith("R"):
        return "RED"
    if s.startswith("W"):
        return "WHITE"
    if s.startswith("B"):
        return "BLUE"
    return ""


def division_rosters():
    """{'RED':[{name,pos}], 'WHITE':[...], 'BLUE':[...]} from the master roster.
    Emails are intentionally ignored. Cached; last good value kept on error."""
    now = time.time()
    with _lock:
        if _roster_cache["data"] is not None and now - _roster_cache["ts"] < _ROSTER_TTL:
            return _roster_cache["data"]
    try:
        result = {"RED": [], "WHITE": [], "BLUE": []}
        if ROSTER_SHEET_ID and _SA_JSON:
            import gspread
            from google.oauth2.service_account import Credentials
            info = json.loads(_SA_JSON)
            scopes = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
            creds = Credentials.from_service_account_info(info, scopes=scopes)
            gc = gspread.authorize(creds)
            sh = gc.open_by_key(ROSTER_SHEET_ID)

            rows = hdr_idx = cols = None
            for ws in sh.worksheets():
                vals = ws.get_all_values()
                for i, r in enumerate(vals):
                    low = [_clean(c).lower() for c in r]
                    if "first name" in low and "last name" in low and "division" in low:
                        hdr_idx = i
                        cols = {name: ci for ci, name in enumerate(low)}
                        rows = vals
                        break
                if rows is not None:
                    break

            if rows is not None:
                fi = cols.get("first name")
                li = cols.get("last name")
                di = cols.get("division")
                pi = cols.get("position", cols.get("preferred positions"))
                ai = cols.get("active")
                seen = set()
                for r in rows[hdr_idx + 1:]:
                    first = _clean(r[fi]) if fi is not None and len(r) > fi else ""
                    last = _clean(r[li]) if li is not None and len(r) > li else ""
                    div = _norm_div(r[di]) if di is not None and len(r) > di else ""
                    pos = _clean(r[pi]) if pi is not None and len(r) > pi else ""
                    name = (first + " " + last).strip()
                    if not name or not div:
                        continue
                    # Skip anyone not marked Active (when the column exists).
                    if ai is not None and len(r) > ai and not _is_true(r[ai]):
                        continue
                    key = name.lower()
                    if key in seen:          # roster can repeat across tabs
                        continue
                    seen.add(key)
                    result[div].append({"name": name, "slug": _slug(name), "pos": pos})
                for d in result:
                    result[d].sort(key=lambda e: e["name"].split()[-1].lower())
        with _lock:
            _roster_cache["data"] = result
            _roster_cache["ts"] = now
        return result
    except Exception:
        return _roster_cache["data"] or {"RED": [], "WHITE": [], "BLUE": []}


# Board-only player directory — name, division, email and phone only.
# Reads the same ROSTER_SHEET_ID sheet. Skill ratings and other internal
# columns are intentionally left out. The Phone column appears automatically
# once a header containing "phone" is added to the sheet — no code change
# needed. Admin-only, so a short cache is fine.

_dir_cache = {"data": None, "ts": 0.0}
_DIR_TTL = 120  # 2 min — admin tool, freshness matters more here


def player_directory():
    """Board-portal member list: name, division, email, phone.
    Returns {'players': [{'name','div','email','phone'}]} sorted by division
    (RED/WHITE/BLUE) then last name. The phone field stays blank until a
    "Phone" column is added to the sheet."""
    now = time.time()
    with _lock:
        if _dir_cache["data"] is not None and now - _dir_cache["ts"] < _DIR_TTL:
            return _dir_cache["data"]
    blank = {"players": []}
    try:
        if not (ROSTER_SHEET_ID and _SA_JSON):
            return blank
        import gspread
        from google.oauth2.service_account import Credentials
        info = json.loads(_SA_JSON)
        scopes = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
        creds = Credentials.from_service_account_info(info, scopes=scopes)
        gc = gspread.authorize(creds)
        sh = gc.open_by_key(ROSTER_SHEET_ID)

        rows = cols = None
        for ws in sh.worksheets():
            vals = ws.get_all_values()
            for i, r in enumerate(vals):
                low = [_clean(c).lower() for c in r]
                if "first name" in low and "last name" in low and "division" in low:
                    cols = {name: ci for ci, name in enumerate(low)}
                    rows = vals[i + 1:]
                    break
            if rows is not None:
                break

        if rows is None:
            return blank

        fi = cols.get("first name")
        li = cols.get("last name")
        di = cols.get("division")
        ei = cols.get("email")
        # Match any header that mentions "phone" (Phone, Phone Number, Cell, …).
        pi = next((ci for name, ci in cols.items() if "phone" in name), None)

        def cell(r, ci):
            return _clean(r[ci]) if ci is not None and len(r) > ci else ""

        div_order = {"RED": 0, "WHITE": 1, "BLUE": 2, "": 3}
        players = []
        for r in rows:
            first = cell(r, fi)
            last = cell(r, li)
            name = (first + " " + last).strip()
            if not name:
                continue
            div = _norm_div(cell(r, di))
            players.append({
                "name": name,
                "div": div,
                "email": cell(r, ei),
                "phone": cell(r, pi),
                "sort_key": (div_order.get(div, 3), last.lower(), first.lower()),
            })
        players.sort(key=lambda p: p["sort_key"])

        result = {"players": players}
        with _lock:
            _dir_cache["data"] = result
            _dir_cache["ts"] = now
        return result
    except Exception:
        return _dir_cache["data"] or blank


# ----------------------------------------------------------------------------
# Member divisions — the board's one safe way to move a player RED/WHITE/BLUE
# ----------------------------------------------------------------------------
# The master list lives in the "JSSA Players" tab of the Pickup Game Management
# workbook (ROSTER_SHEET_ID). That workbook is full of protected tabs, formulas
# and Apps Script, so the board must NEVER be given edit access to it directly.
# Instead the website writes ONE cell — the Division column on one player's row
# — through the service account, and logs every change to the control sheet.
#
# Two things worth knowing about how that change travels:
#   1. Editing the cell by hand in the sheet fires the pickup project's onEdit
#      trigger, which re-syncs "JSSA Players" into "Master_Backend". An API
#      write (what we do here) does NOT fire onEdit — but the project's
#      scheduledImportAndSyncPlayers_ trigger runs every 15 minutes and does
#      the same sync, so the change reaches team-building on its own.
#   2. The renewal import only writes a division when the cell is BLANK, so a
#      change made here is not clobbered the next time a member renews.

# Note: there is a separate DIVISIONS list further down for the Division Rules
# pages ("Red"/"White"/"Blue", title case). Keep this one under its own name —
# the roster sheet stores divisions upper case.
MEMBER_DIVISIONS = ("RED", "WHITE", "BLUE")

DIVISION_LOG_TAB = "Division Changes"
DIVISION_LOG_HEADERS = ["Date", "Time", "Player", "Email",
                        "From", "To", "Changed by"]


def _roster_sheet(readonly=True):
    """Open the Pickup Game Management workbook. Ask for the read-only scope
    unless we are actually writing, so a bug can't scribble on it."""
    import gspread
    from google.oauth2.service_account import Credentials
    info = json.loads(_SA_JSON)
    scope = "spreadsheets.readonly" if readonly else "spreadsheets"
    creds = Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/" + scope])
    gc = gspread.authorize(creds)
    return gc.open_by_key(ROSTER_SHEET_ID)


PLAYERS_TAB = "JSSA Players"


def _players_headers(ws):
    """(header_row_number, {column name: 0-based index}) for a tab that looks
    like a player list, or (None, None)."""
    for i, r in enumerate(ws.get_all_values()):
        low = [_clean(c).lower() for c in r]
        if "first name" in low and "last name" in low and "division" in low:
            return i + 1, {name: ci for ci, name in enumerate(low)}
    return None, None


def _players_worksheet(sh):
    """Find the tab holding the player list, and where its columns are.
    Returns (worksheet, header_row_number, {column name: 0-based index}) or
    (None, None, None).

    Look for "JSSA Players" BY NAME first. Several tabs in that workbook carry
    the same First Name / Last Name / Division headers — Master_Backend,
    Schedule and Master_Backend Archive — so searching by header alone would
    read, and write to, whichever tab happened to be furthest left. Today that
    is the right one, but only by luck: dragging a tab would silently send a
    division change into a sheet the pickup app rebuilds on its next sync, and
    the change would vanish. Fall back to the header search so a renamed tab
    still works for reading."""
    import gspread
    try:
        ws = sh.worksheet(PLAYERS_TAB)
        header_row, cols = _players_headers(ws)
        if cols:
            return ws, header_row, cols
    except gspread.WorksheetNotFound:
        pass

    for ws in sh.worksheets():
        header_row, cols = _players_headers(ws)
        if cols:
            return ws, header_row, cols
    return None, None, None


def member_divisions():
    """Every active member with their current division, for the admin page.
    Returns {'players': [{'name','email','div','row'}], 'counts': {...},
    'error': ''}. 'row' is the spreadsheet row number, used to write the change
    back. 'counts' is the head count per division plus 'none' and 'total', so
    the board can see at a glance whether the divisions are balanced."""
    out = {"players": [],
           "counts": {"RED": 0, "WHITE": 0, "BLUE": 0, "none": 0, "total": 0},
           "error": ""}
    if not (ROSTER_SHEET_ID and _SA_JSON):
        out["error"] = "The roster sheet isn't connected yet."
        return out
    try:
        ws, header_row, cols = _players_worksheet(_roster_sheet(readonly=True))
        if ws is None:
            out["error"] = ("Couldn't find the player list — no tab has "
                            "First Name, Last Name and Division headers.")
            return out

        vals = ws.get_all_values()
        fi, li = cols.get("first name"), cols.get("last name")
        di, ei, ai = cols.get("division"), cols.get("email"), cols.get("active")

        def cell(r, ci):
            return _clean(r[ci]) if ci is not None and len(r) > ci else ""

        players = []
        for offset, r in enumerate(vals[header_row:]):
            name = (cell(r, fi) + " " + cell(r, li)).strip()
            if not name:
                continue
            # Skip anyone not marked Active, same rule the public pages use.
            if ai is not None and len(r) > ai and not _is_true(r[ai]):
                continue
            players.append({
                "name": name,
                "last": cell(r, li).lower(),
                "email": cell(r, ei),
                "div": _norm_div(cell(r, di)),
                "row": header_row + offset + 1,
            })
        players.sort(key=lambda p: (p["last"], p["name"].lower()))
        out["players"] = players
        for p in players:
            out["counts"][p["div"] or "none"] += 1
        out["counts"]["total"] = len(players)
        return out
    except Exception as e:
        out["error"] = str(e)
        return out


def set_member_division(row, email, name, new_div, changed_by):
    """Move one member to another division. Writes a single cell and logs it.
    Returns (ok, message). Everything is re-checked against the sheet before
    writing, so a stale page can't move the wrong person."""
    new_div = _norm_div(new_div)
    changed_by = _clean(changed_by)
    if new_div not in MEMBER_DIVISIONS:
        return False, "Pick RED, WHITE or BLUE."
    if not changed_by:
        return False, "Please choose your name before saving."
    if not (ROSTER_SHEET_ID and _SA_JSON):
        return False, "The roster sheet isn't connected."

    try:
        row = int(row)
    except (TypeError, ValueError):
        return False, "Couldn't tell which member to change."

    try:
        sh = _roster_sheet(readonly=False)
        ws, header_row, cols = _players_worksheet(sh)
        if ws is None:
            return False, "Couldn't find the player list in the roster sheet."

        di, ei = cols.get("division"), cols.get("email")
        fi, li = cols.get("first name"), cols.get("last name")
        if di is None:
            return False, "The player list has no Division column."
        if row <= header_row:
            return False, "Couldn't tell which member to change."

        current = ws.row_values(row)

        def cell(ci):
            return _clean(current[ci]) if ci is not None and len(current) > ci else ""

        # Guard: the row must still be the person the page showed. If the sheet
        # was re-sorted while the page sat open, we stop instead of guessing.
        sheet_email = cell(ei)
        sheet_name = (cell(fi) + " " + cell(li)).strip()
        if email and sheet_email and sheet_email.lower() != email.strip().lower():
            return False, ("That member has moved on the sheet — reload the page "
                           "and try again. Nothing was changed.")
        if not sheet_email and name and sheet_name.lower() != name.strip().lower():
            return False, ("That member has moved on the sheet — reload the page "
                           "and try again. Nothing was changed.")

        old_div = _norm_div(cell(di))
        if old_div == new_div:
            return True, "%s is already in %s — nothing to change." % (
                sheet_name or name, new_div)

        # The single write: one cell, on one row, in the Division column.
        # _col_letter() counts from 1, our column index counts from 0.
        ws.update_acell("%s%d" % (_col_letter(di + 1), row), new_div)
        _log_division_change(sheet_name or name, sheet_email or email,
                             old_div, new_div, changed_by)
        _roster_invalidate()
        return True, "%s moved from %s to %s." % (
            sheet_name or name, old_div or "no division", new_div)
    except Exception as e:
        return False, "Couldn't save that change: %s" % e


def _roster_invalidate():
    """Drop the cached rosters so the website shows the change right away."""
    with _lock:
        _roster_cache["ts"] = 0.0
        _dir_cache["ts"] = 0.0


def _log_division_change(name, email, old_div, new_div, changed_by):
    """Append one line to the control sheet's Division Changes tab. Never
    raises — a logging problem must not undo a change that already saved."""
    try:
        if not (CONTROL_SHEET_ID and _SA_JSON):
            return
        _control_tab_rows(DIVISION_LOG_TAB, DIVISION_LOG_HEADERS, [])
        ws = _control_sheet(readonly=False).worksheet(DIVISION_LOG_TAB)
        now = datetime.datetime.now(_EASTERN)
        ws.append_row([
            now.date().isoformat(),
            now.strftime("%-I:%M %p"),
            name,
            email,
            old_div or "(none)",
            new_div,
            changed_by,
        ], value_input_option="USER_ENTERED")
    except Exception:
        pass


def division_change_log(limit=25):
    """The most recent division changes, newest first, for the admin page."""
    try:
        if not (CONTROL_SHEET_ID and _SA_JSON):
            return []
        rows = _control_tab_rows(DIVISION_LOG_TAB, DIVISION_LOG_HEADERS, [])
        out = []
        for r in rows[1:]:
            if not any(_clean(c) for c in r):
                continue
            vals = [_clean(c) if len(r) > i else ""
                    for i, c in enumerate(r[:len(DIVISION_LOG_HEADERS)])]
            vals += [""] * (len(DIVISION_LOG_HEADERS) - len(vals))
            out.append(dict(zip(
                ["date", "time", "player", "email", "from", "to", "by"], vals)))
        out.reverse()
        return out[:limit]
    except Exception:
        return []


# ----------------------------------------------------------------------------
# All of this lives in tabs inside the league's "Website Control Sheet" (the
# same spreadsheet that runs the prediction contest and catches form
# submissions). We only READ here; scores are written back separately via
# set_game_score() so the sheet's own formulas keep doing the math.
CONTROL_SHEET_ID = os.environ.get(
    "CONTROL_SHEET_ID", "1Bpb1PGs2-egEql9rgIsNzFWlRKSrBYLxWdy1NeFkmaM"
).strip()

_season_cache = {"data": None, "ts": 0.0}
_SEASON_TTL = 300  # seconds


def _control_sheet(readonly=True):
    import gspread
    from google.oauth2.service_account import Credentials
    info = json.loads(_SA_JSON)
    scope = "spreadsheets.readonly" if readonly else "spreadsheets"
    scopes = ["https://www.googleapis.com/auth/" + scope]
    creds = Credentials.from_service_account_info(info, scopes=scopes)
    gc = gspread.authorize(creds)
    return gc.open_by_key(CONTROL_SHEET_ID)


# ----------------------------------------------------------------------------
# Site Passwords — the admin/portal passwords, kept strictly on the PRIVATE
# control sheet (CONTROL_SHEET_ID, "JSSA website control sheet_live"), which
# is never linked anywhere on the public site. Deliberately a separate tab
# from "Website Controls" (Game Day Button, Season Mode, etc.) because that
# one lives on the PUBLIC Game Day/pickup spreadsheet — fine for on/off
# switches, wrong place for a secret.
# ----------------------------------------------------------------------------
SITE_PASSWORDS_TAB = os.environ.get("SITE_PASSWORDS_TAB", "Site Passwords").strip()
_site_passwords_cache = {"data": None, "ts": 0.0}
_SITE_PASSWORDS_TTL = 60  # seconds — picks up a changed password fast


def _site_passwords():
    """{setting (lowercased): value} read from the Site Passwords tab of the
    PRIVATE control sheet. {} if the tab is missing or the API hiccups."""
    now = time.time()
    with _lock:
        c = _site_passwords_cache
        if c["data"] is not None and now - c["ts"] < _SITE_PASSWORDS_TTL:
            return c["data"]
    out = {}
    try:
        if CONTROL_SHEET_ID and _SA_JSON:
            ws = _control_sheet(readonly=True).worksheet(SITE_PASSWORDS_TAB)
            for row in ws.get_all_values():
                if len(row) >= 2 and str(row[0]).strip():
                    out[str(row[0]).strip().lower()] = str(row[1]).strip()
    except Exception:
        out = {}
    with _lock:
        _site_passwords_cache["data"] = out
        _site_passwords_cache["ts"] = now
    return out


# ----------------------------------------------------------------------------
# Site Settings — Tom's one-stop tab on the PRIVATE control sheet. Passwords,
# season switch, members page, registration sheet and the photo gallery all
# live here as plain "Setting | Value" rows. Anything missing from this tab
# falls back to where it used to live (Site Passwords / Website Controls), so
# rows can be moved over one at a time with nothing breaking in between.
# The Game Day Button and Manual Test Button deliberately stay on the public
# Website Controls tab: the Game Day automation writes to them there.
# ----------------------------------------------------------------------------
SITE_SETTINGS_TAB = os.environ.get("SITE_SETTINGS_TAB", "Site Settings").strip()
_site_settings_cache = {"data": None, "ts": 0.0}
_SITE_SETTINGS_TTL = 60  # seconds


def _squash(label):
    return re.sub(r"[^a-z0-9]", "", str(label).lower())


def _site_settings():
    """{label squashed to lowercase letters+digits: value} from the Site
    Settings tab, so 'Season Mode', 'season-mode' and 'SeasonMode' all match.
    {} if the tab is missing or the API hiccups."""
    now = time.time()
    with _lock:
        c = _site_settings_cache
        if c["data"] is not None and now - c["ts"] < _SITE_SETTINGS_TTL:
            return c["data"]
    out = {}
    try:
        if CONTROL_SHEET_ID and _SA_JSON:
            ws = _control_sheet(readonly=True).worksheet(SITE_SETTINGS_TAB)
            for row in ws.get_all_values():
                # Blank values are skipped, so a stray empty duplicate row
                # can't shadow the real one further down.
                if len(row) >= 2 and _squash(row[0]) and str(row[1]).strip():
                    out.setdefault(_squash(row[0]), str(row[1]).strip())
    except Exception:
        out = {}
    with _lock:
        _site_settings_cache["data"] = out
        _site_settings_cache["ts"] = now
    return out


def _setting(*names):
    """First non-blank value among the given labels: the Site Settings tab
    wins, then the older Website Controls tab. '' if neither has it."""
    for name in names:
        val = _site_settings().get(_squash(name), "").strip()
        if val:
            return val
    for name in names:
        val = _control_value(name).strip()
        if val:
            return val
    return ""


def _setting_on(names, default):
    """An ON/OFF style setting. ON/YES/TRUE/1 -> True, OFF/NO/FALSE/0 -> False,
    blank or anything else -> default."""
    val = _setting(*names).upper()
    if val in ("ON", "YES", "TRUE", "1"):
        return True
    if val in ("OFF", "NO", "FALSE", "0"):
        return False
    return default


# ----------------------------------------------------------------------------
# Board Portal Links — a self-service menu the board manages from a sheet tab.
# Any row the board adds to the "Board Portal Links" tab of the control sheet
# ("JSSA website control sheet_live") shows up as a button in the admin portal.
# No code changes are needed to add, hide, or reorder links.
#   Columns:  Section | Button name | Link | Show?
# The tab is created (headers + one hidden example row) the first time this runs
# if it doesn't already exist. Everything fails safe to [] so the dashboard
# always loads even if the sheet/API is unavailable.
# ----------------------------------------------------------------------------
PORTAL_LINKS_TAB = "Board Portal Links"
PORTAL_LINKS_HEADERS = ["Section", "Button name", "Link", "Show?"]
PORTAL_LINKS_SEED = [
    ["Board Links", "Example link — rename or delete this row",
     "https://example.com", "No"],
]

_portal_links_cache = {"data": None, "ts": 0.0}
_PORTAL_LINKS_TTL = 60  # seconds


def _parse_portal_links(rows):
    """Turn the tab's raw rows into ordered sections, keeping only rows whose
    'Show?' is yes-ish and that have both a button name and a link:
        [{"section": "Board Links", "links": [{"name":.., "url":..}, ..]}, ..]"""
    if not rows or len(rows) < 2:
        return []
    order, by_section = [], {}
    for r in rows[1:]:  # skip header row
        section = ((r[0].strip() if len(r) > 0 else "") or "Board Links")
        name = r[1].strip() if len(r) > 1 else ""
        url = r[2].strip() if len(r) > 2 else ""
        show = (r[3].strip().lower() if len(r) > 3 else "yes")
        if not name or not url:
            continue
        if show in ("no", "false", "0", "off", "hidden", "hide"):
            continue
        if section not in by_section:
            by_section[section] = []
            order.append(section)
        by_section[section].append({"name": name, "url": url})
    return [{"section": s, "links": by_section[s]} for s in order]


def get_portal_links():
    """Board-managed portal links from the control sheet's "Board Portal Links"
    tab. Creates the tab (pre-filled) the first time if it's missing. Cached
    briefly; fails safe to []."""
    now = time.time()
    with _lock:
        c = _portal_links_cache
        if c["data"] is not None and now - c["ts"] < _PORTAL_LINKS_TTL:
            return c["data"]

    sections = []
    try:
        if CONTROL_SHEET_ID and _SA_JSON:
            import gspread
            try:
                ws = _control_sheet(readonly=True).worksheet(PORTAL_LINKS_TAB)
                rows = ws.get_all_values()
            except gspread.WorksheetNotFound:
                # First run: create the tab, pre-filled, so the board sees the
                # format. Needs write scope (the service account can edit this
                # sheet — it already writes game scores here).
                sh = _control_sheet(readonly=False)
                ws = sh.add_worksheet(title=PORTAL_LINKS_TAB, rows=200,
                                      cols=len(PORTAL_LINKS_HEADERS))
                ws.update([PORTAL_LINKS_HEADERS] + PORTAL_LINKS_SEED, "A1")
                rows = [PORTAL_LINKS_HEADERS] + PORTAL_LINKS_SEED
            sections = _parse_portal_links(rows)
    except Exception:
        sections = []

    with _lock:
        _portal_links_cache["data"] = sections
        _portal_links_cache["ts"] = now
    return sections


def comm_audiences():
    """Group members into ready-to-email audiences for the admin Communications
    tool. Returns:
      {'all':       [{name, email, phone}],
       'divisions': {'RED':[...], 'WHITE':[...], 'BLUE':[...]},
       'board':     [{name, email, phone, role}]}
    Board members carry no email of their own in the board sheet, so we match
    them to the member directory by name to fill in their address."""
    players = player_directory().get("players", [])

    def has_email(p):
        return bool(p.get("email"))

    def slim(p):
        return {"name": p["name"], "email": p.get("email", ""),
                "phone": p.get("phone", "")}

    all_m = [slim(p) for p in players if has_email(p)]
    divisions = {d: [slim(p) for p in players if p.get("div") == d and has_email(p)]
                 for d in ("RED", "WHITE", "BLUE")}

    by_name = {}
    for p in players:
        if has_email(p):
            by_name.setdefault(p["name"].strip().lower(), p)
    board = []
    try:
        for m in board_members():
            match = by_name.get(m["name"].strip().lower())
            board.append({
                "name": m["name"],
                "email": match.get("email", "") if match else "",
                "phone": match.get("phone", "") if match else "",
                "role": m.get("role", ""),
            })
    except Exception:
        board = []

    return {"all": all_m, "divisions": divisions, "board": board}


# ----------------------------------------------------------------------------
# Email Accounts — the league Gmail accounts the "Email Send Counter" watches.
# Managed entirely from a sheet tab (no Render/env access needed), the same way
# Board Portal Links work. Each row is one account's Apps Script reporter URL.
#   Columns:  Account | Reporter URL | Show?
# The tab is created (headers + one hidden example row) the first time this runs
# if it doesn't already exist. Fails safe to [] so the page always loads.
# ----------------------------------------------------------------------------
EMAIL_ACCOUNTS_TAB = "Email Accounts"
EMAIL_ACCOUNTS_HEADERS = ["Account", "Reporter URL", "Show?"]
EMAIL_ACCOUNTS_SEED = [
    ["example@gmail.com",
     "https://script.google.com/macros/s/EXAMPLE/exec?key=YOUR_SECRET", "No"],
]

_email_accounts_cache = {"data": None, "ts": 0.0}
_EMAIL_ACCOUNTS_TTL = 60  # seconds


def _parse_email_accounts(rows):
    """Keep rows that have a reporter URL and whose 'Show?' is yes-ish:
        [{"label": "jssagames@gmail.com", "url": "https://.../exec?key=.."}, ..]"""
    if not rows or len(rows) < 2:
        return []
    out = []
    for r in rows[1:]:  # skip header row
        label = r[0].strip() if len(r) > 0 else ""
        url = r[1].strip() if len(r) > 1 else ""
        show = (r[2].strip().lower() if len(r) > 2 else "yes")
        if not url:
            continue
        if show in ("no", "false", "0", "off", "hidden", "hide"):
            continue
        out.append({"label": label, "url": url})
    return out


def get_email_usage_urls():
    """League Gmail reporter URLs from the control sheet's "Email Accounts" tab.
    Creates the tab (pre-filled) the first time if it's missing. Cached briefly;
    fails safe to []."""
    now = time.time()
    with _lock:
        c = _email_accounts_cache
        if c["data"] is not None and now - c["ts"] < _EMAIL_ACCOUNTS_TTL:
            return c["data"]

    accounts = []
    try:
        if CONTROL_SHEET_ID and _SA_JSON:
            import gspread
            try:
                ws = _control_sheet(readonly=True).worksheet(EMAIL_ACCOUNTS_TAB)
                rows = ws.get_all_values()
            except gspread.WorksheetNotFound:
                # First run: create the tab, pre-filled, so the board sees the
                # format. The service account can edit this sheet already.
                sh = _control_sheet(readonly=False)
                ws = sh.add_worksheet(title=EMAIL_ACCOUNTS_TAB, rows=50,
                                      cols=len(EMAIL_ACCOUNTS_HEADERS))
                ws.update([EMAIL_ACCOUNTS_HEADERS] + EMAIL_ACCOUNTS_SEED, "A1")
                rows = [EMAIL_ACCOUNTS_HEADERS] + EMAIL_ACCOUNTS_SEED
            accounts = _parse_email_accounts(rows)
    except Exception:
        accounts = []

    with _lock:
        _email_accounts_cache["data"] = accounts
        _email_accounts_cache["ts"] = now
    return accounts


def _control_tabs(sh):
    """Read EVERY tab's values in a single batch API call, returning
    [(title, all_values), ...]. One request instead of one-per-tab keeps us
    well under Google's read-per-minute quota even though the control sheet has
    many tabs."""
    meta = sh.fetch_sheet_metadata()
    titles = [s["properties"]["title"] for s in meta.get("sheets", [])]
    if not titles:
        return []
    ranges = ["'%s'" % t.replace("'", "''") for t in titles]
    resp = sh.values_batch_get(ranges)
    out = []
    for title, vr in zip(titles, resp.get("valueRanges", [])):
        # The next-season preview tab has the same column names as the live
        # Players tab; keep it out of the live pages' tab search entirely.
        if title.strip().lower() == NEXT_SEASON_TAB.lower():
            continue
        out.append((title, vr.get("values", [])))
    return out


def _match_tab(tabs, required):
    """Find the first (title, values) whose header row contains every name in
    `required`. Returns (title, values, header_index, {name: col})."""
    for title, vals in tabs:
        for i, r in enumerate(vals):
            low = [_clean(c).lower() for c in r]
            if all(req in low for req in required):
                return title, vals, i, {name: ci for ci, name in enumerate(low)}
    return None, None, None, None


def _row_reader(cols):
    def reader(r):
        def cell(name, *alts):
            for n in (name,) + alts:
                ci = cols.get(n)
                if ci is not None and len(r) > ci:
                    return _clean(r[ci])
            return ""
        return cell
    return reader


def _parse_score(v):
    """A schedule score cell -> int, or None if blank/non-numeric."""
    s = str(v or "").strip()
    if not s:
        return None
    try:
        return int(float(s))
    except (ValueError, TypeError):
        return None


def _fmt_pct(p):
    s = "%.3f" % p
    return s[1:] if s.startswith("0.") else s   # ".750", but keep "1.000"


def _fmt_gb(g):
    if g <= 0:
        return "—"                          # em dash for the leader
    return str(int(g)) if g == int(g) else "%.1f" % g


def _fmt_diff(d):
    return "+%d" % d if d > 0 else str(d)        # "+5" / "-3" / "0"


def _standings_from_schedule(schedule):
    """Compute division standings from the schedule's final scores, so the site
    never needs a separate Standings tab. Every team that appears in the schedule
    is listed (0-0 until its games are scored). Returns
    {'RED':[{team,wins,losses,pct,gb,rf,ra,diff}], 'WHITE':[...], 'BLUE':[...]}."""
    table = {"RED": {}, "WHITE": {}, "BLUE": {}}

    def ensure(div, team):
        if div in table and team and team not in table[div]:
            table[div][team] = {"team": team, "wins": 0, "losses": 0,
                                "ties": 0, "rf": 0, "ra": 0}

    for g in schedule:
        div = g.get("division")
        if div not in table:
            continue
        if g.get("is_playoff"):
            continue                              # playoffs don't affect standings
        home, away = g.get("home"), g.get("away")
        ensure(div, home)
        ensure(div, away)
        hs, as_ = _parse_score(g.get("score_home")), _parse_score(g.get("score_away"))
        if hs is None or as_ is None:
            continue                              # game not finished yet
        th, ta = table[div].get(home), table[div].get(away)
        if not th or not ta:
            continue
        th["rf"] += hs; th["ra"] += as_
        ta["rf"] += as_; ta["ra"] += hs
        if hs > as_:
            th["wins"] += 1; ta["losses"] += 1
        elif as_ > hs:
            ta["wins"] += 1; th["losses"] += 1
        else:
            th["ties"] += 1; ta["ties"] += 1

    out = {"RED": [], "WHITE": [], "BLUE": []}
    for div, teams in table.items():
        rows = []
        for t in teams.values():
            gp = t["wins"] + t["losses"] + t["ties"]
            t["pct_val"] = (t["wins"] + 0.5 * t["ties"]) / gp if gp else 0.0
            t["diff_val"] = t["rf"] - t["ra"]
            rows.append(t)
        rows.sort(key=lambda r: (-r["pct_val"], -r["diff_val"], r["team"].lower()))
        if rows:
            leader = rows[0]
            for r in rows:
                gb = ((leader["wins"] - r["wins"]) + (r["losses"] - leader["losses"])) / 2.0
                r["pct"] = _fmt_pct(r["pct_val"])
                r["gb"] = _fmt_gb(gb)
                r["diff"] = _fmt_diff(r["diff_val"])
        out[div] = rows
    return out


# ----------------------------------------------------------------------------
# Player profiles — the two "player profile" Google Forms feed response tabs
# into the Control Sheet: a questionnaire tab (no login) and an optional photo
# tab (file upload). We read both and key each by the player's name slug, so a
# roster player's name can link to their own profile page. Names must match the
# roster (and each other) to line up.
# ----------------------------------------------------------------------------
_PROFILE_SKIP = {"timestamp", "first name", "last name", "division", "team",
                 "email", "email address"}
_profiles_cache = {"data": None, "ts": 0.0}
_PROFILES_TTL = 120  # seconds


def _slug(s):
    """A URL-safe key from a name: 'Thomas Cosentino' -> 'thomas-cosentino'."""
    return re.sub(r"[^a-z0-9]+", "-", str(s or "").strip().lower()).strip("-")


def _is_name_col(h):
    """A response column that holds a person's name (not the team name)."""
    return ("name" in h) and ("team" not in h)


def _is_yes(v):
    """True if a sheet cell looks like an affirmative mark."""
    return _clean(v).lower() in ("yes", "y", "true", "x", "✓", "✔", "1")


def _sync_photo_flags(title, rows, hi, cols, profiles):
    """If the Players tab has a 'Photo' column, write 'Yes' next to every player
    who has uploaded a photo, so Tom can see at a glance who has and hasn't. It is:
      * add-only  — never clears a cell, so a transient read can't wipe the column;
      * only-on-change — writes just the cells that are missing the mark, so it is
        almost always a no-op (no API write at all);
      * fail-safe — any error is swallowed and never affects a page.
    Called only when the season cache rebuilds (at most once every few minutes)."""
    try:
        if title is None or not cols:
            return
        pcol = next((ci for nm, ci in cols.items() if "photo" in nm), None)
        fi, li = cols.get("player first name"), cols.get("player last name")
        if pcol is None or fi is None or li is None:
            return
        have = {s for s, p in (profiles or {}).items()
                if p.get("photo_url") or p.get("photo_id")}
        if not have:
            return
        targets = []
        for idx in range(hi + 1, len(rows)):
            r = rows[idx]
            first = _clean(r[fi]) if len(r) > fi else ""
            last = _clean(r[li]) if len(r) > li else ""
            name = (first + " " + last).strip()
            cur = _clean(r[pcol]) if len(r) > pcol else ""
            if name and _slug(name) in have and not _is_yes(cur):
                targets.append((idx + 1, pcol + 1))
        if not targets:
            return
        import gspread
        sh = _control_sheet(readonly=False)
        ws = sh.worksheet(title)
        ws.batch_update([
            {"range": gspread.utils.rowcol_to_a1(rn, cn), "values": [["Yes"]]}
            for rn, cn in targets])
    except Exception:
        pass


def _parse_profiles(tabs):
    """Merge the questionnaire + photo form tabs into {slug: profile}, matched to
    the roster by name. Handles BOTH form styles: the simple typed forms
    (First Name / Last Name) and the cascading dropdown forms (Your Division ->
    'Your Name (Red/White/Blue)'). Photo tab = a form tab with a 'photo' column."""
    out = {}

    def find(pred):
        for _t, vals in tabs:
            if vals and pred([_clean(c).lower() for c in vals[0]]):
                return vals
        return None

    def cell(r, i):
        return _clean(r[i]) if (i is not None and len(r) > i) else ""

    def name_of(low, r):
        ci = {h: i for i, h in enumerate(low)}
        fi, li = ci.get("first name"), ci.get("last name")
        if fi is not None or li is not None:
            nm = (cell(r, fi) + " " + cell(r, li)).strip()
            if nm:
                return nm
        for i, h in enumerate(low):           # e.g. "Your Name (Red)"
            if _is_name_col(h) and h not in ("first name", "last name") and cell(r, i):
                return cell(r, i)
        return ""

    def div_of(low, r):
        ci = {h: i for i, h in enumerate(low)}
        return _norm_div(cell(r, ci.get("division", ci.get("your division"))))

    is_form = lambda low: "timestamp" in low
    has_div = lambda low: ("division" in low) or ("your division" in low)
    has_name = lambda low: any(_is_name_col(h) for h in low)
    has_photo = lambda low: any("photo" in h for h in low)
    has_firstlast = lambda low: ("first name" in low) and ("last name" in low)

    # Roster team/division by slug, to enrich the profile page.
    roster_meta = {}
    rrows = find(lambda low: "team name" in low and "player first name" in low
                 and "player last name" in low)
    if rrows is not None:
        rl = [_clean(c).lower() for c in rrows[0]]
        rci = {h: i for i, h in enumerate(rl)}
        for r in rrows[1:]:
            nm = (cell(r, rci.get("player first name")) + " "
                  + cell(r, rci.get("player last name"))).strip()
            if nm:
                roster_meta[_slug(nm)] = (cell(r, rci.get("team name")),
                                          _norm_div(cell(r, rci.get("division"))))

    def base_entry(name, low, r):
        slug = _slug(name)
        team, rdiv = roster_meta.get(slug, ("", ""))
        return {"slug": slug, "name": name,
                "first": name.split()[0], "last": name.split()[-1],
                "division": rdiv or div_of(low, r), "team": team,
                "qa": [], "photo_id": "", "photo_url": ""}

    # Questionnaire tab: a form tab with a division + name, but no photo column.
    qrows = find(lambda low: is_form(low) and has_div(low) and has_name(low)
                 and not has_photo(low))
    if qrows is not None:
        header = qrows[0]
        low = [_clean(c).lower() for c in header]
        for r in qrows[1:]:
            name = name_of(low, r)
            if not name:
                continue
            entry = base_entry(name, low, r)
            for ci in range(len(header)):
                h = low[ci] if ci < len(low) else ""
                if (not h or h in _PROFILE_SKIP or h == "your division"
                        or _is_name_col(h) or "photo" in h):
                    continue
                v = cell(r, ci)
                if v:
                    entry["qa"].append((_clean(header[ci]), v))
            out[entry["slug"]] = entry

    # Photo tab: a form tab that has a 'photo' column AND identifies players by a
    # Division or First/Last Name column. The identity requirement is what keeps
    # us from grabbing the highlights photo-album upload form's response tabs
    # (e.g. "Form Responses 10/11") — they also have a photo-ish column ("...your
    # photo(s)", "Upload Your Photos...") but no player identity, and they can
    # sort ahead of the real "Player Photo Upload" tab and shadow it.
    frows = find(lambda low: is_form(low) and has_photo(low)
                 and (has_div(low) or has_firstlast(low)))
    if frows is not None:
        low = [_clean(c).lower() for c in frows[0]]
        pidx = next((i for i, h in enumerate(low) if "photo" in h), None)
        for r in frows[1:]:
            name = name_of(low, r)
            if not name:
                continue
            slug = _slug(name)
            m = _DRIVE_RE.search(cell(r, pidx))
            pid = m.group(1) if m else ""
            entry = out.get(slug) or base_entry(name, low, r)
            out[slug] = entry
            if pid:
                entry["photo_id"] = pid
                # Load straight from Drive (browser fetches it), like the
                # Blackboard watermark — works as long as the upload folder is
                # shared "Anyone with the link". Simpler than the service-account
                # route and needs no awkward folder-share-with-the-SA step.
                entry["photo_url"] = "https://lh3.googleusercontent.com/d/%s=w800" % pid
    return out


def player_profiles():
    """{slug: profile} for every submitted player profile/photo. Cached briefly;
    last good value kept on error."""
    now = time.time()
    with _lock:
        c = _profiles_cache
        if c["data"] is not None and now - c["ts"] < _PROFILES_TTL:
            return c["data"]
    try:
        out = {}
        if CONTROL_SHEET_ID and _SA_JSON:
            sh = _control_sheet(readonly=True)
            out = _parse_profiles(_control_tabs(sh))
        with _lock:
            _profiles_cache["data"] = out
            _profiles_cache["ts"] = now
        return out
    except Exception:
        return _profiles_cache["data"] or {}


def _profile_photo_ids():
    try:
        return {p["photo_id"] for p in player_profiles().values() if p.get("photo_id")}
    except Exception:
        return set()


def fetch_profile_photo_bytes(file_id):
    """Return (bytes, content_type) for a player-profile photo, or (None, None).
    Only serves Drive ids that appear in a submitted profile (safety), streamed
    via the service account (the photo folder must be shared with it, exactly
    like the Highlights upload folder)."""
    if not _SA_JSON or file_id not in _profile_photo_ids():
        return None, None
    try:
        import requests
        creds = _drive_creds()
        auth = {"Authorization": "Bearer " + creds.token}
        # Look up the file's type + thumbnail first.
        meta = requests.get(
            "https://www.googleapis.com/drive/v3/files/%s" % file_id,
            params={"fields": "mimeType,thumbnailLink", "supportsAllDrives": "true"},
            headers=auth, timeout=15)
        mime = thumb = ""
        if meta.status_code == 200:
            j = meta.json()
            mime = (j.get("mimeType") or "").lower()
            thumb = j.get("thumbnailLink") or ""
        # Formats browsers can't show (notably iPhone HEIC/HEIF) -> serve Drive's
        # auto-generated JPEG thumbnail at a large size instead.
        if mime and mime not in _WEB_IMAGE_MIMES and thumb:
            big = re.sub(r"=s\d+(-c)?$", "=s1200", thumb)
            t = requests.get(big, headers=auth, timeout=20)
            if t.status_code == 200 and t.content:
                return t.content, t.headers.get("Content-Type", "image/jpeg")
        r = requests.get("https://www.googleapis.com/drive/v3/files/%s" % file_id,
                         params={"alt": "media", "supportsAllDrives": "true"},
                         headers=auth, timeout=20)
        if r.status_code != 200:
            return None, None
        return r.content, r.headers.get("Content-Type", "image/jpeg")
    except Exception:
        return None, None


def player_cards():
    """Card data for EVERY roster player, built from the roster (name + team +
    division) with their uploaded photo merged in if they submitted one. So every
    rostered player has a baseball-card page, photo optional.
        {slug: {slug, name, first, last, team, division, photo_url}}"""
    try:
        season = league_season()
        profiles = player_profiles()
    except Exception:
        return {}
    # Positions come from the league's master roster (the same sheet the public
    # Players page reads — First/Last/Division/Position), matched by name. So the
    # card fills the position in automatically with nothing to copy or maintain.
    try:
        pos_by_slug = {}
        for plist in division_rosters().values():
            for e in plist:
                if e.get("pos"):
                    pos_by_slug.setdefault(_slug(e["name"]), e["pos"])
    except Exception:
        pos_by_slug = {}
    # When the photo cut-out feature is switched on (a background-removal key is
    # configured), route each photo through the cut-out endpoint so the player
    # floats over the stadium. Off by default; falls back to the normal photo.
    try:
        import cutout
        _cutout_on = cutout.enabled()
    except Exception:
        _cutout_on = False
    out = {}
    for div, teams in season.get("rosters", {}).items():
        for t in teams:
            for p in t.get("players", []):
                nm = p.get("name", "")
                slug = p.get("slug") or _slug(nm)
                if not slug:
                    continue
                parts = nm.split()
                # Prefer an explicit Position on the team's Players tab, else fall
                # back to the master roster's position for that name.
                position = p.get("position", "") or pos_by_slug.get(slug, "")
                prof = profiles.get(slug, {})
                photo_url = prof.get("photo_url", "")
                pid = prof.get("photo_id", "")
                if _cutout_on and photo_url and pid:
                    photo_url = "/league/player/cutout/%s" % pid
                out[slug] = {
                    "slug": slug, "name": nm,
                    "first": parts[0] if parts else nm,
                    "last": parts[-1] if parts else nm,
                    "team": t.get("team", ""), "division": div,
                    "position": position,
                    "is_manager": bool(p.get("is_manager")),
                    "photo_url": photo_url,
                }
    # Everyone else active on the full membership roster still gets a card —
    # being left off a drafted league team (or there being no draft at all,
    # as with pickup-only seasons) shouldn't mean losing the card. Falls
    # back to "Team <Division>", the same label every player had before the
    # first draft replaced the Players tab with the real, smaller teams.
    try:
        for div, plist in division_rosters().items():
            for e in plist:
                nm = e.get("name", "")
                slug = e.get("slug") or _slug(nm)
                if not slug or slug in out:
                    continue
                parts = nm.split()
                prof = profiles.get(slug, {})
                photo_url = prof.get("photo_url", "")
                pid = prof.get("photo_id", "")
                if _cutout_on and photo_url and pid:
                    photo_url = "/league/player/cutout/%s" % pid
                out[slug] = {
                    "slug": slug, "name": nm,
                    "first": parts[0] if parts else nm,
                    "last": parts[-1] if parts else nm,
                    "team": "Team %s" % div.title(), "division": div,
                    "position": e.get("pos", ""),
                    "is_manager": False,
                    "photo_url": photo_url,
                }
    except Exception:
        pass
    return out


def _game_called_off(status):
    """True when a schedule row's Status says the game isn't being played
    (Cancelled / Postponed / Rained out / Rescheduled / Suspended)."""
    st = _clean(status).lower()
    return any(w in st for w in ("cancel", "postpone", "rain", "resched", "suspend"))


def _team_key(name):
    """Case/space/apostrophe-insensitive key, so "Mick's Picks" typed with a curly
    apostrophe on one tab still matches the same team on another."""
    return " ".join((name or "").replace("\u2019", "'").replace("\u2018", "'")
                    .lower().split())


def _league_team_list(rosters, extra):
    """Teams for the public Teams page: every team that has players (from the
    Players tab) PLUS any team listed on the Teams tab or the Schedule that has no
    players yet (shown with 0 players). `extra` is [(division, team), ...] in
    sheet order. Rosters themselves are left untouched."""
    out = {d: [dict(t) for t in rosters.get(d, [])] for d in ("RED", "WHITE", "BLUE")}
    seen = {d: {_team_key(t["team"]) for t in out[d]} for d in out}
    for div, team in extra:
        team = (team or "").strip()
        if div in out and team and _team_key(team) not in seen[div]:
            seen[div].add(_team_key(team))
            out[div].append({"team": team, "players": [], "manager": "", "count": 0})
    return out


def _weekday_prefix(date_text):
    """'10/19/2026' -> 'Monday'. Returns '' if the date can't be understood, so a
    odd-looking date in the sheet simply shows as typed."""
    t = (date_text or "").strip()
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%B %d, %Y", "%b %d, %Y"):
        try:
            return datetime.datetime.strptime(t, fmt).strftime("%A")
        except ValueError:
            pass
    return ""


def league_season():
    """Everything the public league pages need, read from the Control Sheet:
        {'standings': {RED/WHITE/BLUE: [team,...]},
         'schedule':  [game,...],
         'results':   [game,...],
         'rosters':   {RED/WHITE/BLUE: [{team, players:[...]}]}}
    Cached for _SEASON_TTL seconds; last good value kept on error."""
    now = time.time()
    with _lock:
        if _season_cache["data"] is not None and now - _season_cache["ts"] < _SEASON_TTL:
            return _season_cache["data"]

    blank = {"standings": {"RED": [], "WHITE": [], "BLUE": []},
             "schedule": [], "results": [],
             "rosters": {"RED": [], "WHITE": [], "BLUE": []},
             "teams": {"RED": [], "WHITE": [], "BLUE": []}}
    try:
        data = {"standings": {"RED": [], "WHITE": [], "BLUE": []},
                "schedule": [], "results": [],
                "rosters": {"RED": [], "WHITE": [], "BLUE": []},
                "teams": {"RED": [], "WHITE": [], "BLUE": []}}
        if CONTROL_SHEET_ID and _SA_JSON:
            sh = _control_sheet(readonly=True)
            tabs = _control_tabs(sh)          # one batch read for all tabs
            profiles = _parse_profiles(tabs)  # submitted player profiles (by slug)

            # --- Standings ---
            _, rows, hi, cols = _match_tab(tabs, ["team", "wins", "losses"])
            if rows is not None:
                for r in rows[hi + 1:]:
                    g = _row_reader(cols)(r)
                    team = g("team", "team name")
                    div = _norm_div(g("division"))
                    if not team or not div:
                        continue
                    data["standings"][div].append({
                        "team": team,
                        "wins": g("wins"), "losses": g("losses"),
                        "pct": g("win %", "win%", "pct"),
                        "gb": g("games back", "gb"),
                        "rf": g("runs for"), "ra": g("runs against"),
                        "diff": g("run diff", "diff"),
                    })

            # --- Schedule ---
            _, rows, hi, cols = _match_tab(tabs, ["home team", "away team", "status"])
            if rows is not None:
                for r in rows[hi + 1:]:
                    g = _row_reader(cols)(r)
                    home = g("home team")
                    away = g("away team")
                    if not (home or away):
                        continue
                    # A cancelled/postponed game is never "final", even if the
                    # score cells hold 0-0: hide those scores so the schedule and
                    # standings don't count it as played.
                    off = _game_called_off(g("status"))
                    game_type = g(GAME_TYPE_COL) or "Regular Season"
                    data["schedule"].append({
                        "division": _norm_div(g("division")),
                        "date": g("date"), "dow": _weekday_prefix(g("date")),
                        "time": g("time"), "field": g("field"),
                        "home": home, "away": away,
                        "score_home": "" if off else g("score home"),
                        "score_away": "" if off else g("score away"),
                        "status": g("status"), "called_off": off,
                        "umpires": [u for u in (g("umpire 1"), g("umpire 2")) if u],
                        "game_type": game_type,
                        "is_playoff": game_type.strip().lower() == "playoff",
                    })
                # Only show "Umpires: TBD" once the sheet has the umpire columns.
                data["umpires_enabled"] = "umpire 1" in cols

            # --- Results ---
            _, rows, hi, cols = _match_tab(tabs, ["result"])
            if rows is not None and ("home team" in cols and "away team" in cols):
                for r in rows[hi + 1:]:
                    g = _row_reader(cols)(r)
                    home = g("home team")
                    away = g("away team")
                    result = g("result")
                    if not (home or away) or not result:
                        continue
                    data["results"].append({
                        "division": _norm_div(g("division")),
                        "date": g("date"), "dow": _weekday_prefix(g("date")),
                        "time": g("time"), "field": g("field"),
                        "home": home, "away": away,
                        "home_score": g("home score", "score home"),
                        "away_score": g("away score", "score away"),
                        "result": result,
                    })

            # --- Rosters (Players tab: Team Name + player names; an optional
            #     "Manager" column marks one player per team as the manager —
            #     put any mark, e.g. "Yes", in that player's Manager cell) ---
            ptitle, rows, hi, cols = _match_tab(
                tabs, ["team name", "player first name", "player last name"])
            if rows is not None:
                bucket = {}  # (div, team) -> {"players":[{name,position}], "manager":""}
                order = []
                for r in rows[hi + 1:]:
                    g = _row_reader(cols)(r)
                    team = g("team name")
                    div = _norm_div(g("division"))
                    name = (g("player first name") + " " + g("player last name")).strip()
                    if not team or not div or not name:
                        continue
                    key = (div, team)
                    if key not in bucket:
                        bucket[key] = {"players": [], "manager": ""}
                        order.append(key)
                    bucket[key]["players"].append(
                        {"name": name, "position": g("position", "pos"),
                         "last": g("player last name"),
                         "is_manager": bool(g("manager"))})
                    if g("manager") and not bucket[key]["manager"]:
                        bucket[key]["manager"] = name
                for (div, team) in order:
                    b = bucket[(div, team)]
                    plist = sorted(b["players"],
                                   key=lambda p: p["name"].split()[-1].lower())
                    players = [{"name": p["name"], "slug": _slug(p["name"]),
                                "position": p["position"],
                                "last": p["last"],
                                "is_manager": p["is_manager"],
                                "has_profile": _slug(p["name"]) in profiles}
                               for p in plist]
                    data["rosters"][div].append({
                        "team": team, "players": players,
                        "manager": b["manager"], "count": len(players)})
                # Mark in the Players tab who has uploaded a photo (only if a
                # "Photo" column exists). Add-only, only-on-change, fail-safe.
                _sync_photo_flags(ptitle, rows, hi, cols, profiles)

        # --- Teams page list: teams with players, plus any team named on the
        #     Teams tab or the Schedule that has no players yet ---
        extra = []
        if CONTROL_SHEET_ID and _SA_JSON:
            for title, vals in tabs:
                if title.strip().lower() != "teams":
                    continue
                for i, r in enumerate(vals):
                    low = [_clean(c).lower() for c in r]
                    if "team name" in low and "division" in low:
                        cols = {name: ci for ci, name in enumerate(low)}
                        for row in vals[i + 1:]:
                            g = _row_reader(cols)(row)
                            extra.append((_norm_div(g("division")), g("team name")))
                        break
                break
        for g in data["schedule"]:
            extra.append((g["division"], g["home"]))
            extra.append((g["division"], g["away"]))
        data["teams"] = _league_team_list(data["rosters"], extra)

        # Auto-standings: derive the table from the schedule's final scores so
        # there's no separate Standings tab to maintain. Every team in the
        # schedule is listed (0-0 until scored). Only overrides the tab-read
        # standings when the schedule actually has teams.
        computed = _standings_from_schedule(data["schedule"])
        if any(computed.values()):
            data["standings"] = computed

        with _lock:
            _season_cache["data"] = data
            _season_cache["ts"] = now
        return data
    except Exception:
        return _season_cache["data"] or blank


def schedule_games_for_scoring():
    """List of scheduled games for the admin score form, each tagged with the
    sheet row number so a score can be written straight back to the right row:
        [{row, division, date, time, field, home, away,
          score_home, score_away, status}]"""
    try:
        if not (CONTROL_SHEET_ID and _SA_JSON):
            return []
        sh = _control_sheet(readonly=True)
        tabs = _control_tabs(sh)
        _, rows, hi, cols = _match_tab(tabs, ["home team", "away team", "status"])
        if rows is None:
            return []
        out = []
        for idx in range(hi + 1, len(rows)):
            r = rows[idx]
            g = _row_reader(cols)(r)
            home = g("home team")
            away = g("away team")
            if not (home or away):
                continue
            out.append({
                "row": idx + 1,  # gspread rows are 1-based
                "division": _norm_div(g("division")),
                "date": g("date"), "time": g("time"), "field": g("field"),
                "home": home, "away": away,
                "score_home": g("score home"), "score_away": g("score away"),
                "status": g("status"),
                "umpire1": g("umpire 1"), "umpire2": g("umpire 2"),
                "game_type": g(GAME_TYPE_COL) or "Regular Season",
            })
        # Order for the admin score form: games that still need a score come
        # first, in date order (soonest/next game at the top). Games that
        # already have a score drop to the bottom (still editable), also in
        # date order. Undated games sort to the end of their group.
        today = datetime.datetime.now(_EASTERN).date()

        def _score_sort_key(gm):
            done = gm["score_home"] != "" and gm["score_away"] != ""
            d = _parse_game_date(gm["date"], today)
            ordd = d.toordinal() if d else 10 ** 9
            return (1 if done else 0, ordd)

        out.sort(key=_score_sort_key)
        return out
    except Exception:
        return []


def split_games_for_scoring(games, today=None):
    """Sort a list of games (from schedule_games_for_scoring) into what the admin
    Scores page should show:
        needs_score - Scheduled games whose date is today or earlier and that have
                      no score yet (newest day first; 9:00 before 10:30)
        played      - games that already have a final score (newest first), kept
                      so a wrong score can still be corrected
        off         - Cancelled / Postponed / etc. games: never scored here
        upcoming    - Scheduled games dated after today: can't have been played
    A game whose date can't be read is treated as needing a score, so it is never
    silently hidden."""
    today = today or datetime.datetime.now(_EASTERN).date()
    needs, played, off, upcoming = [], [], [], []
    for g in games:
        if _game_called_off(g.get("status")):
            off.append(g)
        elif g.get("score_home", "") != "" and g.get("score_away", "") != "":
            played.append(g)
        else:
            d = _parse_game_date(g.get("date"), today)
            (upcoming if d and d > today else needs).append(g)
    needs.sort(key=result_sort_key)
    played.sort(key=result_sort_key)
    return {"needs_score": needs, "played": played, "off": off, "upcoming": upcoming}


def set_game_score(row, score_home, score_away, status="Final"):
    """Write a final score back into the Schedule tab for one game row. Updates
    the 'Score Home', 'Score Away' and 'Status' columns; the sheet's own
    formulas then update Results and Standings. Returns True on success."""
    try:
        if not (CONTROL_SHEET_ID and _SA_JSON):
            return False
        import gspread
        sh = _control_sheet(readonly=False)
        tabs = _control_tabs(sh)
        title, rows, hi, cols = _match_tab(tabs, ["home team", "away team", "status"])
        if title is None:
            return False
        ws = sh.worksheet(title)
        sh_i = cols.get("score home")
        sa_i = cols.get("score away")
        st_i = cols.get("status")
        updates = []
        if sh_i is not None:
            updates.append({"range": gspread.utils.rowcol_to_a1(row, sh_i + 1),
                            "values": [[str(score_home)]]})
        if sa_i is not None:
            updates.append({"range": gspread.utils.rowcol_to_a1(row, sa_i + 1),
                            "values": [[str(score_away)]]})
        if st_i is not None and status:
            updates.append({"range": gspread.utils.rowcol_to_a1(row, st_i + 1),
                            "values": [[status]]})
        if updates:
            ws.batch_update(updates)
        with _lock:                      # force the public pages to refresh
            _season_cache["ts"] = 0.0
        return True
    except Exception:
        return False


# ----------------------------------------------------------------------------
# Sponsors — admin-managed, seeded with the current sponsor list
# ----------------------------------------------------------------------------
# On first use the tab is created and filled with the sponsors currently on the
# homepage, so the site looks identical on day one. The homepage reads this tab;
# if it's empty/the API hiccups, the homepage falls back to its built-in list.

# Legacy compatibility: the original sponsor list referenced /static/logos/*.png
# files that don't serve in production. Any Sponsors tab seeded before this fix
# still holds those dead paths, so we transparently map them to the Drive image
# that actually renders. New seeds already use the Drive id directly.
_LEGACY_LOGO_FIX = {
    "/static/logos/american-sr-health.png": "1le3nK1MdPqY8qH0Tgzb1BUjbjMuyTB4E",
    "/static/logos/panera.png": "1pAOFUafHOkAH6fHIFeJjWTU4PwPMlIAM",
    "/static/logos/stephen-denny.png": "1Th9uRAjEfW-vhLkDisx1DBCJBvh0Z8Xc",
    "/static/logos/golf-club.png": "1_e6wYNqDJOGEsqDDudUpvrFIPqK_t5sE",
    "/static/logos/royal-cafe.png": "166z3zdu8zPfTwJfj-m7enarLRooCTCaY",
    "/static/logos/team1-sports.png": "17zkWfSVqNtZ2Uvhe-L4IyhT2VYF275Bo",
    "/static/logos/uncle-micks.png": "1jU_X9_jiqiDKENNJiaY2Z1ucDs09S-tz",
    "/static/logos/1000-north.png": "1WVIh0rPpM3U1SKXwvHxSRn2jsF8ICsXm",
    "/static/logos/cindy-sojka.png": "1Gffs-pHQ0Cfxqun3FiaKa_ExsEjmhezC",
    "/static/logos/mike-parenti.png": "1Ewyhqu9_JMxo6MZOxhnboelNIzKBPzxw",
    "/static/logos/food-shack.png": "1Wih3oO98Az7QhVmhkrNa8_k1E1FzelwT",
    "/static/logos/se-rods.png": "1pft9Wt4I3g1rZiIkDGHKZju7rpBGPXFF",
    "/static/logos/village-scoop-shack.png": "1xza0JCWClLBISuFTRjSjbPTDFC-RY6n8",
}

SPONSOR_TAB = "Sponsors"
SPONSOR_HEADERS = ["id", "name", "tagline", "website", "logo", "phone", "order", "active"]
_sponsor_cache = {"data": None, "ts": 0.0}

_SPONSOR_SEED = [
    ("American Sr Health Services", "Health, Life & Long Term Insurance \u00b7 Medicare Supplements", "http://www.healthyseniorstc.com/", "1le3nK1MdPqY8qH0Tgzb1BUjbjMuyTB4E", ""),
    ("Panera Bread", "Try our new Mix & Match Value Menu today", "https://www.panerabread.com/", "1pAOFUafHOkAH6fHIFeJjWTU4PwPMlIAM", ""),
    ("Stephen K. Denny A/C & Pool Heating", "Striving to exceed our customer's expectations", "http://www.stephenkdenny.com/", "1Th9uRAjEfW-vhLkDisx1DBCJBvh0Z8Xc", ""),
    ("The Golf Club of Jupiter", "Nestled in the heart of Jupiter", "https://golfclubofjupiter.com/", "1_e6wYNqDJOGEsqDDudUpvrFIPqK_t5sE", ""),
    ("Royal Cafe", "Best breakfast in Jupiter!", "http://royalcafejupiter.com/", "166z3zdu8zPfTwJfj-m7enarLRooCTCaY", ""),
    ("Team 1 Sports \u2014 Alan Tanner", "Softball & baseball equipment", "https://teammikenworth.com/", "17zkWfSVqNtZ2Uvhe-L4IyhT2VYF275Bo", ""),
    ("Uncle Mick's Bar & Grill", "Best bar and grill in Jupiter!", "http://www.unclemicks.com/", "1jU_X9_jiqiDKENNJiaY2Z1ucDs09S-tz", ""),
    ("1000 North", "South Florida's premier waterfront restaurant", "http://1000north.com/", "1WVIh0rPpM3U1SKXwvHxSRn2jsF8ICsXm", ""),
    ("Cindy A. Sojka, P.A.", "Personal injury attorneys", "http://cindysojkalaw.com/", "1Gffs-pHQ0Cfxqun3FiaKa_ExsEjmhezC", ""),
    ("Mike Parenti Comedy Show", "Coming soon!", "https://mikeparenti.com/", "1Ewyhqu9_JMxo6MZOxhnboelNIzKBPzxw", ""),
    ("Food Shack", "A Jupiter favorite", "http://www.littlemoirsjupiter.com/", "1Wih3oO98Az7QhVmhkrNa8_k1E1FzelwT", ""),
    ("South East Rods & Customs", "Share our passion for cars", "http://serodsandcustoms.com/", "1pft9Wt4I3g1rZiIkDGHKZju7rpBGPXFF", ""),
    ("Village Scoop Shack", "Ice cream & cereal bar", "https://www.villagescoopshack.com/", "1xza0JCWClLBISuFTRjSjbPTDFC-RY6n8", ""),
    ("Benaim Eye Aesthetics", "Eye doctor", "http://www.benaimeye.com/", "https://benaimeye.com/wp-content/uploads/2024/07/Benaim-Eye-Aesthetics-e1721242084342.png", ""),
    ("Shuster Eye Center", "Eye doctor", "http://www.shustereyecenter.com/", "https://shustereyecenter.com/wp-content/uploads/2016/07/shuster-eye-logo-black-1.png", ""),
    ("Hibiscus Streatery", "Little Moir's Jupiter", "http://www.littlemoirsjupiter.com/hibiscus-streatery", "https://littlemoirs.com/wp-content/uploads/2024/10/cropped-Little-Moirs-Favicon-270x270.png", ""),
    ("Debra Stollman, Realtor", "Donohue Real Estate", "http://www.donohuerealestate.com/", "https://cdn.agentimagehosting.com/wwoCYFk8F1NupDuCInC1l/2020/05/dono-logo.png", ""),
    ("Horizon Care Services", "North Palm Beach", "http://www.horizoncareservices.com/", "https://www.horizoncareservices.com/wp-content/uploads/2025/11/Horizon-Logo-Excellence-new-logo.png", ""),
    ("Treasure Coast Carpet", "Tequesta, FL", "http://treasurecoastcarpet.com/", "", ""),
    ("Carmine's Restorante", "Restaurant \u00b7 Jupiter", "http://carminescfp.com/", "https://carminescfp.com/wp-content/uploads/2023/02/logo-avada-retro-1.png", ""),
    ("Bradley Molineux", "LPL Securities & Advisory Services", "", "", "772-221-3100"),
]


def _sponsor_worksheet():
    import gspread
    from google.oauth2.service_account import Credentials
    info = json.loads(_SA_JSON)
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    creds = Credentials.from_service_account_info(info, scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(SHEET_ID)
    try:
        ws = sh.worksheet(SPONSOR_TAB)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=SPONSOR_TAB, rows=200, cols=len(SPONSOR_HEADERS))
        ws.update([SPONSOR_HEADERS], "A1")
        seed = [[uuid.uuid4().hex[:8], n, t, u, l, p, i, "TRUE"]
                for i, (n, t, u, l, p) in enumerate(_SPONSOR_SEED, start=1)]
        if seed:
            ws.append_rows(seed, value_input_option="USER_ENTERED")
    return ws


def _sponsor_invalidate():
    with _lock:
        _sponsor_cache["ts"] = 0.0


# ----------------------------------------------------------------------------
# Pickup Game Player Survey — live results
# ----------------------------------------------------------------------------
# Reads the Google Form's linked "responses" spreadsheet and tallies the two
# choices for the public results page (/survey-results).
#
# The form is anonymous, so this sheet has NO names or emails in it — only a
# timestamp and each person's selected option. The responses-sheet ID is built
# in below (just like TEAMS_SHEET_ID / ROSTER_SHEET_ID / CONTROL_SHEET_ID — an
# ID is not a secret; access is granted by *sharing* the sheet with the service
# account, Viewer is enough). Override with SURVEY_SHEET_ID in Render if it ever
# moves. If the sheet isn't reachable yet, survey_is_configured() stays usable
# and the page shows a friendly "results coming soon" message instead of error.
SURVEY_SHEET_ID = os.environ.get(
    "SURVEY_SHEET_ID", "1vM_WC5C_iSjjitGlqlqjcduHnxay1zmQAAhFzaVk1lA"
).strip()
SURVEY_TAB = os.environ.get("SURVEY_TAB", "Form Responses 1").strip()

# Friendly labels shown on the bars. These are display text only — the tally
# itself classifies each answer by meaning (see _survey_bucket), so Tom can
# reword the form's options without the totals ever drifting.
SURVEY_OPTIONS = [
    {"key": "fewer", "label": "Fewer players per team (8–9)",
     "blurb": "More games on more fields"},
    {"key": "more", "label": "More players per team (12–13)",
     "blurb": "Fewer games on fewer fields"},
]

_survey_cache = {"data": None, "ts": 0.0}
_SURVEY_TTL = 60  # seconds — short so the page feels live as votes come in

_SURVEY_SMALL_RE = re.compile(r"8\s*(?:or|to|-|,)?\s*9")
_SURVEY_BIG_RE = re.compile(r"12\s*(?:or|to|-|,)?\s*13")


def survey_is_configured():
    return bool(SURVEY_SHEET_ID and _SA_JSON)


def _survey_bucket(text):
    """Classify one response as 'fewer', 'more' or 'other'.

    Robust to wording changes: it first looks for the plain phrases
    'fewer players' / 'more players', and otherwise falls back to whichever team
    size (8-9 vs 12-13) the sentence mentions first — which is always the option
    the person picked. So the option text can be edited in the form without the
    totals breaking."""
    t = str(text or "").lower().replace("–", "-").replace("—", "-")
    has_more = "more players" in t
    has_fewer = "fewer players" in t
    if has_fewer and not has_more:
        return "fewer"
    if has_more and not has_fewer:
        return "more"
    small = _SURVEY_SMALL_RE.search(t)
    big = _SURVEY_BIG_RE.search(t)
    if small and big:
        return "fewer" if small.start() <= big.start() else "more"
    if small:
        return "fewer"
    if big:
        return "more"
    return "other"


def _survey_worksheet():
    import gspread
    from google.oauth2.service_account import Credentials
    info = json.loads(_SA_JSON)
    scopes = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
    creds = Credentials.from_service_account_info(info, scopes=scopes)
    gc = gspread.authorize(creds)
    sh = gc.open_by_key(SURVEY_SHEET_ID)
    try:
        return sh.worksheet(SURVEY_TAB)
    except Exception:
        return sh.get_worksheet(0)  # fall back to the first tab if renamed


def _empty_survey(configured):
    return {"configured": configured, "total": 0, "other": 0,
            "last_response": None, "tie": False,
            "options": [dict(o, count=0, pct=0) for o in SURVEY_OPTIONS]}


def survey_results():
    """Live tally of the Pickup Game Player Survey, shaped for the results page.

    Degrades gracefully: if the sheet isn't configured or a refresh fails, the
    last good numbers are reused (or an 'empty' result is returned) so the page
    never shows an error to the public."""
    now = time.time()
    with _lock:
        if _survey_cache["data"] is not None and now - _survey_cache["ts"] < _SURVEY_TTL:
            return _survey_cache["data"]

    if not survey_is_configured():
        return _empty_survey(False)

    try:
        rows = _survey_worksheet().get_all_values()
        counts = {"fewer": 0, "more": 0}
        other = 0
        last_response = None
        # Skip the header row; classify every response. The answer sits in
        # column B, but we join columns B+ so any extra columns can't trip us up.
        for row in rows[1:]:
            answer = " ".join(c for c in row[1:] if c).strip()
            if not answer:
                continue
            bucket = _survey_bucket(answer)
            if bucket == "other":
                other += 1
            else:
                counts[bucket] += 1
            if row and row[0].strip():
                last_response = row[0].strip()  # column A = Google's timestamp
        total = counts["fewer"] + counts["more"]
        data = {
            "configured": True,
            "total": total,
            "other": other,
            "last_response": last_response,
            "tie": total > 0 and counts["fewer"] == counts["more"],
            "options": [
                dict(o, count=counts.get(o["key"], 0),
                     pct=(round(100 * counts.get(o["key"], 0) / total) if total else 0))
                for o in SURVEY_OPTIONS
            ],
        }
        with _lock:
            _survey_cache["data"] = data
            _survey_cache["ts"] = now
        return data
    except Exception:
        # Keep showing the last good numbers if a refresh ever fails.
        return _survey_cache["data"] or _empty_survey(True)


# The tab is being renamed from "Sponsor ..." to "Patron ...". The site looks
# for the new name first and falls back to the old one, so it keeps working
# before and after the tab is renamed in Google Sheets.
SPONSOR_FORM_TAB = "Patron Form Responses"
SPONSOR_FORM_TAB_OLD = "Sponsor Form Responses"


def _sponsor_form_ws():
    """The patron form tab, under its new name or (if not renamed yet) its
    old one. Raises if neither can be opened."""
    sh = _control_sheet(readonly=True)
    try:
        return sh.worksheet(SPONSOR_FORM_TAB), SPONSOR_FORM_TAB
    except Exception:
        return sh.worksheet(SPONSOR_FORM_TAB_OLD), SPONSOR_FORM_TAB_OLD


def _sponsor_web_url(raw):
    """A sponsor's website as a safe, clickable link. Adds https:// when the
    sponsor typed a bare domain, and drops anything that points at a Google
    Sheet/Doc (a private link must never be shown as 'Visit website')."""
    u = str(raw or "").strip()
    if not u:
        return ""
    low = u.lower()
    if "docs.google.com" in low or "drive.google.com" in low:
        return ""
    if not re.match(r"^[a-z][a-z0-9+.-]*://", low):
        u = "https://" + u.lstrip("/")
    return u


def _sponsor_key(url):
    """'http://www.Example.com/path/' -> 'example.com/path' (for matching)."""
    u = re.sub(r"^[a-z][a-z0-9+.-]*://", "", str(url or "").strip().lower())
    u = re.sub(r"^www\.", "", u).split("?")[0].split("#")[0].rstrip("/")
    return u


def _builtin_logos():
    """website -> logo, from the logos the site already had for these sponsors
    (the built-in list). Used only when the sheet row has no logo of its own."""
    out = {}
    for _n, _t, u, logo, _p in _SPONSOR_SEED:
        k = _sponsor_key(u)
        if k and logo:
            out[k] = _img_url(_LEGACY_LOGO_FIX.get(logo, logo))
    return out


def _form_sponsors(rows):
    """Turn the raw Sponsor Form Responses rows into homepage sponsors.

    A sponsor shows ONLY when its 'Website Enabled' box is checked. Order is
    the 'Sort Order' column (lowest first); rows with no number keep sheet
    order, after the numbered ones."""
    if not rows:
        return []
    head = [str(h or "").strip().lower() for h in rows[0]]

    def col(*names, prefix=False):
        for i, h in enumerate(head):
            for n in names:
                if h == n or (prefix and h.startswith(n)):
                    return i
        return -1

    c_name = col("business or individual", prefix=True)
    c_tag = col("businesstag", "business tag", prefix=True)
    c_url = col("website url")
    c_logo = col("website logo url")
    c_logo0 = col("logo url")
    c_phone = col("phone")
    c_order = col("sort order")
    c_on = col("website enabled", "website enable")
    if c_name < 0 or c_on < 0:
        return []

    def cell(r, i):
        return str(r[i]).strip() if 0 <= i < len(r) else ""

    fallback_logos = _builtin_logos()
    out = []
    for pos, r in enumerate(rows[1:]):
        name = " ".join(cell(r, c_name).replace("\n", " ").split()).strip(" ,")
        if not name or not _is_true(cell(r, c_on)):
            continue
        order = cell(r, c_order)
        url = _sponsor_web_url(cell(r, c_url))
        logo = _img_url(cell(r, c_logo) or cell(r, c_logo0))
        if not logo:
            logo = fallback_logos.get(_sponsor_key(url), "")
        out.append({
            "n": name,
            "t": " ".join(cell(r, c_tag).split()),
            "u": url,
            # the sheet's 'Website Logo URL' first, then the raw form upload, then
            # the logo the site already had; the page shows initials if none loads
            "l": logo,
            "p": cell(r, c_phone),
            "order": int(order) if order.isdigit() else 10 ** 6 + pos,
        })
    out.sort(key=lambda x: x["order"])
    return out


def sponsors():
    """Sponsors for the homepage (n,t,u,l,p), in display order.

    Source of truth: the 'Sponsor Form Responses' tab of the control sheet —
    a sponsor shows when its 'Website Enabled' box is checked. If that tab
    can't be read, fall back to the older admin-managed 'Sponsors' tab, and
    then to the homepage's built-in list (returns [])."""
    now = time.time()
    with _lock:
        if _sponsor_cache["data"] is not None and now - _sponsor_cache["ts"] < _CACHE_TTL:
            return _sponsor_cache["data"]
    try:
        if CONTROL_SHEET_ID and _SA_JSON:
            rows = _sponsor_form_ws()[0].get_all_values()
            out = _form_sponsors(rows)
            with _lock:
                _sponsor_cache["data"] = out
                _sponsor_cache["ts"] = now
            return out
    except Exception:
        pass  # tab missing / Google hiccup -> older list below
    return _admin_sponsors()


def _admin_sponsors():
    """The older admin-managed 'Sponsors' tab (fallback).
    [] if not set up -> homepage falls back to its built-in list."""
    now = time.time()
    with _lock:
        if _sponsor_cache["data"] is not None and now - _sponsor_cache["ts"] < _CACHE_TTL:
            return _sponsor_cache["data"]
    try:
        out = []
        if is_configured():
            ws = _sponsor_worksheet()
            for r in ws.get_all_records(expected_headers=SPONSOR_HEADERS):
                if not _is_true(r.get("active")):
                    continue
                name = str(r.get("name") or "").strip()
                if not name:
                    continue
                out.append({
                    "n": name,
                    "t": str(r.get("tagline") or "").strip(),
                    "u": str(r.get("website") or "").strip(),
                    "l": _img_url(_LEGACY_LOGO_FIX.get(str(r.get("logo") or "").strip(), str(r.get("logo") or ""))),
                    "p": str(r.get("phone") or "").strip(),
                    "order": _to_int(r.get("order")),
                })
            out.sort(key=lambda s: s["order"])
        with _lock:
            _sponsor_cache["data"] = out
            _sponsor_cache["ts"] = now
        return out
    except Exception:
        return _sponsor_cache["data"] or []


def sponsor_sheet_link():
    """(url, tab name) for the patron form tab of the control sheet - the one
    place patrons are managed. The name is whichever one the tab has right now
    (new 'Patron ...' or old 'Sponsor ...'). Falls back to the spreadsheet
    itself if the tab can't be looked up (the board member just clicks the tab)."""
    base = "https://docs.google.com/spreadsheets/d/%s/edit" % CONTROL_SHEET_ID
    try:
        if CONTROL_SHEET_ID and _SA_JSON:
            ws, name = _sponsor_form_ws()
            return "%s#gid=%s" % (base, ws.id), name
    except Exception:
        pass
    return base, SPONSOR_FORM_TAB


def sponsor_sheet_url():
    return sponsor_sheet_link()[0]


# ---------------------------------------------------------------------------
# REGISTERED MEMBERS  (public "am I signed up for this season?" list)
# ---------------------------------------------------------------------------
# Reads the Membership Matrix on the registration spreadsheet - a different
# workbook from the website content sheet, so it needs its own id and the
# service account must be given read access to it.
#
# One column per season. A member counts as registered for a season when that
# season's cell carries a mark:
#
#     NEW      joined that year          -> New Member
#     X        renewed that year         -> Renewing Member
#     85+5     courtesy membership       -> 85+5 Courtesy Member
#
# A blank cell means not registered for that season, and that member simply
# does not appear. Nothing here ever says who has *not* signed up or who still
# owes money - chasing payment is the treasurer's private job.

REGISTRATION_SHEET_ID = os.environ.get("REGISTRATION_SHEET_ID", "").strip()
MEMBERSHIP_MATRIX_TAB = os.environ.get("MEMBERSHIP_MATRIX_TAB", "Membership Matrix").strip()

MATRIX_TARGET_SEASON_CELL = "B1"   # "Target Season >>>" - the season in focus
MATRIX_HEADER_SCAN_ROWS = 20       # how far down to look for the header row

_matrix_cache = {"data": None, "ts": 0.0}
_MATRIX_TTL = 300                  # 5 min, same as the other public readers

CATEGORY_LABELS = {
    "new": "New Member",
    "renewing": "Renewing Member",
    "85+5": "85+5 Courtesy Member",
}


def registered_members_is_configured():
    return bool(_registration_sheet_id() and _SA_JSON)


def _registration_sheet_id():
    """Id of the registration spreadsheet, from Render or Website Controls.

    Accepts a full Google Sheets address as well as a bare id, because pasting
    the whole address out of the browser is the obvious thing to do and it is
    unkind to make that a silent failure.
    """
    if REGISTRATION_SHEET_ID:
        return REGISTRATION_SHEET_ID
    try:
        raw = _setting("Registration Sheet ID")
    except Exception:
        return ""
    match = re.search(r"/spreadsheets/d/([a-zA-Z0-9-_]+)", raw)
    return match.group(1) if match else raw


def _open_registration_spreadsheet():
    import gspread
    from google.oauth2.service_account import Credentials

    info = json.loads(_SA_JSON)
    scopes = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
    creds = Credentials.from_service_account_info(info, scopes=scopes)
    gc = gspread.authorize(creds)
    return gc.open_by_key(_registration_sheet_id())


def _matrix_category(mark):
    """Turn a season cell into a membership category, or None if unmarked.

    Tolerates the annotated forms that show up by hand in older seasons, e.g.
    "X(Z)", and is case-insensitive so a typed "new" counts the same as "NEW".
    """
    m = str(mark or "").strip().upper()
    if not m:
        return None
    if m.startswith("85"):
        return "85+5"
    if m == "NEW":
        return "new"
    if m == "X" or m.startswith("X("):
        return "renewing"
    return None


def _matrix_header_row(grid):
    """Index of the row holding the column headings.

    Found by looking for the row that names the columns, rather than assuming a
    fixed row number. The matrix carries a title block, a merged banner and
    blank spacer rows above the headings, and exactly how many is not something
    a public page should depend on - guessing wrong renders an empty list with
    no error to explain it.
    """
    for i, row in enumerate(grid[:MATRIX_HEADER_SCAN_ROWS]):
        cells = [str(c).strip().lower() for c in row]
        if "first name" in cells and "last name" in cells:
            return i
    return -1


def _matrix_snapshot():
    """Parse the whole matrix once: every season and who is in it.

    Returns {"target": season, "seasons": [...], "members": {season: [...]}}.
    Cached for _MATRIX_TTL; the last good snapshot is served on error so a
    Google hiccup never renders the league empty.
    """
    now = time.time()
    with _lock:
        if _matrix_cache["data"] is not None and now - _matrix_cache["ts"] < _MATRIX_TTL:
            return _matrix_cache["data"]

    empty = {"target": "", "seasons": [], "members": {}}

    try:
        if not registered_members_is_configured():
            return empty

        sh = _open_registration_spreadsheet()
        ws = sh.worksheet(MEMBERSHIP_MATRIX_TAB)
        grid = ws.get_all_values()

        header_row = _matrix_header_row(grid)
        if header_row < 0:
            return empty

        headers = [str(h).strip() for h in grid[header_row]]
        lower = [h.lower() for h in headers]

        first_col = lower.index("first name")
        last_col = lower.index("last name")

        # Every four-digit column heading is a season.
        season_cols = [(h, i) for i, h in enumerate(headers) if re.fullmatch(r"(19|20)\d{2}", h)]

        members = {}
        for row in grid[header_row + 1:]:
            first = str(row[first_col]).strip() if len(row) > first_col else ""
            last = str(row[last_col]).strip() if len(row) > last_col else ""
            if not (first or last):
                continue

            for season, col in season_cols:
                if len(row) <= col:
                    continue
                category = _matrix_category(row[col])
                if not category:
                    continue
                members.setdefault(season, []).append({
                    "first": first,
                    "last": last,
                    "name": (first + " " + last).strip(),
                    "category": category,
                    "label": CATEGORY_LABELS[category],
                })

        for season in members:
            members[season].sort(key=lambda m: (m["last"].lower(), m["first"].lower()))

        # Only seasons that actually have members, newest first.
        seasons = sorted(members.keys(), reverse=True)

        target = ""
        try:
            raw = str(ws.acell(MATRIX_TARGET_SEASON_CELL).value or "").strip()
            match = re.search(r"(19|20)\d{2}", raw)
            target = match.group(0) if match else ""
        except Exception:
            target = ""
        if target not in seasons:
            target = seasons[0] if seasons else target

        snapshot = {"target": target, "seasons": seasons, "members": members}
        with _lock:
            _matrix_cache["data"] = snapshot
            _matrix_cache["ts"] = now
        return snapshot

    except Exception:
        return _matrix_cache["data"] or empty


def registered_members_season():
    """The season the page shows by default."""
    return _matrix_snapshot()["target"]


# How many seasons the page offers: the one in focus, plus the one before it.
# The matrix goes back to 2021, but a member checking their own standing only
# needs "the year I'm in" and "the year I'm renewing into" - and a long row of
# buttons is noise on a page whose job is to answer one question.
MATRIX_SEASONS_SHOWN = 2


def registered_members_seasons():
    """Seasons offered on the page, newest first.

    Derived from the target season rather than from whatever the matrix
    happens to contain, so a stray mark in a far-future column can't add a
    button, and the pair rolls forward on its own each year.
    """
    snap = _matrix_snapshot()
    target = str(snap["target"])

    if not target.isdigit():
        return snap["seasons"][:MATRIX_SEASONS_SHOWN]

    wanted = [str(int(target) - i) for i in range(MATRIX_SEASONS_SHOWN)]
    return [s for s in wanted if snap["members"].get(s)]


def registered_members(season=None):
    """Members registered for `season`, alphabetical by last name.

    Returns a list of {"first", "last", "name", "category", "label"}. Only
    first and last name are read - never email, phone or date of birth - so no
    contact details can reach the public page even by accident.
    """
    snap = _matrix_snapshot()
    return snap["members"].get(str(season or "").strip(), [])


# ----------------------------------------------------------------------------
# Game-day cancellation — the board's "call off today's games" switch.
#
# One action does three things: posts the website banner, emails everyone who
# was scheduled to play today, and writes a log row so it can't be sent twice.
#
# Who gets emailed is worked out from the date, so the board never has to say
# what kind of day it is:
#   * League day  — the Control Sheet's Schedule tab says which games are on
#                   today; every player on those teams is notified.
#   * Pickup day  — the published Game Day Teams roster is today's assignment;
#                   every assigned player is notified.
#   * Both        — a day that has each gets both sets, de-duplicated.
#
# Rosters carry names, not addresses, so each name is matched to the master
# roster for an email. Anyone who can't be matched is REPORTED BACK rather than
# dropped silently, so a captain can phone them.
#
# Sending itself is done by a small Apps Script web app running inside a league
# Gmail account (see apps-script/game-cancellation-sender.gs) — the same shape
# as the Email Send Counter. This site never holds a mail password.
# ----------------------------------------------------------------------------
CANCEL_SETTINGS_TAB = "Cancellation Settings"
CANCEL_SETTINGS_HEADERS = ["Setting", "Value", "Notes"]
CANCEL_SETTINGS_SEED = [
    ["Sender URL", "",
     "The .../exec?key=... address of the cancellation sender script. "
     "Until this is filled in, the button posts the banner but sends no email."],
    ["Emails enabled", "Yes",
     "No = post the website banner only and send no email."],
    ["Email cap", "100",
     "A full day's sends for one account (a free Gmail account is about "
     "100). The site asks each account how much it has left; this number is "
     "only used if it cannot ask."],
    ["Overflow sender URL", "",
     "Optional. The .../exec?key=... web address of the SECOND (backup) "
     "account's sender script - NOT its email address. Anyone the main "
     "account cannot take is emailed from here instead of being missed."],
    ["Test mode", "No",
     "Yes = send every email to the test address below instead of to players. "
     "Use this the first time."],
    ["Test address", "", "Where test-mode emails go."],
    ["Always CC", "jssagames@gmail.com",
     "Every cancellation email is also copied (CC) to this address. Leave it "
     "blank for no copy. One address only. Needs the updated sender script "
     "installed in both Gmail accounts (see apps-script/README.md)."],
]

# Used when the settings tab has no "Always CC" row (a tab made before this
# setting existed). Adding the row, even blank, takes over from this.
DEFAULT_CANCEL_CC = "jssagames@gmail.com"

CANCEL_LOG_TAB = "Cancellation Log"
CANCEL_LOG_HEADERS = ["Date", "Sent at", "Sent by", "Games", "Location",
                      "Reason", "Emailed", "Not reached", "Result"]

# ----------------------------------------------------------------------------
# The cancellation email wording — editable by the board, not buried in code
# ----------------------------------------------------------------------------
# This used to be hard-coded here, which made it the one piece of JSSA wording
# the board couldn't fix themselves — every change meant a code edit. It now
# lives in a "Cancellation Email" tab on the control sheet, created with the
# wording below the first time it's needed. Edits apply to the very next
# cancellation (the cache is 30 seconds), and the preview on the Cancel page is
# built by this same code, so what you read there is exactly what goes out.
#
# If the tab is missing, blank or unreachable we fall back to the built-in
# wording. Calling off a game must never fail because a spreadsheet is down.

CANCEL_EMAIL_TAB = "Cancellation Email"
CANCEL_EMAIL_HEADERS = ["Setting", "Value", "Notes"]

CANCEL_WEBSITE_URL = "https://jupiterseniorsoftball.com"

DEFAULT_CANCEL_SUBJECT = "CANCELLED — {when}'s JSSA {games} ({date})"

DEFAULT_CANCEL_BODY = """{WHEN}'S JSSA GAMES HAVE BEEN CANCELLED.

The JSSA games scheduled for {date_long}{at_location} have been cancelled.

Please do not travel to the field.
{reason_block}
This notice has also been posted on our website at: {website}

Jupiter Senior Softball Association"""

_CANCEL_PLACEHOLDER_HELP = (
    "Words in {curly braces} are filled in automatically. "
    "{when} = today / tomorrow — whichever day the games were called off for · "
    "{WHEN} = the same word in capitals, for a heading · "
    "{games} = league games / pickup games / league and pickup games · "
    "{date} = Fri, Oct 30 · {date_long} = Friday, October 30 · "
    "{location} = where the games were · "
    "{at_location} = the same thing with \" at \" in front, or nothing at all "
    "when no location is set · "
    "{reason} = what was typed in the Reason box · "
    "{reason_block} = a blank line then \"Reason: ...\", or nothing at all "
    "when no reason was typed · "
    "{games_list} = the list of today's league games · "
    "{games_block} = a blank line, \"Cancelled games:\" and that list, or "
    "nothing at all when there are no league games · "
    "{website} = " + CANCEL_WEBSITE_URL + ". "
    "Use the _block ones where something is optional — they disappear cleanly "
    "instead of leaving an empty heading behind. "
    "Anything misspelled is left as you typed it so you can spot it in the "
    "preview."
)

CANCEL_EMAIL_SEED = [
    ["Subject", DEFAULT_CANCEL_SUBJECT,
     "The email's subject line. " + _CANCEL_PLACEHOLDER_HELP],
    ["Body", DEFAULT_CANCEL_BODY,
     "The email itself. Press Alt+Enter (Option+Enter on a Mac) to start a "
     "new line inside the cell. " + _CANCEL_PLACEHOLDER_HELP],
    ["", "",
     "Clear a Value cell above to go back to the wording built into the "
     "website. Always check a change on the Cancel Today's Games page before "
     "you need it — the preview there is the real email."],
]

_cancel_email_cache = {"data": None, "ts": 0.0}
_CANCEL_EMAIL_TTL = 30  # short, so an edit applies to the very next cancellation


def cancellation_email_template():
    """{'subject', 'body', 'source'} from the Cancellation Email tab.

    'source' is "sheet" when the wording came from the tab and "built-in" when
    it fell back — the Cancel page shows this, so it's never a mystery which
    one players are about to receive. Falls back when the tab is missing, blank
    or unreachable: calling off a game must never fail because a spreadsheet
    is down."""
    now = time.time()
    with _lock:
        c = _cancel_email_cache
        if c["data"] is not None and now - c["ts"] < _CANCEL_EMAIL_TTL:
            return c["data"]

    out = {"subject": DEFAULT_CANCEL_SUBJECT, "body": DEFAULT_CANCEL_BODY,
           "source": "built-in"}
    try:
        if CONTROL_SHEET_ID and _SA_JSON:
            rows = _control_tab_rows(CANCEL_EMAIL_TAB, CANCEL_EMAIL_HEADERS,
                                     CANCEL_EMAIL_SEED)
            vals = {}
            for r in rows[1:]:
                key = _clean(r[0]).lower() if len(r) > 0 else ""
                # Deliberately NOT _clean()'d — the body's line breaks matter.
                val = str(r[1]) if len(r) > 1 and r[1] is not None else ""
                if key:
                    vals[key] = val
            if vals.get("subject", "").strip():
                out["subject"] = vals["subject"].strip()
                out["source"] = "sheet"
            if vals.get("body", "").strip():
                out["body"] = vals["body"]
                out["source"] = "sheet"
        with _lock:
            _cancel_email_cache["data"] = out
            _cancel_email_cache["ts"] = now
    except Exception:
        pass
    return out


def _fill_template(text, fields):
    """Swap {placeholders} for their values. A placeholder nobody recognises is
    left exactly as typed rather than raising — a misspelling then shows up in
    the preview instead of breaking a cancellation at 7am."""
    out = str(text or "")
    for key, value in fields.items():
        out = out.replace("{%s}" % key, str(value))
    return out


def _tidy_blank_lines(text):
    """Trim trailing spaces, never leave two blank lines in a row, and drop
    blank lines at the very start and end — so the email reads tidily however
    the wording in the sheet happens to be spaced."""
    lines = [ln.rstrip() for ln in str(text or "").split("\n")]
    out = []
    for line in lines:
        if line == "" and out and out[-1] == "":
            continue
        out.append(line)
    while out and out[0] == "":
        out.pop(0)
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out)


_cancel_settings_cache = {"data": None, "ts": 0.0}
_CANCEL_SETTINGS_TTL = 30  # short — a board member may edit it mid-morning


def _control_tab_rows(tab, headers, seed):
    """Read one control-sheet tab, creating it (headers + seed rows) the first
    time. Returns the raw rows, or [] if the sheet isn't reachable."""
    import gspread
    try:
        ws = _control_sheet(readonly=True).worksheet(tab)
        return ws.get_all_values()
    except gspread.WorksheetNotFound:
        sh = _control_sheet(readonly=False)
        ws = sh.add_worksheet(title=tab, rows=200, cols=max(len(headers), 4))
        ws.update([headers] + seed, "A1")
        return [headers] + seed


def _looks_like_one_email(value):
    """True for a single, plain address: no spaces, commas or semicolons."""
    return bool(re.match(r"^[^\s@,;]+@[^\s@,;]+\.[^\s@,;]+$", str(value or "")))


def cancellation_settings():
    """The Cancellation Settings tab as a dict. Fails safe to sensible values
    so the button still posts a banner even if the tab is missing."""
    now = time.time()
    with _lock:
        c = _cancel_settings_cache
        if c["data"] is not None and now - c["ts"] < _CANCEL_SETTINGS_TTL:
            return c["data"]

    out = {"sender_url": "", "overflow_url": "", "cap": 100,
           "emails_enabled": True, "test_mode": False, "test_address": "",
           "cc": DEFAULT_CANCEL_CC}
    try:
        if CONTROL_SHEET_ID and _SA_JSON:
            rows = _control_tab_rows(CANCEL_SETTINGS_TAB,
                                     CANCEL_SETTINGS_HEADERS,
                                     CANCEL_SETTINGS_SEED)
            vals = {}
            for r in rows[1:]:
                key = _clean(r[0]).lower() if len(r) > 0 else ""
                val = _clean(r[1]) if len(r) > 1 else ""
                if key:
                    vals[key] = val
            out["sender_url"] = vals.get("sender url", "")
            out["overflow_url"] = vals.get("overflow sender url", "")
            # A backup that is not a real sender address (e.g. an email address
            # pasted by mistake) must not be counted on. Ignore it, and say so
            # in the log when a cancellation goes out.
            if out["overflow_url"] and sender_url_problem(out["overflow_url"]):
                out["overflow_problem"] = out["overflow_url"]
                out["overflow_url"] = ""
            out["test_address"] = vals.get("test address", "")
            if "always cc" in vals:
                cc = vals["always cc"]
                if cc and not _looks_like_one_email(cc):
                    # Not one real-looking address (two addresses, a typo...).
                    # Better no copy than a message that fails to send.
                    out["cc_problem"] = cc
                    cc = ""
                out["cc"] = cc
            out["emails_enabled"] = _is_true(vals.get("emails enabled", "Yes"))
            out["test_mode"] = _is_true(vals.get("test mode", "No"))
            try:
                cap = int(float(vals.get("email cap", "100") or 100))
                out["cap"] = max(1, cap)
            except (TypeError, ValueError):
                out["cap"] = 100
    except Exception:
        pass

    with _lock:
        _cancel_settings_cache["data"] = out
        _cancel_settings_cache["ts"] = now
    return out


# --- How many people each sender account can reach right now -----------------
# A free Gmail account allows about 100 recipients a day, and the sender script
# also spends one send per message on the copy it keeps for itself. So 100 people
# in 3 messages costs 103 and is refused outright. Instead of trusting a fixed
# number, ask each account what it has left and fill it only that far; whoever
# does not fit goes to the backup account.
SENDER_BATCH_SIZE = 45      # must match BATCH_SIZE in game-cancellation-sender.gs
SENDER_MAX_PER_CALL = 150   # must match MAX_PER_CALL in game-cancellation-sender.gs
_CAPACITY_TTL = 60
_capacity_cache = {}


def _sends_needed(people, cc_extra=0):
    """Daily sends used to email this many people. Each message costs one extra
    for the sender's own copy, and `cc_extra` more when a CC address is added
    (the sender skips the CC when it is the sending account itself)."""
    if people <= 0:
        return 0
    return people + -(-people // SENDER_BATCH_SIZE) * (1 + cc_extra)


def _people_that_fit(remaining, cc_extra=0):
    """The most people one account can email with `remaining` sends left."""
    n = max(0, min(int(remaining), SENDER_MAX_PER_CALL))
    while n > 0 and _sends_needed(n, cc_extra) > remaining:
        n -= 1
    return n


_status_cache = {}


def _sender_status(url, fresh=False):
    """What the sender script says about itself: {'account', 'remaining'} (either
    may be None), or None if it cannot be reached. Cached for a minute so one
    page view doesn't ask the same script several times."""
    import urllib.request
    now = time.time()
    if not fresh:
        with _lock:
            hit = _status_cache.get(url)
            if hit and now - hit[1] < _CAPACITY_TTL:
                return hit[0]
    status = None
    try:
        with urllib.request.urlopen(url, timeout=8) as r:
            data = json.loads(r.read().decode("utf-8"))
        if isinstance(data, dict) and data.get("ok"):
            rem = data.get("remaining_today")
            status = {"account": _clean(data.get("account")).lower() or None,
                      "remaining": int(rem) if rem is not None else None,
                      "error": None}
        elif isinstance(data, dict):
            # The script answered but refused (most often: wrong ?key=).
            status = {"account": None, "remaining": None,
                      "error": _clean(data.get("error")) or "refused"}
    except Exception:
        status = None
    with _lock:
        _status_cache[url] = (status, now)
    return status


def _sender_remaining(url):
    """Sends left today on the account behind this sender URL, or None if it
    cannot be reached (the caller then falls back to the 'Email cap')."""
    st = _sender_status(url, fresh=True)
    return st["remaining"] if st else None


def _sender_account(url):
    """The Gmail address behind this sender URL, or '' if it cannot be told."""
    if not url:
        return ""
    st = _sender_status(url)
    return (st or {}).get("account") or ""


def _sender_problem(url):
    """Why this sender script will not send, in plain words, or '' when it looks
    fine or cannot be asked. 'unauthorized' means the ?key=... on the address does
    not match the SECRET inside the script: every send to it would be refused."""
    if not url:
        return ""
    err = (_sender_status(url) or {}).get("error")
    if not err:
        return ""
    if err == "unauthorized":
        return ('The script answered "unauthorized": the ?key=... on this '
                'address does not match the SECRET inside that script, so it '
                'will refuse to send. Make the two the same (then Deploy '
                '\u2192 Manage deployments \u2192 New version).')
    return "The script answered: %s" % err


def _effective_overflow(settings):
    """(backup_url, same_account). The backup URL to count on, or '' when it
    turns out to be the SAME Gmail account as the main sender: that account has
    only one day's sends, so pointing both rows at it adds no capacity — it used
    to look like 200 sends were available when there were 100."""
    main, backup = settings.get("sender_url"), settings.get("overflow_url")
    if not (main and backup):
        return backup or "", ""
    a, b = _sender_account(main), _sender_account(backup)
    if a and a == b:
        return "", a
    return backup, ""


def _cc_extra(url, cc):
    """1 if a CC to `cc` costs this account an extra send per message, else 0.
    The sender script does not CC an address to itself (it is already the
    "To"), so the main account (jssagames@) pays nothing; the backup pays one.
    If we cannot tell which account this is, assume the CC is sent."""
    if not cc:
        return 0
    return 0 if _sender_account(url).strip().lower() == str(cc).strip().lower() else 1


def sender_capacity(url, cap, fresh=False, cc=""):
    """How many people this sender account can email right now. Asks the account
    how much of its daily limit is left; if it cannot be asked, assumes a
    full day's 'Email cap'. `cc` is the always-CC address, which costs the
    backup account one extra send per message."""
    if not url:
        return 0
    now = time.time()
    key = (url, cc or "")
    if not fresh:
        with _lock:
            hit = _capacity_cache.get(key)
            if hit and now - hit[1] < _CAPACITY_TTL:
                return hit[0]
    remaining = _sender_remaining(url)
    fit = _people_that_fit(cap if remaining is None else remaining,
                           _cc_extra(url, cc))
    with _lock:
        _capacity_cache[key] = (fit, now)
    return fit


def _cancel_log_rows():
    try:
        if not (CONTROL_SHEET_ID and _SA_JSON):
            return []
        return _control_tab_rows(CANCEL_LOG_TAB, CANCEL_LOG_HEADERS, [])
    except Exception:
        return []


def cancellation_already_sent(day=None):
    """The log row for `day` (default today), or None. This is what stops two
    board members from both flipping the switch and double-emailing everyone."""
    day = day or datetime.datetime.now(_EASTERN).date()
    want = day.isoformat()
    for r in _cancel_log_rows()[1:]:
        if len(r) > 0 and _clean(r[0]) == want:
            # Practice runs are recorded but never block the real thing.
            if len(r) > 8 and _clean(r[8]).upper().startswith("TEST"):
                continue
            # Neither does a run that reached nobody. This guard exists to stop
            # players being emailed twice — if not one email got out, there is
            # nothing to protect and blocking a retry only strands the board
            # with a failure they have since fixed.
            try:
                if int(float(_clean(r[6]) or 0)) <= 0:
                    continue
            except (ValueError, TypeError, IndexError):
                pass
            return {"date": want,
                    "sent_at": _clean(r[1]) if len(r) > 1 else "",
                    "sent_by": _clean(r[2]) if len(r) > 2 else "",
                    "games": _clean(r[3]) if len(r) > 3 else "",
                    "location": _clean(r[4]) if len(r) > 4 else "",
                    "reason": _clean(r[5]) if len(r) > 5 else "",
                    "emailed": _clean(r[6]) if len(r) > 6 else "",
                    "missed": _clean(r[7]) if len(r) > 7 else "",
                    "result": _clean(r[8]) if len(r) > 8 else ""}
    return None


def _email_lookup():
    """{lowercased full name: email} from the master roster. Also indexes a
    'first initial + last name' form so a "Bob"/"Robert" style mismatch still
    finds its address when it's unambiguous."""
    exact, loose, ambiguous = {}, {}, set()
    for p in player_directory().get("players", []):
        email = _clean(p.get("email"))
        name = _clean(p.get("name"))
        if not (email and name):
            continue
        exact.setdefault(name.lower(), email)
        parts = name.lower().split()
        if len(parts) >= 2:
            key = parts[0][0] + " " + parts[-1]
            if key in loose and loose[key] != email:
                ambiguous.add(key)     # two J. Smiths — don't guess
            else:
                loose[key] = email
    for key in ambiguous:
        loose.pop(key, None)
    return exact, loose


def _find_email(name, exact, loose):
    n = _clean(name).lower()
    if not n:
        return ""
    if n in exact:
        return exact[n]
    parts = n.split()
    if len(parts) >= 2:
        return loose.get(parts[0][0] + " " + parts[-1], "")
    return ""


def _todays_league_games(day):
    """Today's rows from the Control Sheet schedule, skipping anything already
    played or already called off."""
    out = []
    for g in league_season().get("schedule", []):
        d = _parse_game_date(g.get("date"), day)
        if d != day:
            continue
        if _clean(g.get("status")).lower() in ("final", "cancelled", "canceled"):
            continue
        out.append(g)
    return out


def _league_people(games):
    """Everyone rostered on a team playing today: [{name, team, division,
    is_lead}] where is_lead marks the team's manager."""
    rosters = league_season().get("rosters", {})
    people, seen = [], set()
    for g in games:
        div = g.get("division") or ""
        for team_name in (g.get("home"), g.get("away")):
            team_name = _clean(team_name)
            if not team_name:
                continue
            for team in rosters.get(div, []):
                if _clean(team.get("team")).lower() != team_name.lower():
                    continue
                manager = _clean(team.get("manager")).lower()
                for pl in team.get("players", []):
                    nm = _clean(pl.get("name"))
                    if not nm or nm.lower() in seen:
                        continue
                    seen.add(nm.lower())
                    people.append({"name": nm, "team": team_name,
                                   "division": div,
                                   "is_lead": nm.lower() == manager})
    return people


def _pickup_people(day):
    """Today's assigned pickup players: [{name, team, division, is_lead}],
    is_lead marking captains. Returns ([], '', None) when today isn't a
    published pickup day."""
    try:
        block = game_day_teams(enforce_date_window=False)
    except Exception:
        block = None
    if not block:
        return [], "", None
    try:
        posted = datetime.datetime.strptime(
            _clean(block.get("date")), "%A, %B %d, %Y").date()
    except ValueError:
        return [], "", None
    if posted != day:
        return [], "", None

    people, seen = [], set()
    for fld in block.get("fields", []):
        for side in ("home", "visitor"):
            for pl in fld.get(side, []):
                nm = _clean(pl.get("name"))
                if not nm or nm.lower() in seen:
                    continue
                seen.add(nm.lower())
                people.append({"name": nm, "team": fld.get("name", ""),
                               "division": "", "is_lead": bool(pl.get("captain"))})
    return people, _clean(block.get("park")), block


def todays_cancellation_plan(day=None):
    """Everything the admin page needs to show before anything is sent:

        {'date', 'date_label', 'kind', 'games', 'location', 'people',
         'recipients', 'unmatched', 'over_cap', 'cap', 'settings',
         'already_sent'}

    `recipients` is capped and ordered captains/managers first, so if the cap
    bites, every team still has someone who knows. `unmatched` and `over_cap`
    are the people NOT reached — surfaced on purpose so they can be phoned."""
    day = day or datetime.datetime.now(_EASTERN).date()
    settings = cancellation_settings()

    league_games = _todays_league_games(day)
    league = _league_people(league_games)
    pickup, pickup_park, _block = _pickup_people(day)

    kind = ("BOTH" if (league and pickup)
            else "LEAGUE" if league
            else "PICKUP" if pickup
            else "NONE")

    # Location: the schedule's own Field column for league games, the live
    # pickup venue otherwise. Several distinct fields are all listed.
    places = []
    for g in league_games:
        f = _clean(g.get("field"))
        if f and f not in places:
            places.append(f)
    if pickup:
        venue = pickup_park
        if not venue:
            try:
                venue = pickup_game_venue()
            except Exception:
                venue = ""
        if venue and venue not in places:
            places.append(venue)
    location = " and ".join(places)

    # De-duplicate a player who is on both a league team and today's pickup.
    people, seen = [], set()
    for p in league + pickup:
        key = p["name"].lower()
        if key in seen:
            continue
        seen.add(key)
        people.append(p)

    exact, loose = _email_lookup()
    reachable, unmatched = [], []
    for p in people:
        email = _find_email(p["name"], exact, loose)
        if email:
            reachable.append(dict(p, email=email))
        else:
            unmatched.append(p)

    # Captains and managers first, then everyone else by last name, so the
    # order is stable and the cap never silences a whole team.
    reachable.sort(key=lambda p: (not p["is_lead"],
                                  p["name"].split()[-1].lower(),
                                  p["name"].lower()))

    # How many people the sender account(s) can actually reach right now. With
    # no sender set up yet, show the usual one-account picture.
    backup_url, same_account = _effective_overflow(settings)
    cc = settings.get("cc", "")
    cap = (sender_capacity(settings["sender_url"], settings["cap"], cc=cc)
           if settings["sender_url"] else _people_that_fit(settings["cap"]))
    if backup_url:
        cap += sender_capacity(backup_url, settings["cap"], cc=cc)
    recipients, over_cap = reachable[:cap], reachable[cap:]

    settings = dict(settings,
                    url_problem=sender_url_problem(settings["sender_url"]),
                    same_account=same_account,
                    main_problem=_sender_problem(settings["sender_url"]),
                    backup_problem=_sender_problem(settings["overflow_url"]),
                    main_account=_sender_account(settings["sender_url"]),
                    backup_account=(_sender_account(backup_url)
                                    if backup_url else ""))

    return {
        "date": day,
        "date_label": day.strftime("%A, %B %-d, %Y"),
        "kind": kind,
        "games": league_games,
        "location": location,
        "people": people,
        "recipients": recipients,
        "unmatched": unmatched,
        "over_cap": over_cap,
        "cap": cap,
        "settings": settings,
        "already_sent": cancellation_already_sent(day),
    }


def _cancellation_message(plan, reason, location):
    """The subject and body players receive.

    The wording comes from the "Cancellation Email" tab of the control sheet so
    the board can change it without a code change — see cancellation_email_
    template() for the fallback. Everything here just works out what each
    placeholder stands for today."""
    what = {"LEAGUE": "league games", "PICKUP": "pickup games",
            "BOTH": "league and pickup games"}.get(plan["kind"], "games")
    reason = _clean(reason)
    location = _clean(location)
    when = cancellation_day_word(plan["date"])

    game_lines = []
    for g in plan.get("games") or []:
        bits = [b for b in (_clean(g.get("time")),
                            _clean(g.get("division")),
                            "%s vs %s" % (_clean(g.get("home")),
                                          _clean(g.get("away"))),
                            _clean(g.get("field"))) if b]
        game_lines.append("  - " + " · ".join(bits))
    games_list = "\n".join(game_lines)

    fields = {
        "when": when,
        "WHEN": when.upper(),
        "games": what,
        "date": plan["date"].strftime("%a, %b %-d"),
        "date_long": plan["date_label"],
        "location": location,
        "at_location": (" at " + location) if location else "",
        "reason": reason,
        "reason_block": ("\nReason: %s\n" % reason) if reason else "",
        "games_list": games_list,
        "games_block": ("\nCancelled games:\n%s\n" % games_list)
                       if games_list else "",
        "website": CANCEL_WEBSITE_URL,
    }

    tpl = cancellation_email_template()
    subject = _fill_template(tpl["subject"], fields).strip()
    body = _tidy_blank_lines(_fill_template(tpl["body"], fields))
    return subject, body


def _post_to_sender(url, subject, body, recipients, test_to="", cc=""):
    """Hand one batch to a league account's sender script. Returns a result
    dict — never raises, so a mail problem can't stop the banner going up.
    `cc` is sent only when set; an older sender script simply ignores it."""
    import urllib.request
    message = {
        "subject": subject, "body": body,
        "recipients": recipients, "test_to": test_to,
    }
    if cc:
        message["cc"] = cc
    payload = json.dumps(message).encode("utf-8")
    try:
        req = urllib.request.Request(
            url, data=payload,
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.loads(r.read().decode("utf-8"))
        if not isinstance(data, dict):
            return {"ok": False, "sent": 0, "error": "unexpected reply"}
        data.setdefault("sent", 0)
        return data
    except Exception as e:
        msg = str(e)
        hint = sender_url_problem(url)
        if not hint and "405" in msg:
            hint = ("The address answered but refused to accept a message — "
                    "it is almost always the wrong address. Use the Web app "
                    "URL ending in /exec from Deploy \u2192 Manage deployments.")
        return {"ok": False, "sent": 0,
                "error": msg + ((" — " + hint) if hint else "")}


def _mark_league_games_cancelled(day):
    """Stamp 'Cancelled' on today's games in the schedule so the public
    schedule page shows it too. Best effort — never blocks the notice."""
    try:
        if not (CONTROL_SHEET_ID and _SA_JSON):
            return 0
        rows = [g for g in schedule_games_for_scoring()
                if _parse_game_date(g.get("date"), day) == day
                and _clean(g.get("status")).lower() not in
                    ("final", "cancelled", "canceled")]
        marked = 0
        for g in rows:
            if set_game_score(g["row"], g.get("score_home", ""),
                              g.get("score_away", ""), status="Cancelled"):
                marked += 1
        return marked
    except Exception:
        return 0


def _log_cancellation(plan, reason, location, sent_by, emailed, missed, result):
    try:
        if not (CONTROL_SHEET_ID and _SA_JSON):
            return
        _control_tab_rows(CANCEL_LOG_TAB, CANCEL_LOG_HEADERS, [])
        ws = _control_sheet(readonly=False).worksheet(CANCEL_LOG_TAB)
        ws.append_row([
            plan["date"].isoformat(),
            datetime.datetime.now(_EASTERN).strftime("%-I:%M %p"),
            sent_by or "Admin",
            plan["kind"],
            location,
            reason,
            str(emailed),
            ", ".join(missed) if missed else "",
            result,
        ], value_input_option="USER_ENTERED")
    except Exception:
        pass


def cancellation_day_word(day, today=None):
    """"today", "tomorrow", or the weekday name — for wording that has to read
    right whether the games are called off this morning or the night before."""
    today = today or datetime.datetime.now(_EASTERN).date()
    if day == today:
        return "today"
    if day == today + datetime.timedelta(days=1):
        return "tomorrow"
    return day.strftime("%A")


def send_cancellation(reason, location, sent_by, plan=None, banner_only=False,
                      shutoff=""):
    """Call off a day's games. Posts the website banner, emails the players
    scheduled that day, marks the league games cancelled, and logs it.

    The day comes from `plan` — normally today, but the Cancel page can also
    build a plan for tomorrow, so a washout can be called the afternoon before
    once the pickup sign-ups have closed.

    Returns a summary dict: {'ok', 'emailed', 'missed', 'banner', 'note'}.
    The banner is posted FIRST and independently of email — if mail fails, the
    website still tells people, which is the outcome that matters most."""
    plan = plan or todays_cancellation_plan()
    settings = plan["settings"]
    reason = _clean(reason)
    location = _clean(location) or plan["location"]
    when = cancellation_day_word(plan["date"])

    already = cancellation_already_sent(plan["date"])
    if already:
        return {"ok": False, "emailed": 0, "missed": [], "banner": False,
                "note": "Already sent for %s at %s by %s — nothing was sent "
                        "again." % (plan["date_label"],
                                    already["sent_at"] or "earlier",
                                    already["sent_by"] or "a board member")}

    subject, body = _cancellation_message(plan, reason, location)

    # 1. The website banner — always, first.
    banner_ok = False
    headline = "CANCELLED — no games %s, %s." % (when, plan["date_label"])
    if reason:
        headline += " " + reason
        if not headline.endswith((".", "!", "?")):
            headline += "."
    # Pin the shutoff to the day of the games, so a notice posted the evening
    # before is still up when people check in the morning.
    expires_at, shutoff_fell_back = shutoff_for_new_post(
        shutoff, on_date=plan["date"])
    try:
        add_notice("weather", headline, sent_by or "Admin", expires_at=expires_at)
        banner_ok = True
    except Exception:
        pass

    # 2. The emails.
    emailed, notes = 0, []
    if banner_ok and shutoff_fell_back:
        notes.append("That shutoff time had already passed, so the banner will "
                     "come down at 11:59 PM tonight. You can change it on the "
                     "dashboard.")
    attempted = False        # did we actually reach the sender script?
    send_failures = []       # addresses a failed batch never reached
    addresses = [p["email"] for p in plan["recipients"]]
    if banner_only:
        notes.append("Banner only — no email was sent.")
    elif not settings["emails_enabled"]:
        notes.append('Emails are switched off in the "Cancellation Settings" tab.')
    elif not settings["sender_url"]:
        notes.append('No sender address is set up yet, so no email went out. '
                     'Add one to the "Cancellation Settings" tab.')
    elif not addresses:
        notes.append("Nobody was scheduled %s, so there was no one to email."
                     % when)
    else:
        attempted = True
        test_to = settings["test_address"] if settings["test_mode"] else ""
        if settings.get("overflow_problem"):
            notes.append("The backup account's address in the settings tab is "
                         "not a valid sender address, so only the main "
                         "account was used.")

        # Everyone we have an address for, captains/managers first. Fill the
        # main account only as far as it can really go today; the rest go to
        # the backup account. Anyone neither can take is named afterwards.
        everyone = addresses + [p["email"] for p in plan["over_cap"]]
        cc = settings.get("cc", "")
        cc_kw = {"cc": cc} if cc else {}     # only passed when there is one
        if settings.get("cc_problem"):
            notes.append('The "Always CC" address in the settings tab is not '
                         'a single valid email address, so no copy was sent.')
        main_room = sender_capacity(settings["sender_url"], settings["cap"],
                                    fresh=True, cc=cc)
        backup_url, same_account = _effective_overflow(settings)
        if same_account:
            notes.append("The backup sender address points to the SAME Gmail "
                         "account (%s) as the main sender, so it added no "
                         "extra sends. Point the \"Overflow sender URL\" "
                         "at your other account." % same_account)
        backup_room = (sender_capacity(backup_url, settings["cap"], fresh=True,
                                       cc=cc)
                       if backup_url else 0)
        first, overflow = everyone[:main_room], everyone[main_room:]

        res = _post_to_sender(settings["sender_url"], subject, body,
                              first, test_to, **cc_kw)
        emailed += int(res.get("sent") or 0)

        # Which of the main account's people did NOT get the email? When the
        # sender says exactly who, that list is exact. Only when nothing came
        # back at all (a transport error) do we assume the whole batch missed.
        main_failed = []
        if not test_to and not res.get("ok"):
            if res.get("missed") is not None:
                main_failed = list(res.get("missed") or [])
            elif not int(res.get("sent") or 0):
                main_failed = list(first)
            else:
                notes.append("Some of this batch may not have gone through — "
                             "check the sending account's Sent mail.")

        # The main account refused or ran out part-way: hand those people to
        # the backup account rather than leaving them uninformed.
        backup_list = overflow
        rerouted = 0
        if main_failed and backup_url:
            backup_list = main_failed + overflow
            rerouted = len(main_failed)
        elif main_failed:
            send_failures.extend(main_failed)
        if len(backup_list) > backup_room:
            send_failures.extend(backup_list[backup_room:])
            backup_list = backup_list[:backup_room]

        backup_sent = 0
        if backup_url and backup_list:
            res2 = _post_to_sender(backup_url, subject, body,
                                   backup_list, test_to, **cc_kw)
            backup_sent = int(res2.get("sent") or 0)
            emailed += backup_sent
            if not res2.get("ok"):
                notes.append("Second account problem: %s"
                             % res2.get("error", "unknown"))
                if res2.get("missed") is not None:
                    send_failures.extend(res2.get("missed") or [])
                elif not int(res2.get("sent") or 0):
                    send_failures.extend(backup_list)
            rerouted_ok = bool(rerouted) and bool(res2.get("ok"))
        else:
            rerouted_ok = False
        if not res.get("ok") and not (rerouted_ok and not send_failures):
            notes.append("Email problem: %s" % res.get("error", "unknown"))
        elif rerouted_ok:
            notes.append("The main sending account was full, so %d emails "
                         "went out from the backup account." % rerouted)
        elif backup_sent and not main_failed:
            notes.append("%d email%s went out from the backup account."
                         % (backup_sent, "" if backup_sent == 1 else "s"))
        main_acct = _sender_account(settings["sender_url"])
        backup_acct = _sender_account(backup_url) if backup_url else ""
        if main_acct:
            notes.append("Main sender: %s%s." % (
                main_acct, (" · backup: " + backup_acct) if backup_acct else ""))
        if settings["test_mode"]:
            notes.append("TEST MODE — everything went to %s, not to players."
                         % (settings["test_address"] or "the test address"))
            # A practice run takes the same route as the real send, so it can
            # report what the real send WOULD do — including whether today's
            # remaining quota is enough to cover everyone.
            would = res.get("would_send")
            if would:
                notes.append("Rehearsed the real route for %d player%s."
                             % (int(would), "" if int(would) == 1 else "s"))
            if res.get("warning"):
                notes.append("\u26a0 " + str(res["warning"]))
            elif res.get("remaining") is not None and would:
                notes.append("%s sends left today — enough for all %d."
                             % (res["remaining"], int(would)))

    # 3. Mark the league games cancelled on the schedule. Skipped on a practice
    #    run — a test must never touch the real schedule.
    if plan["games"] and not settings["test_mode"]:
        marked = _mark_league_games_cancelled(plan["date"])
        if marked:
            notes.append("%d game%s marked cancelled on the schedule."
                         % (marked, "" if marked == 1 else "s"))

    # Everyone who will NOT have heard: no address on file, past the cap, or
    # in a batch that failed. Named, so somebody can phone them.
    by_email = {p["email"].lower(): p["name"]
                for p in plan["recipients"] + plan["over_cap"]}
    missed = [p["name"] for p in plan["unmatched"]]
    if not attempted:
        missed += [p["name"] for p in plan["over_cap"]]
    missed += [by_email.get(str(a).lower(), str(a)) for a in send_failures]

    result = "Banner posted" if banner_ok else "BANNER FAILED"
    result += " · %d emailed" % emailed
    if settings["test_mode"]:
        result = "TEST RUN — " + result
    if missed:
        result += " · %d not reached" % len(missed)
    # Record WHY, not just what. Without this the log says "0 emailed" and
    # leaves you guessing between "the box was ticked", "no sender set up" and
    # "the send failed" — the difference that actually matters when nothing
    # arrives. The on-screen note is gone as soon as the page is left.
    if notes:
        result += " — " + " ".join(notes)
    elif not attempted:
        result += " — no email step ran"

    _log_cancellation(plan, reason, location, sent_by, emailed, missed, result)
    _invalidate()
    return {"ok": banner_ok, "emailed": emailed, "missed": missed,
            "banner": banner_ok, "note": " ".join(notes)}


def cancellation_preview(plan=None):
    """The exact banner headline and email that WOULD go out, with the reason
    and location left as markers the page fills in live as they're typed. Built
    by the same code that does the real send, so the preview can never drift
    from what actually gets sent."""
    plan = plan or todays_cancellation_plan()
    subject, body = _cancellation_message(plan, "__REASON__", "__LOCATION__")
    headline = "CANCELLED — no games today, %s. __REASON__" % plan["date_label"]
    return {"subject": subject, "body": body, "headline": headline,
            "source": cancellation_email_template()["source"]}


_CALLED_OFF_PHRASES = (
    "no games", "no game ", "no game.", "no play", "no softball", "unplayable", "not playable",
    "rained out", "rain out", "rainout", "rain-out", "called off", "postponed",
    "not be played", "won't be played", "will not play", "fields are closed", "fields closed",
    "field is closed", "park is closed", "park closed",
)


def notice_is_cancellation(notice):
    """True when the banner notice showing on the site is calling games off.

    Catches both the notice the Cancel Today's Games button writes and anything
    a board member types by hand, so the homepage never advertises "rosters are
    posted" underneath a cancellation."""
    if not notice:
        return False
    text = str(notice.get("message") or "").lower()
    if "cancel" in text:
        return True
    # A game-day (weather) notice often calls games off without the word "cancel",
    # e.g. "No games today. All fields are unplayable." Those count too.
    if str(notice.get("type") or "") == "weather":
        return any(p in text for p in _CALLED_OFF_PHRASES)
    return False


def sender_url_problem(url):
    """A plain-English problem with a sender URL, or "" if it looks usable.

    By far the commonest mistake is pasting the address the BROWSER ends up on
    after testing the script — a script.googleusercontent.com "/macros/echo"
    address. That one answers a read just fine (which is why the browser test
    passes) but refuses a message with "405 Method Not Allowed", so email
    silently never goes out. Worth catching before the button is pressed
    rather than after."""
    u = str(url or "").strip()
    if not u:
        return ""
    low = u.lower()
    path = low.split("?", 1)[0]
    if "googleusercontent.com" in low or "/macros/echo" in path:
        return ('That is the address your browser landed on after you tested '
                'the script — not the script\'s own address. In the script, '
                'choose Deploy \u2192 Manage deployments and copy the Web app '
                'URL that ends in /exec.')
    if not low.startswith("https://"):
        return "The address should start with https://"
    if "script.google.com/macros/" not in low:
        return ('That does not look like an Apps Script address. It should '
                'look like https://script.google.com/macros/s/..../exec')
    if path.endswith("/dev"):
        return ('That is the script\'s private test address (it ends in /dev) '
                'and only works while you are signed in. Use the deployed '
                'address ending in /exec.')
    if not path.endswith("/exec"):
        return "The address should end in /exec, before the ?key= part."
    if "key=" not in low:
        return ('The address is missing the ?key=... part with your secret '
                'phrase on the end.')
    return ""


# ----------------------------------------------------------------------------
# Division Playing Rules — each division writes and keeps its own rules.
#
# One row per division per season on the "DivisionRules" tab. A row is either
#   source = "written"  the rules text itself lives in the `body` cell and the
#                       website renders it as a page, or
#   source = "link"     the rules live in a Google Doc and `url` points at it.
# status is "current" (shown on /playing-rules) or "archived" (kept under
# "Past seasons" so no season's rules are ever lost).
#
# The tab is created and seeded with the Red Division's Winter 2026 rules the
# first time this runs, so Red is a working example the other divisions copy.
# Everything fails safe: with no sheet configured the public pages fall back to
# the built-in Red rules in seeds/.
# ----------------------------------------------------------------------------
RULES_TAB = "DivisionRules"
RULES_HEADERS = ["id", "division", "season", "status", "source", "url", "body",
                 "updated_at", "updated_by"]

# The divisions, in the order they appear on the site.
DIVISIONS = ["Red", "White", "Blue"]

# Google caps a single cell at 50,000 characters. Leave headroom and tell the
# editor plainly rather than silently truncating a season's rules.
RULES_MAX_CHARS = 45000

_SEED_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "seeds")
_RED_SEED_FILE = "red-division-rules-winter-2026.txt"
_RED_SEED_SEASON = "Winter 2026"

_rules_cache = {"data": None, "ts": 0.0}
_RULES_TTL = 60  # seconds — an edit shows on the site within about a minute


def _seed_rules_text():
    """The Red Division's Winter 2026 rules, kept in the repo so the site can
    still show them if Sheets is unreachable. Empty string if the file is gone."""
    try:
        with open(os.path.join(_SEED_DIR, _RED_SEED_FILE), encoding="utf-8") as fh:
            return fh.read().strip()
    except Exception:
        return ""


def division_slug(division):
    """'Red' -> 'red'. The slug used in /playing-rules/<slug> addresses."""
    return "".join(str(division or "").split()).lower()


def _col_letter(n):
    """1 -> A, 26 -> Z, 27 -> AA. Keeps the update range correct if a column is
    ever added to RULES_HEADERS."""
    out = ""
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out = chr(ord("A") + rem) + out
    return out


def _rules_row(rec):
    return {k: str(rec.get(k, "") or "").strip() for k in RULES_HEADERS}


def _rules_worksheet():
    """The DivisionRules tab, seeded with Red's Winter 2026 rules on creation."""
    import gspread
    sh = _open_content_spreadsheet()
    try:
        ws = sh.worksheet(RULES_TAB)
        _ensure_headers(ws, RULES_HEADERS)
        return ws
    except gspread.WorksheetNotFound:
        pass
    ws = sh.add_worksheet(title=RULES_TAB, rows=200, cols=len(RULES_HEADERS))
    ws.update([RULES_HEADERS], "A1")
    body = _seed_rules_text()
    if body:
        ws.append_row([uuid.uuid4().hex[:8], "Red", _RED_SEED_SEASON,
                       "current", "written", "", body,
                       datetime.date.today().isoformat(), "JSSA website"],
                      value_input_option="RAW")
    return ws


def _open_content_spreadsheet():
    import gspread
    from google.oauth2.service_account import Credentials
    info = json.loads(_SA_JSON)
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    creds = Credentials.from_service_account_info(info, scopes=scopes)
    return gspread.authorize(creds).open_by_key(SHEET_ID)


def _rules_invalidate():
    with _lock:
        _rules_cache["data"] = None
        _rules_cache["ts"] = 0.0


def _fallback_rules():
    """What the public pages show when Sheets isn't available: the Red rules
    built into the repo, so the season's rules are never simply missing."""
    body = _seed_rules_text()
    if not body:
        return []
    return [{"id": "seed", "division": "Red", "season": _RED_SEED_SEASON,
             "status": "current", "source": "written", "url": "", "body": body,
             "updated_at": "", "updated_by": ""}]


def list_division_rules():
    """Every row, newest-looking first: current before archived. Admin view."""
    if not is_configured():
        return []
    ws = _rules_worksheet()
    rows = [_rules_row(r) for r in ws.get_all_records(expected_headers=RULES_HEADERS)]
    order = {d: i for i, d in enumerate(DIVISIONS)}
    rows.sort(key=lambda r: (order.get(r["division"], 99),
                             r["status"] != "current", r["season"]))
    return rows


def division_rules():
    """Cached rows for the public pages. Falls back to the built-in Red rules."""
    now = time.time()
    with _lock:
        c = _rules_cache
        if c["data"] is not None and now - c["ts"] < _RULES_TTL:
            return c["data"]
    read_ok = False
    rows = []
    try:
        if is_configured():
            rows = list_division_rules()
            read_ok = True
    except Exception:
        rows, read_ok = [], False
    if not read_ok:
        # No sheet, or it couldn't be read — show the rules built into the repo
        # rather than an empty page. An empty sheet that DID read stays empty:
        # a division that deletes a row means it.
        rows = _fallback_rules()
    with _lock:
        _rules_cache["data"] = rows
        _rules_cache["ts"] = now
    return rows


def current_division_rules(division):
    """The one current row for a division, or None."""
    for r in division_rules():
        if r["division"].lower() == str(division or "").lower() and r["status"] == "current":
            return r
    return None


def find_division_rules(rule_id):
    for r in division_rules():
        if r["id"] == str(rule_id):
            return r
    return None


def _rules_values(fields, rule_id, existing=None):
    """Build a row from a submitted form. A 'link' row keeps no body and a
    'written' row keeps no url, so a row is never ambiguous about where the
    rules actually live."""
    existing = existing or {}
    source = (fields.get("source") or existing.get("source") or "written").strip()
    source = "link" if source == "link" else "written"
    body = (fields.get("body") or "").replace("\r\n", "\n").strip()
    url = (fields.get("url") or "").strip()
    return {
        "id": rule_id,
        "division": (fields.get("division") or existing.get("division") or "").strip(),
        "season": (fields.get("season") or existing.get("season") or "").strip(),
        "status": (fields.get("status") or existing.get("status") or "current").strip(),
        "source": source,
        "url": url if source == "link" else "",
        "body": body if source == "written" else "",
        "updated_at": datetime.date.today().isoformat(),
        "updated_by": (fields.get("updated_by") or "").strip(),
    }


def add_division_rules(fields):
    ws = _rules_worksheet()
    vals = _rules_values(fields, uuid.uuid4().hex[:8])
    if vals["status"] == "current":
        _archive_others(ws, vals["division"], keep_id=None)
    ws.append_row([vals[k] for k in RULES_HEADERS], value_input_option="RAW")
    _rules_invalidate()
    return vals["id"]


def update_division_rules(rule_id, fields):
    ws = _rules_worksheet()
    for i, rec in enumerate(ws.get_all_records(expected_headers=RULES_HEADERS)):
        if str(rec.get("id")) == str(rule_id):
            existing = _rules_row(rec)
            vals = _rules_values(fields, str(rule_id), existing)
            row_no = i + 2
            ws.update([[vals[k] for k in RULES_HEADERS]],
                      "A%d:%s%d" % (row_no, _col_letter(len(RULES_HEADERS)), row_no),
                      value_input_option="RAW")
            break
    _rules_invalidate()


def set_division_rules_status(rule_id, status):
    """Archive a season's rules, or bring an archived season back as current.
    A division has at most one current season, so making one current archives
    whatever was current before."""
    status = "current" if status == "current" else "archived"
    ws = _rules_worksheet()
    col = RULES_HEADERS.index("status") + 1
    target = None
    for i, rec in enumerate(ws.get_all_records(expected_headers=RULES_HEADERS)):
        if str(rec.get("id")) == str(rule_id):
            target = (i + 2, _rules_row(rec))
            break
    if not target:
        return
    row_no, rec = target
    if status == "current":
        _archive_others(ws, rec["division"], keep_id=str(rule_id))
    ws.update_cell(row_no, col, status)
    _rules_invalidate()


def _archive_others(ws, division, keep_id=None):
    """Keep one current season per division."""
    col = RULES_HEADERS.index("status") + 1
    for i, rec in enumerate(ws.get_all_records(expected_headers=RULES_HEADERS)):
        row = _rules_row(rec)
        if (row["division"].lower() == str(division or "").lower()
                and row["status"] == "current"
                and (keep_id is None or row["id"] != str(keep_id))):
            ws.update_cell(i + 2, col, "archived")


def start_new_season(rule_id, season, updated_by=""):
    """Copy a season's rules into a new season, archive the old one, and make
    the copy current — the 'copy last season and amend it' workflow."""
    season = str(season or "").strip()
    if not season:
        return None
    ws = _rules_worksheet()
    source_row = None
    for rec in ws.get_all_records(expected_headers=RULES_HEADERS):
        if str(rec.get("id")) == str(rule_id):
            source_row = _rules_row(rec)
            break
    if not source_row:
        return None
    new_id = uuid.uuid4().hex[:8]
    _archive_others(ws, source_row["division"], keep_id=None)
    ws.append_row([new_id, source_row["division"], season, "current",
                   source_row["source"], source_row["url"], source_row["body"],
                   datetime.date.today().isoformat(), str(updated_by or "").strip()],
                  value_input_option="RAW")
    _rules_invalidate()
    return new_id


def delete_division_rules(rule_id):
    ws = _rules_worksheet()
    for i, rec in enumerate(ws.get_all_records(expected_headers=RULES_HEADERS)):
        if str(rec.get("id")) == str(rule_id):
            ws.delete_rows(i + 2)
            break
    _rules_invalidate()


def rules_blocks(body):
    """Turn the editor's plain text into blocks the page can render:
        a line starting with '## '  -> {"h": "Section heading"}
        anything else               -> {"p": "paragraph text"}
    Blank lines separate paragraphs. That's the whole format — deliberately
    small enough to explain in two lines on the edit page."""
    out = []
    for para in _paras(body):
        lines = [ln.strip() for ln in para.split("\n") if ln.strip()]
        buf = []
        for ln in lines:
            if ln.startswith("##"):
                if buf:
                    out.append({"p": " ".join(buf)})
                    buf = []
                out.append({"h": ln.lstrip("#").strip()})
            else:
                buf.append(ln)
        if buf:
            out.append({"p": " ".join(buf)})
    return out


# ----------------------------------------------------------------------------
# Past Seasons archive — a permanent copy of each finished season.
#
# At the end of a season the admin clicks "Save this season". That copies the
# live Schedule (with every score) and the live team rosters into two archive
# tabs on the Control Sheet, each row stamped with a season name such as
# "Fall 2026". The live tabs are never touched. Standings are not stored: they
# are worked out again from the archived scores, exactly as they are for the
# current season, so they can never drift out of step with the games.
#
# The archive tabs deliberately use DIFFERENT column headings from the live
# tabs ("Home"/"Away", not "Home Team"/"Away Team"; "Player", not "Player First
# Name"). The live pages find their tabs by heading, and an archive tab that
# looked like a live one could be picked up in its place.
# ----------------------------------------------------------------------------
ARCHIVE_SCHEDULE_TAB = "Archive Schedule"
ARCHIVE_SCHEDULE_HEADERS = ["Season", "Division", "Date", "Time", "Field",
                            "Home", "Away", "Home Score", "Away Score",
                            "Game Status"]
ARCHIVE_ROSTERS_TAB = "Archive Rosters"
ARCHIVE_ROSTERS_HEADERS = ["Season", "Division", "Team", "Player",
                           "Position", "Manager"]
ARCHIVE_SEASON_MAX = 40

_archive_cache = {"data": None, "ts": 0.0}
_ARCHIVE_TTL = 60  # seconds


def archive_configured():
    return bool(CONTROL_SHEET_ID and _SA_JSON)


def _archive_invalidate():
    with _lock:
        _archive_cache["data"] = None
        _archive_cache["ts"] = 0.0


def clean_season_name(name):
    """Tidy a typed season name ('  Fall   2026 ' -> 'Fall 2026')."""
    return " ".join(str(name or "").split())


def _same_season(a, b):
    return clean_season_name(a).lower() == clean_season_name(b).lower()


def _season_sort_key(name, index):
    """Newest first: by year, then Winter < Spring < Summer < Fall within the
    year; anything unrecognised falls back to the order it was saved in."""
    m = re.search(r"(19|20)\d{2}", name)
    year = int(m.group(0)) if m else 0
    low = name.lower()
    rank = 0
    for i, word in enumerate(("winter", "spring", "summer", "fall")):
        if word in low:
            rank = i + 1
    return (year, rank, index)


def game_sort_key(g):
    """Order games by date, then time of day (9:00 AM before 10:30 AM), then
    division and field. A game with an unreadable date goes last."""
    d = g.get("date", "")
    stamp = None
    for fmt in ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d"):
        try:
            stamp = datetime.datetime.strptime(d.strip(), fmt)
            break
        except ValueError:
            pass
    minutes = 0
    t = g.get("time", "").strip()
    for fmt in ("%I:%M %p", "%I %p", "%H:%M"):
        try:
            tt = datetime.datetime.strptime(t.upper(), fmt)
            minutes = tt.hour * 60 + tt.minute
            break
        except ValueError:
            pass
    return (0 if stamp else 1, stamp or datetime.datetime.max, minutes,
            g.get("division", ""), g.get("field", ""))


def split_schedule(games, today=None):
    """Split a (date-sorted) schedule into (upcoming, done). A game is "done" once it
    has a final score, or the moment its Status calls it off (Cancelled / Postponed /
    Rained out / Suspended), so the Upcoming list only holds games still to be played.
    A game marked just "Rescheduled" stays upcoming until its date passes (its row may
    carry the new date). Everything else, including a past game whose score has not
    been entered yet, stays upcoming. Done games come back newest first, 9:00 before
    10:30 within a day."""
    today = today or datetime.datetime.now(_EASTERN).date()
    upcoming, done = [], []
    for g in games:
        final = g.get("score_home", "") != "" and g.get("score_away", "") != ""
        key = game_sort_key(g)
        past = key[0] == 0 and key[1].date() < today
        status = str(g.get("status") or "").lower()
        off_now = any(w in status for w in ("cancel", "postpone", "rain", "suspend"))
        if final or off_now or (g.get("called_off") and past):
            done.append(g)
        else:
            upcoming.append(g)
    done.sort(key=result_sort_key)
    return upcoming, done


def result_sort_key(g):
    """Results order: the most recent day first, but within a day the earlier
    game first (9:00 AM above 10:30 AM). Unreadable dates go last."""
    unreadable, stamp, minutes, div, field = game_sort_key(g)
    return (unreadable, 0 if unreadable else -stamp.toordinal(), minutes, div, field)


def _archive_replace(sh, title, headers, season, new_rows):
    """Make `season`'s rows in tab `title` exactly `new_rows`, leaving every
    other season alone. The new contents are written in ONE update before any
    old rows are blanked, so a failure part-way can't lose another season."""
    import gspread
    try:
        ws = sh.worksheet(title)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=title, rows=200, cols=len(headers))
    existing = ws.get_all_values()
    width = len(headers)
    kept = []
    for r in existing[1:]:
        r = list(r) + [""] * (width - len(r))
        if not any(str(c).strip() for c in r):
            continue
        if _same_season(r[0], season):
            continue
        kept.append(r[:width])
    out = [list(headers)] + kept + [list(r) for r in new_rows]
    total = len(out)
    blanks = max(0, len(existing) - total)
    out += [[""] * width for _ in range(blanks)]
    if ws.row_count < len(out) + 20:
        ws.resize(rows=len(out) + 50, cols=max(ws.col_count, width))
    ws.update(out, "A1", value_input_option="RAW")


def archive_current_season(season):
    """Copy the live Schedule and rosters into the archive under `season`.
    Saving the same name again refreshes that season (never duplicates it).
    Returns {'games', 'scored', 'players', 'teams'}; raises ValueError with a
    plain-English reason when there is nothing sensible to save."""
    season = clean_season_name(season)
    if not season:
        raise ValueError("Please type a season name, such as Fall 2026.")
    if len(season) > ARCHIVE_SEASON_MAX:
        raise ValueError("That season name is too long. Keep it short, such as Fall 2026.")
    if not archive_configured():
        raise ValueError("The Google Sheet isn't connected, so nothing was saved.")

    # Re-saving "fall 2026" over "Fall 2026" refreshes it under its original
    # spelling rather than renaming it.
    sh = _control_sheet(readonly=False)
    for title in (ARCHIVE_SCHEDULE_TAB, ARCHIVE_ROSTERS_TAB):
        try:
            for row in sh.worksheet(title).get_all_values()[1:]:
                if row and _same_season(row[0], season):
                    season = clean_season_name(row[0])
                    break
        except Exception:
            pass

    # Always archive what is on the sheet right now, not a cached copy.
    started = time.time()
    with _lock:
        _season_cache["ts"] = 0.0
    live = league_season()
    if _season_cache["ts"] < started:
        raise ValueError("Couldn't read the live schedule from Google just now. "
                         "Nothing was saved — please try again in a minute.")
    schedule = live.get("schedule", [])
    rosters = live.get("rosters", {})
    if not schedule and not any(rosters.values()):
        raise ValueError("There is no schedule or roster on the live sheet to save.")

    games = [[season, g["division"], g["date"], g["time"], g["field"],
              g["home"], g["away"], g["score_home"], g["score_away"],
              g["status"]] for g in schedule]
    players = []
    team_count = 0
    for div in ("RED", "WHITE", "BLUE"):
        for t in rosters.get(div, []):
            team_count += 1
            for p in t["players"]:
                players.append([season, div, t["team"], p["name"],
                                p.get("position", ""),
                                "Yes" if p.get("is_manager") else ""])

    _archive_replace(sh, ARCHIVE_SCHEDULE_TAB, ARCHIVE_SCHEDULE_HEADERS, season, games)
    _archive_replace(sh, ARCHIVE_ROSTERS_TAB, ARCHIVE_ROSTERS_HEADERS, season, players)
    _archive_invalidate()
    scored = sum(1 for g in schedule
                 if _parse_score(g["score_home"]) is not None
                 and _parse_score(g["score_away"]) is not None)
    return {"games": len(games), "scored": scored,
            "players": len(players), "teams": team_count}


def delete_archived_season(season):
    """Remove one saved season (for a mistyped name). Live tabs are untouched."""
    season = clean_season_name(season)
    if not season or not archive_configured():
        return False
    sh = _control_sheet(readonly=False)
    _archive_replace(sh, ARCHIVE_SCHEDULE_TAB, ARCHIVE_SCHEDULE_HEADERS, season, [])
    _archive_replace(sh, ARCHIVE_ROSTERS_TAB, ARCHIVE_ROSTERS_HEADERS, season, [])
    _archive_invalidate()
    return True


def _archive_load():
    """Read both archive tabs once and group them by season. Cached briefly;
    a Google hiccup keeps the last good copy. {'order': [names newest first],
    'games': {name: [game]}, 'rosters': {name: {RED/WHITE/BLUE: [team]}}}"""
    now = time.time()
    with _lock:
        if _archive_cache["data"] is not None and now - _archive_cache["ts"] < _ARCHIVE_TTL:
            return _archive_cache["data"]
    empty = {"order": [], "games": {}, "rosters": {}}
    if not archive_configured():
        return empty
    try:
        import gspread
        sh = _control_sheet(readonly=True)

        def rows_of(title, headers):
            try:
                vals = sh.worksheet(title).get_all_values()
            except gspread.WorksheetNotFound:
                return []
            return [list(r) + [""] * (len(headers) - len(r)) for r in vals[1:]
                    if r and str(r[0]).strip()]

        names, games, rosters = [], {}, {}

        def canon(name):
            for n in names:
                if _same_season(n, name):
                    return n
            names.append(clean_season_name(name))
            return names[-1]

        for r in rows_of(ARCHIVE_SCHEDULE_TAB, ARCHIVE_SCHEDULE_HEADERS):
            n = canon(r[0])
            games.setdefault(n, []).append({
                "division": _norm_div(r[1]), "date": _clean(r[2]),
                "dow": _weekday_prefix(r[2]), "time": _clean(r[3]),
                "field": _clean(r[4]), "home": _clean(r[5]), "away": _clean(r[6]),
                "score_home": _clean(r[7]), "score_away": _clean(r[8]),
                "status": _clean(r[9])})
        buckets = {}
        for r in rows_of(ARCHIVE_ROSTERS_TAB, ARCHIVE_ROSTERS_HEADERS):
            n = canon(r[0])
            div = _norm_div(r[1])
            if not div:
                continue
            b = buckets.setdefault(n, {}).setdefault((div, _clean(r[2])), [])
            b.append({"name": _clean(r[3]), "position": _clean(r[4]),
                      "is_manager": bool(_clean(r[5]))})
        for n, teams in buckets.items():
            out = {"RED": [], "WHITE": [], "BLUE": []}
            for (div, team), plist in teams.items():
                plist.sort(key=lambda p: p["name"].split()[-1].lower() if p["name"].split() else "")
                mgr = next((p["name"] for p in plist if p["is_manager"]), "")
                out[div].append({"team": team, "players": plist,
                                 "manager": mgr, "count": len(plist)})
            rosters[n] = out
        for g in games.values():
            g.sort(key=game_sort_key)
        order = [n for _, n in sorted(
            ((_season_sort_key(n, i), n) for i, n in enumerate(names)), reverse=True)]
        data = {"order": order, "games": games, "rosters": rosters}
        with _lock:
            _archive_cache["data"] = data
            _archive_cache["ts"] = now
        return data
    except Exception:
        return _archive_cache["data"] or empty


def archived_seasons():
    """Every saved season, newest first, with simple counts for the pickers."""
    data = _archive_load()
    out = []
    for n in data["order"]:
        games = data["games"].get(n, [])
        teams = data["rosters"].get(n, {"RED": [], "WHITE": [], "BLUE": []})
        out.append({
            "name": n, "games": len(games),
            "scored": sum(1 for g in games
                          if _parse_score(g["score_home"]) is not None
                          and _parse_score(g["score_away"]) is not None),
            "teams": sum(len(v) for v in teams.values())})
    return out


def archived_season(name):
    """One saved season in the same shape the live pages use:
    {'name', 'schedule', 'standings', 'rosters'} — or None if not found."""
    data = _archive_load()
    for n in data["order"]:
        if _same_season(n, name):
            schedule = data["games"].get(n, [])
            return {"name": n, "schedule": schedule,
                    "standings": _standings_from_schedule(schedule),
                    "rosters": data["rosters"].get(
                        n, {"RED": [], "WHITE": [], "BLUE": []})}
    return None


# ----------------------------------------------------------------------------
# Next-season rosters preview — lets the board post the NEXT season's team
# rosters (e.g. Winter) while the current season is still being played.
#   * Lives on its own tab of the control sheet: "Next Season Rosters", with
#     the same columns as the Players tab: Team Name | Player First Name |
#     Player Last Name | Position | Division | Manager (any mark, e.g. "X", in
#     one player's Manager cell per team). The tab is only READ here, and is
#     hidden from the live pages' tab search (see _control_tabs).
#   * The heading ("Winter 2026-27") comes from a "Next Season Name" row on the
#     Site Settings tab; blank falls back to "Next Season".
#   * Empty or missing tab = nothing shown anywhere. Clear the tab (or delete
#     the rows) to take the preview down. Fails safe to None on any error.
# ----------------------------------------------------------------------------
NEXT_SEASON_TAB = "Next Season Rosters"
_next_cache = {"data": None, "ts": 0.0}
_NEXT_TTL = 300  # seconds


def _tidy_name(text):
    """'ricky' -> 'Ricky'. Only fixes a word typed ALL lower case, so names
    like 'McCrave' or 'DeAngelo' are left alone."""
    return " ".join(w.capitalize() if w.islower() else w for w in str(text or "").split())


def next_season_rosters():
    """{'name', 'rosters': {RED/WHITE/BLUE: [{team, players:[{name,is_manager}]}]},
    'teams', 'players'} or None when no next-season roster is posted."""
    now = time.time()
    with _lock:
        if now - _next_cache["ts"] < _NEXT_TTL:
            return _next_cache["data"]
    data = None
    try:
        if CONTROL_SHEET_ID and _SA_JSON:
            sh = _control_sheet(readonly=True)
            rows = sh.worksheet(NEXT_SEASON_TAB).get_all_values()
            hi = None
            for i, r in enumerate(rows):
                low = [_clean(c).lower() for c in r]
                if "team name" in low and "player last name" in low:
                    hi, cols = i, {n: ci for ci, n in enumerate(low) if n}
                    break
            if hi is not None:
                rosters = {"RED": [], "WHITE": [], "BLUE": []}
                bucket, order = {}, []
                for r in rows[hi + 1:]:
                    g = _row_reader(cols)(r)
                    team = g("team name")
                    first, last = _tidy_name(g("player first name")), _tidy_name(g("player last name"))
                    name = (first + " " + last).strip()
                    div = _norm_div(g("division"))
                    if not team or not name or div not in rosters:
                        continue
                    key = (div, team)
                    if key not in bucket:
                        bucket[key] = []
                        order.append(key)
                    bucket[key].append({"name": name, "last": last,
                                        "position": g("position", "pos"),
                                        "is_manager": bool(g("manager"))})
                total = 0
                for (div, team) in order:
                    players = sorted(bucket[(div, team)],
                                     key=lambda p: (p["last"].lower(), p["name"].lower()))
                    total += len(players)
                    rosters[div].append({"team": team, "players": players})
                if total:
                    data = {"name": _setting("Next Season Name") or "Next Season",
                            "rosters": rosters,
                            "teams": sum(len(v) for v in rosters.values()),
                            "players": total}
    except Exception:
        with _lock:
            return _next_cache["data"]  # keep the last good copy on a hiccup
    with _lock:
        _next_cache["data"], _next_cache["ts"] = data, now
    return data


# A preview of next season's SCHEDULE, same idea as next_season_rosters()
# above: posted to its own control-sheet tab while the current season is
# still being played. Delete the tab (or clear the rows) to take it down.
NEXT_SEASON_SCHEDULE_TAB = "Draft 2027 Winter Schedule"
_next_schedule_cache = {"data": None, "ts": 0.0}


def next_season_schedule():
    """{'name', 'games': [game,...]} (same game shape as league_season()'s
    'schedule' entries) or None when no draft schedule is posted."""
    now = time.time()
    with _lock:
        if now - _next_schedule_cache["ts"] < _NEXT_TTL:
            return _next_schedule_cache["data"]
    data = None
    try:
        if CONTROL_SHEET_ID and _SA_JSON:
            sh = _control_sheet(readonly=True)
            rows = sh.worksheet(NEXT_SEASON_SCHEDULE_TAB).get_all_values()
            hi, cols = None, {}
            for i, r in enumerate(rows):
                low = [_clean(c).lower() for c in r]
                if "home team" in low and "away team" in low:
                    hi, cols = i, {n: ci for ci, n in enumerate(low) if n}
                    break
            games = []
            if hi is not None:
                for r in rows[hi + 1:]:
                    g = _row_reader(cols)(r)
                    home = g("home team")
                    away = g("away team")
                    if not (home or away):
                        continue
                    off = _game_called_off(g("status"))
                    game_type = g(GAME_TYPE_COL) or "Regular Season"
                    games.append({
                        "division": _norm_div(g("division")),
                        "date": g("date"), "dow": _weekday_prefix(g("date")),
                        "time": g("time"), "field": g("field"),
                        "home": home, "away": away,
                        "score_home": "" if off else g("score home"),
                        "score_away": "" if off else g("score away"),
                        "status": g("status"), "called_off": off,
                        "umpires": [u for u in (g("umpire 1"), g("umpire 2")) if u],
                        "game_type": game_type,
                        "is_playoff": game_type.strip().lower() == "playoff",
                    })
            if games:
                games.sort(key=game_sort_key)
                data = {"name": _setting("Next Season Name") or "Next Season",
                        "games": games, "count": len(games)}
    except Exception:
        with _lock:
            return _next_schedule_cache["data"]  # keep the last good copy on a hiccup
    with _lock:
        _next_schedule_cache["data"], _next_schedule_cache["ts"] = data, now
    return data


# ----------------------------------------------------------------------------
# Schedule editor — change a game's date, time, field, or teams, or add a game
# in a spare row. Open to any signed-in board member (no separate password).
#
#   * Places a game can be played come from the "Game Fields" tab of the control
#     sheet (created with the four Jupiter Community Park fields and the two
#     Maplewood Park fields the first time it is needed). Add a line there to
#     offer a new place — no code change.
#   * Only the cells that actually changed are written, into that game's own
#     row, so the sheet's formulas keep working.
#   * A game that already has a final score is read-only here (scores are
#     changed on the scoring page).
#   * Every change is logged on a "Schedule Changes" tab: what, from, to, who.
# ----------------------------------------------------------------------------
SCHEDULE_FIELDS_TAB = "Game Fields"
SCHEDULE_FIELDS_HEADERS = ["Field / location", "Notes"]
SCHEDULE_FIELDS_SEED = [
    ["Field 1", "Jupiter Community Park"],
    ["Field 2", "Jupiter Community Park"],
    ["Field 3", "Jupiter Community Park"],
    ["Field 4", "Jupiter Community Park"],
    ["Maplewood Park - East Field", "Maplewood Park"],
    ["Maplewood Park - West Field", "Maplewood Park"],
]
SCHEDULE_STATUSES = ["Scheduled", "Postponed", "Cancelled"]
# A game's type. Blank/missing on the sheet reads as "Regular Season" (so every
# existing schedule row keeps working with no edits needed) — only a playoff
# game needs this column touched. Regular season games keep counting toward the
# standings; "Playoff" games are left out of the standings calculation.
GAME_TYPES = ["Regular Season", "Playoff"]
GAME_TYPE_COL = "game type"
# Volunteer umpires: one row per umpire, an X under each division they may work.
UMPIRES_TAB = "Umpires"
UMPIRES_HEADERS = ["Umpire", "Red", "White", "Blue"]
UMPIRE_COLS = ("umpire 1", "umpire 2")
SCHEDULE_LOG_TAB = "Schedule Changes"
SCHEDULE_LOG_HEADERS = ["Date", "Time", "Division", "Game", "What changed",
                        "From", "To", "Changed by"]

_fields_cache = {"data": None, "ts": 0.0}
_FIELDS_TTL = 60


def game_field_options():
    """The places a game can be played, in the order listed on the Game Fields
    tab. Falls back to the built-in list if the sheet can't be read."""
    now = time.time()
    with _lock:
        if _fields_cache["data"] is not None and now - _fields_cache["ts"] < _FIELDS_TTL:
            return list(_fields_cache["data"])
    names = []
    try:
        if CONTROL_SHEET_ID and _SA_JSON:
            rows = _control_tab_rows(SCHEDULE_FIELDS_TAB, SCHEDULE_FIELDS_HEADERS,
                                     SCHEDULE_FIELDS_SEED)
            for r in rows[1:]:
                v = _clean(r[0]) if r else ""
                if v and v not in names:
                    names.append(v)
    except Exception:
        names = []
    if not names:
        names = [r[0] for r in SCHEDULE_FIELDS_SEED]
    with _lock:
        _fields_cache["data"] = names
        _fields_cache["ts"] = now
    return list(names)


_NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}
_NAME_PARTICLES = {"st", "van", "von", "de", "di", "del", "la", "le", "mc", "mac"}


def last_name_sort_key(name):
    """Sort key putting people in last-name order: 'Bill Smith' -> ('smith', 'bill').
    Ignores a trailing Jr/Sr/III, and keeps a prefix like 'St' or 'Van' with the
    last name ('Chase St James' sorts under S, as 'st james')."""
    words = [w for w in _clean(name).replace(",", " ").split() if w]
    while len(words) > 1 and words[-1].strip(".").lower() in _NAME_SUFFIXES:
        words.pop()
    if not words:
        return ("", "")
    i = len(words) - 1
    while i > 1 and words[i - 1].strip(".").lower() in _NAME_PARTICLES:
        i -= 1
    return (" ".join(words[i:]).lower(), " ".join(words[:i]).lower())


def umpire_options():
    """{'RED': [name, ...], 'WHITE': [...], 'BLUE': [...]} from the Umpires tab.
    An umpire can be on more than one division's list. Empty lists if the tab
    can't be read (the editor then explains how to fill it in)."""
    out = {"RED": [], "WHITE": [], "BLUE": []}
    try:
        if not (CONTROL_SHEET_ID and _SA_JSON):
            return out
        rows = _control_tab_rows(UMPIRES_TAB, UMPIRES_HEADERS, [])
        if not rows:
            return out
        head = [_clean(c).lower() for c in rows[0]]
        for r in rows[1:]:
            name = _clean(r[0]) if r else ""
            if not name:
                continue
            for div in out:
                ci = head.index(div.lower()) if div.lower() in head else None
                mark = _clean(r[ci]).lower() if ci is not None and len(r) > ci else ""
                if mark and mark not in ("no", "n", "0", "false", "-"):
                    if name not in out[div]:
                        out[div].append(name)
        for div in out:
            out[div].sort(key=last_name_sort_key)
    except Exception:
        pass
    return out


def _umpire_sheet():
    """(worksheet, rows, {column name: index}) for the Umpires tab, for writing."""
    if not (CONTROL_SHEET_ID and _SA_JSON):
        raise RuntimeError("the Google Sheet isn't connected")
    _control_tab_rows(UMPIRES_TAB, UMPIRES_HEADERS, [])  # creates it if missing
    ws = _control_sheet(readonly=False).worksheet(UMPIRES_TAB)
    rows = ws.get_all_values()
    head = [_clean(c).lower() for c in rows[0]] if rows else []
    cols = {h.lower(): head.index(h.lower()) for h in UMPIRES_HEADERS[1:]
            if h.lower() in head}
    if len(cols) != 3:
        raise RuntimeError("the Umpires tab needs Red, White and Blue column headings")
    return ws, rows, cols


def _umpire_rows(rows, name):
    """Sheet row numbers (1 = headings) holding this name, ignoring capitals."""
    return [i + 1 for i, r in enumerate(rows)
            if i and r and _clean(r[0]).lower() == name.lower()]


def add_umpire(name, division):
    """Put a name on one division's list. Returns (ok, plain-English message)."""
    name = " ".join(_clean(name).split())
    col = _clean(division).lower()
    if col not in ("red", "white", "blue"):
        return False, "Please choose a division."
    if not name:
        return False, "Please type the umpire's name."
    if len(name) > 60:
        return False, "That name is too long. Please type just the umpire's name."
    label = col.upper()
    try:
        if name.lower() in {u.lower() for u in umpire_options()[label]}:
            return True, "%s is already on the %s list." % (name, label)
        ws, rows, cols = _umpire_sheet()
        found = _umpire_rows(rows, name)
        if found:  # already umpires another division: just mark this one too
            ws.update_cell(found[0], cols[col] + 1, "X")
        else:
            row = [""] * (max(cols.values()) + 1)
            row[0], row[cols[col]] = name, "X"
            # RAW so a name starting with = or + is never run as a formula.
            ws.append_row(row, value_input_option="RAW")
    except Exception as e:
        return False, "Couldn't save: %s" % e
    return True, "%s was added to the %s list." % (name, label)


def remove_umpire(name, division):
    """Take a name off one division's list. Only that division's X is cleared,
    so the name stays on the tab and on any other division's list."""
    name = _clean(name)
    col = _clean(division).lower()
    if col not in ("red", "white", "blue") or not name:
        return False, "Please choose an umpire to remove."
    try:
        ws, rows, cols = _umpire_sheet()
        found = _umpire_rows(rows, name)
        if not found:
            return False, "%s isn't on the list any more." % name
        for row in found:
            ws.update_cell(row, cols[col] + 1, "")
    except Exception as e:
        return False, "Couldn't save: %s" % e
    return True, "%s was removed from the %s list." % (name, col.upper())


# Volunteer-umpire sign-ups from the public form. Kept on their OWN tab so a
# sign-up can never change who the schedule editor offers: the commissioner
# reads this tab, then adds the people he approves to the Umpires tab above.
UMPIRE_SIGNUPS_TAB = "Umpire Sign-Ups"
UMPIRE_SIGNUPS_HEADERS = ["Submitted", "Name", "Phone", "Email", "Red", "White",
                          "Blue", "Position", "Experience", "Availability / notes",
                          "Waiver signed (their word)", "On registered list?",
                          "Accepted Liability Waiver", "Accepted Code of Conduct"]


def _name_key(name):
    return " ".join(re.sub(r"[^a-z ]", "", _clean(name).lower()).split())


def is_registered_member(name):
    """True if `name` matches someone on the current season's registered list.
    Only used to give the commissioner a quick hint on each sign-up: it never
    blocks anyone, because the list can lag behind, or spell a name differently.
    Any trouble reading the list just returns False."""
    try:
        key = _name_key(name)
        if not key or not registered_members_is_configured():
            return False
        season = registered_members_season()
        return any(_name_key(m.get("name")) == key
                   for m in registered_members(season))
    except Exception:
        return False


def add_umpire_signup(f):
    """Append one volunteer-umpire sign-up to the 'Umpire Sign-Ups' tab of the
    private control sheet, creating the tab the first time. Raises if the sheet
    can't be reached so the page can say so instead of pretending it worked."""
    import gspread
    if not (CONTROL_SHEET_ID and _SA_JSON):
        raise RuntimeError("The sign-up sheet isn't connected yet.")
    sh = _control_sheet(readonly=False)
    try:
        ws = sh.worksheet(UMPIRE_SIGNUPS_TAB)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=UMPIRE_SIGNUPS_TAB, rows=500,
                              cols=len(UMPIRE_SIGNUPS_HEADERS))
        ws.update([UMPIRE_SIGNUPS_HEADERS], "A1")
    divs = set(f.get("divisions") or [])
    stamp = datetime.datetime.now(_EASTERN).strftime("%Y-%m-%d %-I:%M %p")
    both_waivers = f.get("waiver_liability") and f.get("waiver_conduct")
    row = [stamp, f["name"], f["phone"], f["email"],
           "X" if "Red" in divs else "", "X" if "White" in divs else "",
           "X" if "Blue" in divs else "", f["position"], f["experience"],
           f["notes"], "Yes" if both_waivers else "No",
           "Yes" if is_registered_member(f["name"]) else "Not found",
           "Yes" if f.get("waiver_liability") else "No",
           "Yes" if f.get("waiver_conduct") else "No"]
    # RAW so a name or note starting with = or + is never run as a formula.
    ws.append_row(row, value_input_option="RAW")


# Who hears about a new umpire sign-up: the commissioner, plus the directors of
# each division the volunteer ticked. The people come from the Board Portal's
# "Board of Directors" list (the one place the board is kept up to date); their
# email addresses come from the member directory, matched by name.
def _first_last(name):
    words = _name_key(name).split()
    return (words[0], words[-1]) if len(words) >= 2 else ("", "")


def board_contacts(board=None, players=None):
    """The active board as [{name, title, email, division, commissioner}].
    `division` is 'Red'/'White'/'Blue' or ''. A person's email is found in the
    member directory by full name; failing that by last name plus the first
    letter of the first name (so 'Richard' still finds 'Richie'), but only when
    that points to exactly one person. No match leaves the email blank."""
    board = board_members() if board is None else board
    players = (player_directory().get("players", [])
               if players is None else players)
    by_full, by_short = {}, {}
    for p in players:
        if not p.get("email"):
            continue
        by_full.setdefault(_name_key(p.get("name")), p)
        f, l = _first_last(p.get("name"))
        if l:
            by_short.setdefault((f[:1], l), []).append(p)

    out = []
    for m in board:
        name = _clean(m.get("name"))
        if not name:
            continue
        hit = by_full.get(_name_key(name))
        if not hit:
            f, l = _first_last(name)
            cands = by_short.get((f[:1], l), [])
            hit = cands[0] if len(cands) == 1 else None
        role = _clean(m.get("role")).split("\u00b7")[0].strip()
        out.append({"name": name, "title": role,
                    "email": _clean(hit.get("email")) if hit else "",
                    "division": _clean(m.get("division")).title(),
                    "commissioner": role.lower() == "commissioner"})
    return out


def umpire_signup_recipients(divisions, contacts):
    """(people, problems) for a sign-up. `people` is [{name, email, why}], one
    entry per person even if they qualify twice. `problems` are plain
    sentences about anyone who should have been included but can't be."""
    people, problems, seen = [], [], set()

    def add(c, why):
        if not _looks_like_one_email(c["email"]):
            problems.append("%s (%s) has no email address in the member "
                            "directory, so was not emailed." % (c["name"], why))
            return
        key = c["email"].lower()
        if key not in seen:
            seen.add(key)
            people.append({"name": c["name"], "email": c["email"], "why": why})

    commissioners = [c for c in contacts if c["commissioner"]]
    if not commissioners:
        problems.append("No active Commissioner was found on the Board of Directors list.")
    for c in commissioners:
        add(c, "Commissioner")
    for d in divisions:
        found = [c for c in contacts if c["division"] == d]
        if not found:
            problems.append("No active %s Division directors were found on the "
                            "Board of Directors list." % d)
        for c in found:
            add(c, "%s Division director" % d)
    return people, problems


def notify_umpire_signup(f):
    """Email the commissioner and the matching division directors about a new
    sign-up, through the same league Gmail sender the cancellations use. Never
    raises: a mail problem must not undo a sign-up that was saved. Returns
    {'ok', 'sent', 'error'}."""
    try:
        if not (CONTROL_SHEET_ID and _SA_JSON):
            return {"ok": False, "sent": 0, "error": "sheet not connected"}
        people, problems = umpire_signup_recipients(
            f["divisions"], board_contacts())
        settings = cancellation_settings()
        urls = [u for u in (settings.get("sender_url"),
                            settings.get("overflow_url")) if u]
        if not urls:
            return {"ok": False, "sent": 0, "error": "no sender configured"}
        if not people:
            return {"ok": False, "sent": 0, "error": "; ".join(problems)}
        divs = ", ".join(f["divisions"])
        lines = ["Someone has volunteered to umpire.", "",
                 "Name:        " + f["name"],
                 "Phone:       " + f["phone"],
                 "Email:       " + f["email"],
                 "Divisions:   " + divs,
                 "Position:    " + f["position"],
                 "Experience:  " + f["experience"],
                 "Notes:       " + (f["notes"] or "(none)"),
                 "Liability Waiver:  accepted on this form",
                 "Code of Conduct:   accepted on this form",
                 "On the registered-members list: " +
                 ("yes" if is_registered_member(f["name"]) else "not found - please check"),
                 "", "To approve them, sign in to the admin page and add their name "
                     "under Umpire List. Every sign-up is also on the Umpire Sign-Ups tab.", "",
                 "Sent to: " + ", ".join("%s (%s)" % (p["name"], p["why"])
                                         for p in people)]
        if problems:
            lines += ["", "PLEASE NOTE:"] + ["- " + p for p in problems]
        subject = "New volunteer umpire: %s (%s)" % (f["name"], divs)
        result = {"ok": False, "sent": 0, "error": "no sender answered"}
        for url in urls:   # main sender first, the backup only if it fails
            result = _post_to_sender(url, subject, "\n".join(lines),
                                     [p["email"] for p in people])
            if result.get("ok") and result.get("sent"):
                break
        return result
    except Exception as e:
        return {"ok": False, "sent": 0, "error": str(e)}


def _ensure_umpire_columns(ws, hi, cols, rows):
    """Add 'Umpire 1' / 'Umpire 2' headers to the right of the Schedule tab's
    header row if they aren't there yet. Returns the updated column map."""
    missing = [c for c in UMPIRE_COLS if c not in cols]
    if not missing:
        return cols
    cols = dict(cols)
    width = max(list(cols.values()) + [len(rows[hi]) - 1]) + 1
    if width + len(missing) > ws.col_count:
        ws.add_cols(width + len(missing) - ws.col_count)
    for name in missing:
        ws.update_cell(hi + 1, width + 1, name.title())
        cols[name] = width
        width += 1
    return cols


def _ensure_game_type_column(ws, hi, cols, rows):
    """Add a 'Game Type' header to the right of the Schedule tab's header row
    if it isn't there yet. Returns the updated column map."""
    if GAME_TYPE_COL in cols:
        return cols
    cols = dict(cols)
    width = max(list(cols.values()) + [len(rows[hi]) - 1]) + 1
    if width + 1 > ws.col_count:
        ws.add_cols(width + 1 - ws.col_count)
    ws.update_cell(hi + 1, width + 1, "Game Type")
    cols[GAME_TYPE_COL] = width
    return cols


def _norm_game_date(text):
    """'10/9/26', '2026-10-19', ... -> '10/19/2026'. None if not a date."""
    d = _parse_game_date(text, datetime.datetime.now(_notice_tz()).date())
    return "%d/%d/%d" % (d.month, d.day, d.year) if d else None


def _norm_game_time(text):
    """'9am', '9:00 am', '13:30' -> '9:00 AM' / '1:30 PM'. None if not a time."""
    t = _clean(text).upper().replace(".", "")
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"(\d)(AM|PM)$", r"\1 \2", t)
    for fmt in ("%I:%M %p", "%I %p", "%H:%M"):
        try:
            d = datetime.datetime.strptime(t, fmt)
            return d.strftime("%I:%M %p").lstrip("0")
        except ValueError:
            pass
    return None


def _schedule_tab():
    """(worksheet, header_row_index, {column: index}, rows) of the Schedule tab."""
    sh = _control_sheet(readonly=False)
    tabs = _control_tabs(sh)
    title, rows, hi, cols = _match_tab(tabs, ["home team", "away team", "status"])
    if title is None:
        raise ValueError("Couldn't find the Schedule tab.")
    return sh.worksheet(title), hi, cols, rows


def schedule_editor_games():
    """Every scheduled game for the editor, in date/time order, each tagged with
    its sheet row. 'played' is True once it has a final score."""
    games = [dict(g, played=(g["score_home"] != "" and g["score_away"] != ""))
             for g in schedule_games_for_scoring()]
    games.sort(key=game_sort_key)
    return games


def schedule_team_options():
    """{'RED': [team, ...], ...} — the team names to offer in the editor."""
    out = {"RED": [], "WHITE": [], "BLUE": []}
    try:
        data = league_season()
        for div in out:
            for t in data.get("teams", {}).get(div, []):
                if t["team"] not in out[div]:
                    out[div].append(t["team"])
            out[div].sort(key=str.lower)
    except Exception:
        pass
    return out


def _log_schedule_change(division, game, what, old, new, changed_by):
    """Append one line to the Schedule Changes tab. Never raises."""
    try:
        if not (CONTROL_SHEET_ID and _SA_JSON):
            return
        _control_tab_rows(SCHEDULE_LOG_TAB, SCHEDULE_LOG_HEADERS, [])
        ws = _control_sheet(readonly=False).worksheet(SCHEDULE_LOG_TAB)
        now = datetime.datetime.now(_notice_tz())
        ws.append_row([now.date().isoformat(), now.strftime("%-I:%M %p"), division,
                       game, what, old, new, changed_by],
                      value_input_option="USER_ENTERED")
    except Exception:
        pass


def schedule_change_log(limit=25):
    """Most recent schedule changes, newest first."""
    try:
        if not (CONTROL_SHEET_ID and _SA_JSON):
            return []
        rows = _control_tab_rows(SCHEDULE_LOG_TAB, SCHEDULE_LOG_HEADERS, [])
        out = []
        for r in rows[1:]:
            if not any(_clean(c) for c in r):
                continue
            vals = [_clean(c) for c in r[:len(SCHEDULE_LOG_HEADERS)]]
            vals += [""] * (len(SCHEDULE_LOG_HEADERS) - len(vals))
            out.append(dict(zip(["date", "time", "division", "game", "what",
                                 "from", "to", "by"], vals)))
        out.reverse()
        return out[:limit]
    except Exception:
        return []


def _validated_game(form, existing=None):
    """Check what the editor submitted. Returns (values, problem) where values
    is {'division','date','time','field','home','away','status'} (normalised)
    and problem is a plain-English reason, or '' when it is fine. Anything the
    game already had is allowed to stay as it is."""
    existing = existing or {}
    f = lambda k: _clean(form.get(k, ""))
    v = {"division": _norm_div(f("division") or existing.get("division", "")),
         "home": f("home"), "away": f("away"),
         "field": f("field"), "status": f("status") or "Scheduled",
         "game_type": f("game_type") or existing.get("game_type") or "Regular Season",
         "umpire1": f("umpire1"), "umpire2": f("umpire2")}
    if not v["division"]:
        return v, "Please choose a division."
    v["date"] = _norm_game_date(f("date"))
    if not v["date"]:
        return v, "That date isn't one I can read. Use a form like 10/19/2026."
    v["time"] = _norm_game_time(f("time"))
    if not v["time"]:
        return v, "That time isn't one I can read. Use a form like 9:00 AM."
    if not v["home"] or not v["away"]:
        return v, "Please choose both teams."
    if v["home"].lower() == v["away"].lower():
        return v, "A team can't play itself — please choose two different teams."
    if not v["field"]:
        return v, "Please choose where the game is played."
    teams = {t.lower() for t in schedule_team_options().get(v["division"], [])}
    for label, name, old in (("home", v["home"], existing.get("home", "")),
                             ("away", v["away"], existing.get("away", ""))):
        if name.lower() not in teams and name != old:
            return v, ("%s isn't a team in the %s Division. Please pick the team "
                       "from the list." % (name, v["division"].title()))
    fields = {x.lower() for x in game_field_options()}
    if v["field"].lower() not in fields and v["field"] != existing.get("field", ""):
        return v, "That place isn't on the Game Fields list. Please pick one from the list."
    if v["status"] not in SCHEDULE_STATUSES:
        return v, "Please choose Scheduled, Postponed or Cancelled."
    if v["game_type"] not in GAME_TYPES:
        return v, "Please choose Regular Season or Playoff."
    if v["umpire1"] and v["umpire1"].lower() == v["umpire2"].lower():
        return v, "Umpire 1 and Umpire 2 can't be the same person."
    approved = {u.lower() for u in umpire_options().get(v["division"], [])}
    for key, label in (("umpire1", "Umpire 1"), ("umpire2", "Umpire 2")):
        name = v[key]
        if name and name.lower() not in approved and name != existing.get(key, ""):
            return v, ("%s isn't on the %s Division umpire list. Please pick from "
                       "the list, or add them on the Umpire List page." % (name, v["division"].title()))
    return v, ""


def _schedule_write(ws, cols, row, updates):
    """Write {column name: value} into one row, only the columns given."""
    import gspread
    data = []
    for name, value in updates.items():
        ci = cols.get(name)
        if ci is None:
            raise ValueError("The Schedule tab has no '%s' column." % name)
        data.append({"range": gspread.utils.rowcol_to_a1(row, ci + 1),
                     "values": [[str(value)]]})
    if data:
        # Typed in the way a person would, so dates and times stay real
        # dates and times in the sheet.
        ws.batch_update(data, raw=False)
    with _lock:
        _season_cache["ts"] = 0.0           # public pages pick it up at once


_GAME_COLS = (("division", "division"), ("date", "date"), ("time", "time"),
              ("field", "field"), ("home", "home team"), ("away", "away team"),
              ("status", "status"), ("game_type", GAME_TYPE_COL),
              ("umpire1", "umpire 1"), ("umpire2", "umpire 2"))


def _same_game_value(key, old, new):
    """Is an edited value the same as what the sheet already holds? Dates and
    times compare as dates and times, so '10/9/2026' and '10/09/2026' match."""
    if key == "date":
        return _norm_game_date(old) == new
    if key == "time":
        return _norm_game_time(old) == new
    return _clean(old) == _clean(new)


def update_schedule_game(row, expected, form, changed_by):
    """Apply the editor's changes to one existing game. `expected` is what the
    page showed (so a row that has since moved or changed is refused).
    Returns (ok, message)."""
    try:
        row = int(row)
        ws, hi, cols, rows = _schedule_tab()
        if row <= hi + 1 or row > len(rows):
            return False, "That game isn't on the schedule any more. Please reload the page."
        g = _row_reader(cols)(rows[row - 1])
        now_has = {"division": _norm_div(g("division")), "date": g("date"),
                   "time": g("time"), "field": g("field"),
                   "home": g("home team"), "away": g("away team"),
                   "status": g("status"),
                   "game_type": g(GAME_TYPE_COL) or "Regular Season",
                   "umpire1": g("umpire 1"), "umpire2": g("umpire 2")}
        for k in ("date", "time", "home", "away"):
            if _clean(expected.get(k)) != now_has[k]:
                return False, ("This game was changed by someone else while you "
                               "were editing. Nothing was saved — please reload.")
        if _parse_score(g("score home")) is not None or _parse_score(g("score away")) is not None:
            return False, ("This game already has a final score, so it can't be "
                           "edited here. Change scores on the scoring page.")
        vals, problem = _validated_game(form, now_has)
        if problem:
            return False, problem
        updates, changes = {}, []
        for key, col in _GAME_COLS:
            old, new = now_has[key], vals[key]
            if not _same_game_value(key, old, new):
                updates[col] = new
                changes.append((key, old, new))
        if not updates:
            return True, "No changes — everything was already as you entered it."
        if any(c in updates for c in UMPIRE_COLS):
            cols = _ensure_umpire_columns(ws, hi, cols, rows)
        if GAME_TYPE_COL in updates:
            cols = _ensure_game_type_column(ws, hi, cols, rows)
        _schedule_write(ws, cols, row, updates)
        label = "%s vs %s" % (now_has["away"], now_has["home"])
        names = {"division": "Division", "date": "Date", "time": "Time",
                 "field": "Field", "home": "Home team", "away": "Visiting team",
                 "status": "Status", "game_type": "Game Type",
                 "umpire1": "Umpire 1", "umpire2": "Umpire 2"}
        for key, old, new in changes:
            _log_schedule_change(vals["division"], label + " (" + now_has["date"] + ")",
                                 names[key], old, new, changed_by)
        return True, "Saved. The website schedule is updated."
    except Exception as e:
        return False, "Couldn't save: %s" % e


def add_schedule_game(form, changed_by):
    """Put a new game into the first spare (empty) row of the Schedule tab.
    Returns (ok, message)."""
    try:
        vals, problem = _validated_game(form)
        if problem:
            return False, problem
        ws, hi, cols, rows = _schedule_tab()
        spare = None
        for idx in range(hi + 1, len(rows)):
            g = _row_reader(cols)(rows[idx])
            if not (g("home team") or g("away team") or g("date") or g("time")
                    or g("division") or g("score home") or g("score away")):
                spare = idx + 1
                break
        if spare is None:
            # Google's API never hands back a tab's trailing all-blank rows, so
            # "every row we were shown has something in it" just means the sheet
            # has no games *beyond* what we already read — not that the tab is
            # literally out of room. The next row past that is always blank.
            spare = len(rows) + 1
            if spare > ws.row_count:
                ws.add_rows(spare - ws.row_count)
        wanted = {col: vals[key] for key, col in _GAME_COLS
                  if col not in UMPIRE_COLS or vals[key]}
        if wanted.get(GAME_TYPE_COL) == "Regular Season":
            del wanted[GAME_TYPE_COL]   # the default — leave the column untouched
        if any(c in wanted for c in UMPIRE_COLS):
            cols = _ensure_umpire_columns(ws, hi, cols, rows)
        if GAME_TYPE_COL in wanted:
            cols = _ensure_game_type_column(ws, hi, cols, rows)
        _schedule_write(ws, cols, spare, wanted)
        _log_schedule_change(vals["division"], "%s vs %s (%s)" % (
            vals["away"], vals["home"], vals["date"]), "Game added", "",
            "%s %s, %s" % (vals["date"], vals["time"], vals["field"]), changed_by)
        return True, "Game added. The website schedule is updated."
    except Exception as e:
        return False, "Couldn't add the game: %s" % e
