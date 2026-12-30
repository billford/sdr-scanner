"""
Last look before publishing, once summarize.py says an incident is accurate.

Decides three things:
- is it news? Only fires, serious crashes, shootings, stabbings, armed incidents and
  road hazards go to Facebook. Everything else stays on the dashboard.
- is it private? Medical calls, domestics, welfare checks and deaths never go to Facebook.
- is it a repeat of an incident we already have?

It also takes private people's names out, for the dashboard as well as Facebook.
"""
import logging
import re

from config import CLAUDE_MODEL
from summarize import get_client

log = logging.getLogger(__name__)

# db post_id values for incidents kept off Facebook.
MINOR = "minor"
PRIVATE = "private"
REPEAT = "repeat"

_KINDS = "FIRE|CRASH|SHOOTING|STABBING|ARMED|HAZARD|OTHER"
_MAX_RECENT = 40

_REVIEW_PROMPT = """\
You are the last editor before a police and fire radio report goes on a public community page. \
You get a post, the rough machine transcript it came from (which often mixes several calls; \
use only the lines about the post's call), and a list of recent reports.

KIND: pick one.
- FIRE: a building, vehicle or outdoor fire that is reported to be burning. Not an alarm, \
burnt food or smoke with no fire.
- CRASH: a crash with a reported injury, rollover, trapped person, pedestrian or cyclist hit, \
vehicle into a building, or a blocked road. A minor crash, or one with no such detail, is OTHER.
- SHOOTING: someone shot, or gunshots reported.
- STABBING: someone stabbed or cut by another person.
- ARMED: someone reported to have a gun, knife or other weapon out, or to be using it on or \
threatening others with it, right now. A spoken threat with no weapon seen is OTHER.
- HAZARD: a danger to the public on or near a road: gas leak, wires down, cave-in, flooding, \
road closed.
- OTHER: anything else, and anything you are unsure about.

PLACE: YES if the post names a street, intersection, highway or named landmark someone could \
find on a map. NO if it only gives a city, a unit or floor number, "Location unknown" or a \
description such as "apartment building" or "near a middle school".

PRIVATE: YES when any of these is true, whatever the KIND:
- someone is dead or may be dead
- it is a dispute or violence between partners, ex-partners, relatives or people who live together
- it is a medical call, overdose, mental health call, self-harm or welfare check. Injuries from \
a fire, crash, shooting or stabbing do not count.
- it involves a sexual offence, or a child as victim or suspect
Otherwise NO.

NAMES: every private person's name or surname in the post itself, exactly as written there, \
separated by semicolons. Ignore names that are only in the transcript. Include a home described by who lives there ("the Smith residence"). Streets, \
businesses, parks, schools and public buildings named after people are not private names. \
Otherwise NONE.

CLEAN: if NAMES is not NONE, the same post without the names, changing nothing else. Otherwise NONE.

SAME_AS: the number of the recent report that is about the same event, or NONE. Transcripts \
garble house numbers and streets, so the same kind of event at a similar-sounding place minutes \
apart is the same event, and so is an update to an earlier report. Two different events on the \
same street are not.

Respond in exactly this format and nothing else:
KIND: <kind>
PLACE: YES or NO
PRIVATE: YES or NO
NAMES: <names or NONE>
CLEAN: <post or NONE>
SAME_AS: <number or NONE>"""

_FORMAT = re.compile(
    rf"KIND:\s*({_KINDS})\s*\n+PLACE:\s*(YES|NO)\s*\n+PRIVATE:\s*(YES|NO)\s*\n+NAMES:\s*(.+?)\s*\n+"
    r"CLEAN:\s*(.+?)\s*\n+SAME_AS:\s*#?(\d+|NONE)\b",
    re.IGNORECASE,
)


def _parse(text: str) -> dict | None:
    match = _FORMAT.search(text)
    if not match:
        return None
    kind, place, private, names, clean, same_as = match.groups()
    return {
        "kind": kind.upper(),
        "place": place.upper() == "YES",
        "private": private.upper() == "YES",
        "names": [] if names.upper() == "NONE" else [n.strip() for n in names.split(";") if n.strip()],
        "clean": "" if clean.upper() == "NONE" else clean,
        "same_as": None if same_as.upper() == "NONE" else int(same_as),
    }


def ask(incident: dict, recent: list[dict]) -> dict | None:
    """Return Claude's answers about an incident, or None if it gave no usable reply."""
    listed = "\n".join(f"{row['id']}: {row['summary']}" for row in recent[:_MAX_RECENT]) or "(none)"
    try:
        msg = get_client().messages.create(
            model=CLAUDE_MODEL,
            max_tokens=500,
            system=_REVIEW_PROMPT,
            messages=[{"role": "user", "content": (
                f"Post: {incident['summary']}\n\nTranscript: {incident['raw_transcript']}\n\n"
                f"Recent reports:\n{listed}"
            )}],
        )
        answer = _parse(msg.content[0].text)
    except Exception as exc:  # pylint: disable=broad-exception-caught
        log.error("Review failed: %s", exc)
        return None
    if answer is None:
        log.error("Review gave no usable answer")
    return answer


def _mentions(text: str | None, names: list[str]) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text or "", re.IGNORECASE) for name in names)


def without_names(incident: dict, answer: dict) -> dict | None:
    """Return the incident with private names removed, or None if one is still there."""
    names = answer["names"]
    cleaned = dict(incident)
    # The model sometimes lists names it only saw in the transcript; leave those posts alone.
    if _mentions(incident["summary"], names):
        if not answer["clean"] or _mentions(answer["clean"], names):
            return None
        cleaned["summary"] = answer["clean"]
    for field in ("location", "type"):
        if _mentions(cleaned.get(field), names):
            cleaned[field] = None
    return cleaned


def keep_off_facebook(answer: dict, recent: list[dict]) -> str | None:
    """Return why an incident stays off Facebook (MINOR, PRIVATE or REPEAT), or None to post it."""
    if answer["private"]:
        return PRIVATE
    earlier = next((row for row in recent if row["id"] == answer["same_as"]), None)
    # An event first heard as something private stays private, but one that sounded
    # minor at first may turn out to be news.
    if earlier and earlier.get("post_id") == PRIVATE:
        return PRIVATE
    if answer["kind"] == "OTHER" or not answer["place"]:
        return MINOR
    if earlier and earlier.get("post_id") != MINOR:
        return REPEAT
    return None
