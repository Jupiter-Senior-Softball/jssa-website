"""
Photo reader
------------
Reads the handwritten totals columns of a paper score sheet from a photo and
turns them into numbers for the game-stats form. It NEVER saves anything: the
numbers are only filled into the form, and the manager checks them and taps
"Save game stats" like always.

Uses the official `anthropic` library. The key is the "Anthropic API Key" row
on the Site Settings tab of the private control sheet (never in this repo).
The photo is sent for reading and is not kept by this website.
"""

import base64
import json
import logging

log = logging.getLogger(__name__)

MODEL = "claude-opus-5-5"
MAX_BYTES = 8 * 1024 * 1024
TYPES = {"image/jpeg": "image/jpeg", "image/jpg": "image/jpeg", "image/png": "image/png"}
FIELDS = ["ab", "r", "h", "b2", "b3", "hr", "rbi", "bb"]
MAX_VALUE = 99

SCHEMA = {
    "type": "object",
    "properties": {
        "rows": {"type": "array", "items": {
            "type": "object",
            "properties": dict(
                {"sheet_row": {"type": "integer"},
                 "sheet_name": {"type": "string"},
                 "written": {"type": "string"},
                 "name": {"type": "string"}},
                **{k: {"type": "integer"} for k in FIELDS},
                unsure={"type": "boolean"}),
            "required": ["sheet_row", "sheet_name", "written", "name"] + FIELDS + ["unsure"],
            "additionalProperties": False}},
        "notes": {"type": "string"},
    },
    "required": ["rows", "notes"],
    "additionalProperties": False,
}


class ReadError(Exception):
    """Something went wrong; the message is safe to show the manager."""


def _prompt(names):
    lines = "\n".join("%d. %s" % (i + 1, n) for i, n in enumerate(names))
    return (
        "This is a photo of a paper softball score sheet. The team's batting order is:\n"
        + lines + "\n\n"
        "Read each of these players' game TOTALS from the PLAYER TOTALS / GAME TOTALS columns. "
        "On a Score Right book the header is: AB, R, H, RBI, BB, SO, E, LOB (in that order). "
        "The photo is often rotated 90 degrees; turn it in your mind so the writing is upright, "
        "and find the header row of the totals columns first. "
        "IMPORTANT: decide each number's column by which HEADER it sits directly under, never by "
        "counting numbers from the left. Many managers write ONLY AB and H and leave R, RBI and "
        "BB empty: if the second number sits under H, it is H, not R. An empty cell means 0. "
        "Some managers write each player's totals as a pair with a dash, like 5-4, in the totals "
        "area: that means AB 5 and H 4 (at-bats, then hits) even when the big handwriting spills "
        "across the lines between columns. Use that reading unless the header positions clearly "
        "say something else. "
        "A number at the bottom of a column is the team total: ignore it. "
        "Also read 2B, 3B and HR only if the sheet has totals for them; otherwise use 0. "
        "Hits can never be more than at-bats; if your reading breaks that, re-check the columns. "
        "Go down the sheet from the top and return one entry for EVERY row that has a player "
        "written on it, in the order printed on the sheet (sheet_row = the row number printed "
        "in the NO. column, starting at 1). For each: 'sheet_name' = the name as handwritten; "
        "'written' = exactly what is handwritten in that row's totals and the header each "
        "number sits under (for example 'AB 4, H 3'); then fill the numbers from it. "
        "'name' = the player from the list above that this row is, matched by the handwritten "
        "name (first name or initial, such as 'Chris' or 'Paul'). If the handwriting is hard to "
        "read, use the row's position: the sheet is usually in the same batting order as the list. "
        "If you truly cannot tell who a row is, put an empty string as the name. "
        "Players sharing a first name (two Mikes) are told apart by batting order. "
        "Never give two sheet rows the same player. "
        "Do NOT add up individual at-bat boxes yourself unless there is no totals column; "
        "if you have to, say so in notes. "
        "If a number is unreadable use -1 and set unsure to true; an empty cell is 0. "
        "Set unsure to true for any row where you are not confident. "
        "Use notes for anything the manager should double-check (short, plain English).")


def _num(r, rec):
    for k in FIELDS:
        v = r.get(k)
        if isinstance(v, bool) or not isinstance(v, int) or v < 0 or v > MAX_VALUE:
            rec[k] = None
            if v == -1 or v is None:
                rec["unsure"] = rec["unsure"] or v == -1
            else:
                rec["unsure"] = True
        else:
            rec[k] = v


def _clean(rows, names, notes):
    by = {n.lower(): n for n in names}
    rows = [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    claimed, leftover, out = set(), [], []
    # First pass: rows the reader matched to a lineup player by name.
    for r in rows:
        name = by.get(str(r.get("name", "")).strip().lower())
        if not name or name in claimed:
            leftover.append(r)
            continue
        claimed.add(name)
        out.append((name, r, False))
    # Second pass: a row whose name couldn't be matched takes the lineup player at
    # the same position, if that player is still unclaimed. Always flagged.
    for r in leftover:
        i = r.get("sheet_row")
        if isinstance(i, int) and not isinstance(i, bool) and 1 <= i <= len(names) and names[i - 1] not in claimed:
            claimed.add(names[i - 1])
            out.append((names[i - 1], r, True))
    result = []
    for name, r, guessed in out:
        rec = {"name": name, "unsure": bool(r.get("unsure")) or guessed,
               "sheet_name": str(r.get("sheet_name", ""))[:40], "written": str(r.get("written", ""))[:60]}
        _num(r, rec)
        if all(rec[k] is None for k in FIELDS):
            continue
        result.append(rec)
    order = {n: i for i, n in enumerate(names)}
    result.sort(key=lambda x: order[x["name"]])
    return {"rows": result, "notes": str(notes or "").strip()[:500]}


def read_sheet(api_key, names, image_bytes, media_type, client=None):
    """Return {"rows": [...], "notes": "..."}; raise ReadError with a friendly message."""
    media_type = TYPES.get((media_type or "").lower())
    if not media_type:
        raise ReadError("Please use a JPEG or PNG photo.")
    if not image_bytes or len(image_bytes) > MAX_BYTES:
        raise ReadError("That photo is too large or empty. Try taking it again.")
    if not names:
        raise ReadError("There is no lineup to match the photo against.")
    import anthropic
    if client is None:
        client = anthropic.Anthropic(api_key=api_key, timeout=90.0, max_retries=1)
    try:
        resp = client.messages.create(
            model=MODEL, max_tokens=16000,
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                              "data": base64.b64encode(image_bytes).decode()}},
                {"type": "text", "text": _prompt(names)}]}],
            output_config={"format": {"type": "json_schema", "schema": SCHEMA}})
    except anthropic.AuthenticationError as e:
        log.warning('photo reader: AuthenticationError: %s', e)
        raise ReadError("The photo reader's key was rejected. Please tell Tom to check the "
                        "Anthropic API Key row on the Site Settings sheet. [ref: key]")
    except anthropic.PermissionDeniedError as e:
        log.warning('photo reader: PermissionDeniedError: %s', e)
        raise ReadError("The photo reader isn't allowed to run (account problem). Please tell Tom. [ref: permission]")
    except anthropic.RateLimitError as e:
        log.warning('photo reader: RateLimitError: %s', e)
        raise ReadError("The photo reader is busy. Please wait a minute and try again. [ref: rate]")
    except anthropic.APIConnectionError as e:
        log.warning('photo reader: APIConnectionError: %s', e)
        raise ReadError("The website couldn't reach the photo reader just now. Please try again in a minute. [ref: connection]")
    except anthropic.APIStatusError as e:
        log.warning('photo reader: APIStatusError %s', e)
        code = getattr(e, "status_code", 0)
        if code == 402 or "credit" in str(e).lower():
            raise ReadError("The photo reader is out of credit. Please tell Tom. [ref: credit]")
        raise ReadError("The photo reader had a problem (code %s). Please try again, "
                        "or type the numbers in. [ref: status %s]" % (code, code))
    if getattr(resp, "stop_reason", "") == "refusal":
        raise ReadError("The photo reader couldn't read that picture. Please type the numbers in.")
    text = next((b.text for b in resp.content if getattr(b, "type", "") == "text"), "")
    try:
        data = json.loads(text)
    except ValueError:
        raise ReadError("The photo reader's answer wasn't usable. Please try again.")
    if not isinstance(data, dict):
        raise ReadError("The photo reader's answer wasn't usable. Please try again.")
    result = _clean(data.get("rows"), names, data.get("notes"))
    if not result["rows"]:
        raise ReadError("I couldn't find the players in that photo. Make sure the whole sheet "
                        "is in the picture, then try again.")
    return result
