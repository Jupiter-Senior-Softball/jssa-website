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
                {"name": {"type": "string"}},
                **{k: {"type": "integer"} for k in FIELDS},
                unsure={"type": "boolean"}),
            "required": ["name"] + FIELDS + ["unsure"],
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
        "Read each of these players' game TOTALS from the totals columns (usually handwritten "
        "in the right margin or in the AB / R / H columns): AB (at-bats), R (runs), H (hits), "
        "RBI, BB (walks). Also read 2B, 3B and HR only if the sheet has totals for them; "
        "otherwise use 0. Match handwritten names to the list by batting order and first name. "
        "The photo may be rotated or at an angle. Do NOT add up individual at-bat boxes "
        "yourself unless there is no totals column; if you have to, say so in notes. "
        "Return one row per player in the list above, using the exact name from the list. "
        "If a number is unreadable or missing use -1 and set unsure to true. "
        "Set unsure to true for any row where you are not confident. "
        "Use notes for anything the manager should double-check (short, plain English).")


def _clean(rows, names, notes):
    by = {n.lower(): n for n in names}
    out, seen = [], set()
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        name = by.get(str(r.get("name", "")).strip().lower())
        if not name or name in seen:
            continue
        seen.add(name)
        rec = {"name": name, "unsure": bool(r.get("unsure"))}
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
        out.append(rec)
    return {"rows": out, "notes": str(notes or "").strip()[:500]}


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
    except anthropic.AuthenticationError:
        raise ReadError("The photo reader's key was rejected. Please tell Tom to check the "
                        "Anthropic API Key row on the Site Settings sheet.")
    except anthropic.PermissionDeniedError:
        raise ReadError("The photo reader isn't allowed to run (account problem). Please tell Tom.")
    except anthropic.RateLimitError:
        raise ReadError("The photo reader is busy. Please wait a minute and try again.")
    except anthropic.APIConnectionError:
        raise ReadError("Couldn't reach the photo reader. Check your signal and try again.")
    except anthropic.APIStatusError as e:
        code = getattr(e, "status_code", 0)
        if code == 402 or "credit" in str(e).lower():
            raise ReadError("The photo reader is out of credit. Please tell Tom.")
        raise ReadError("The photo reader had a problem (code %s). Please try again, "
                        "or type the numbers in." % code)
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
