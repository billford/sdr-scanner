"""
Claude polish step — only called when Ollama has already confirmed a real incident.
Takes the local_summary from classify.py and produces a clean, post-ready summary,
plus a geocoding-ready location string pulled from whatever the dispatcher actually
said ("West 100th Street area", "the Cleveland area", cross streets, etc) rather
than Ollama's rougher local extraction.
"""
import logging
import re
from datetime import datetime
from typing import Optional

import anthropic

from config import ANTHROPIC_API_KEY, CLAUDE_MODEL, COMMUNITY_DESC

log = logging.getLogger(__name__)

_POLISH_PROMPT = """\
You are writing brief, factual posts for a local community scanner page \
covering {community_desc}.

The transcript is rough machine transcription of about a minute of radio. It is often \
garbled and often mixes several unrelated calls. The draft summary was written by a small \
model and is often wrong: check every claim against the transcript and never rely on the draft.

First decide whether the transcript is RELIABLE. Real people live at these addresses, so a \
missed post is much better than a wrong one. Answer YES only when a single call, read on its \
own, clearly states what was reported. Answer NO when:
- you would have to guess what happened, or piece it together from garbled lines
- the story only works by joining details that may belong to different calls
- it is routine radio traffic, a records check or a status update, not an incident

Then produce these things.

1. A clean, concise post.
Format: [HH:MM] [Incident type] — [Location] — [1–2 sentence description]

2. A geocoding-ready location: the most specific place actually mentioned in the \
transcript, written the way you'd type it into a map search (e.g. "West 100th \
Street, Cleveland, OH" or "St Clair Avenue and E 55th Street, Cleveland, OH"). \
Dispatchers describe locations loosely ("west 100th street area", "near the \
Cleveland area", a bare cross street with no house number) — pull out whatever \
real street, intersection, or neighborhood name is there even if it's imprecise. \
Only write NONE if nothing more specific than the general listening area is \
mentioned, or the only "location" given is an internal dispatch code/zone with \
no public meaning.

3. A crisis flag.
Answer YES when the incident involves self-harm, a suicide attempt or threat, or \
a person in crisis who is a danger to themselves — however obliquely the \
transcript puts it ("attempting to jump in front of buses", "threatening to \
jump", "wellness check, party is 10-96 and has a weapon on themselves"). Answer \
NO for everything else, including ordinary medical, psychiatric transport and \
welfare-check calls where no self-harm is indicated.

When CRISIS is YES, write the post above following safe-messaging guidance:
- never describe the method
- keep the location general — a street or neighborhood, never a house number, \
apartment number or intersection
- omit age, sex, clothing and any other identifying detail
- state only that responders assisted someone, and the outcome if known
- neutral and brief; no speculation about motive, no "committed"
- do NOT use the words "suicide", "suicidal", "crisis", "self-harm" or "mental \
health" anywhere in the post, including the incident type. Write the type as \
"Welfare Check" or "Medical Response" and describe it as officers or EMS \
assisting a person.
A safe example: "[18:27] Welfare Check — Downtown Cleveland — Officers and EMS \
responded to assist a person near Rockwell Avenue. The person was taken for \
evaluation."

4. A publish verdict, for the rare case where no safe version is possible — \
graphic death or injury in detail, or sexual assault in detail. Nearly always \
YES; a crisis incident is handled by rewriting it, not by refusing it.

Rules for the post:
- Factual and neutral, like a local news brief
- Never include individual names
- Never speculate beyond what was said
- Describe one call only; leave out any detail that may belong to another call
- A threat, a fear or a question is not an event. Never write that someone was shot, hurt, \
robbed or arrested unless the transcript says it happened; write "threatened to" or "reported"
- Translate 10-codes to plain English
- If no time was mentioned use {time_now}

Respond in exactly this format and nothing else:
RELIABLE: YES or NO
POST: <formatted post>
GEO: <geocoding-ready location, or NONE>
CRISIS: YES or NO
PUBLISH: YES or NO
REASON: <short reason when PUBLISH is NO, otherwise NONE>"""

_CHECK_PROMPT = """\
You are the fact-checker for a public community page that reports police and fire radio \
calls. You get a post and the transcript it came from. The transcript is rough machine \
transcription of about a minute of radio, and usually mixes several unrelated calls.

Real people live at these addresses. A missed post costs nothing; a wrong one can harm them.

Work through this briefly:
1. SPLIT: which lines belong to the call the post is about? Radio codes, new unit numbers, a \
new address or a new topic usually mean a different call.
2. EVENT: quote the words, from that one call, that say the post's main event happened. A \
threat, a wish, "supposed to", "if she had a gun" or a question is not the event happening.
3. DETAILS: do the address, injuries, weapons and arrests in the post all come from that same call?

These are never a reason to say NO: the [HH:MM] time, "Cleveland", "Cleveland area" or \
"Cuyahoga County" (we add them; every feed is local), a vaguer location than the transcript \
gives, or saying units "responded" when they were only dispatched. Everything else still \
counts: a garbled or guessed event, a guessed street, or an outcome nobody stated ("no \
injuries", "resolved", "taken for evaluation") is a NO.

Then finish with exactly one line:
SUPPORTED: YES if the event and every detail are clearly stated in that one call
SUPPORTED: NO if anything is missing, contradicted, garbled, guessed or borrowed from another call"""

_SUPPORTED_LINE = re.compile(r"^\W*SUPPORTED:\W*(YES|NO)\b", re.IGNORECASE | re.MULTILINE)
_RELIABLE_LINE = re.compile(r"^RELIABLE:\s*(YES|NO)\b", re.IGNORECASE | re.MULTILINE)
_POST_LINE = re.compile(r"^POST:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
_GEO_LINE = re.compile(r"^GEO:\s*(.+)$", re.IGNORECASE | re.MULTILINE)
_PUBLISH_LINE = re.compile(r"^PUBLISH:\s*(YES|NO)\b", re.IGNORECASE | re.MULTILINE)
_CRISIS_LINE = re.compile(r"^CRISIS:\s*(YES|NO)\b", re.IGNORECASE | re.MULTILINE)
_REASON_LINE = re.compile(r"^REASON:\s*(.+)$", re.IGNORECASE | re.MULTILINE)

_CLIENT: Optional[anthropic.Anthropic] = None


def get_client() -> anthropic.Anthropic:
    """Return the shared Claude client."""
    global _CLIENT  # pylint: disable=global-statement
    if _CLIENT is None:
        _CLIENT = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY or None)
    return _CLIENT


def _fact_check(summary: str, transcript: str) -> bool:
    """A second, independent look: does one call in the transcript support the whole post?"""
    msg = get_client().messages.create(
        model=CLAUDE_MODEL,
        max_tokens=700,
        system=_CHECK_PROMPT,
        messages=[{"role": "user", "content": f"Post: {summary}\n\nTranscript: {transcript}"}],
    )
    verdicts = _SUPPORTED_LINE.findall(msg.content[0].text)
    return bool(verdicts) and verdicts[-1].upper() == "YES"


def polish(incident: dict) -> dict:
    """
    Refine a locally-classified incident into a polished post.
    Returns the incident dict with updated 'summary' field.
    Falls back to local_summary if API call fails.
    """
    if not ANTHROPIC_API_KEY:
        log.warning("No ANTHROPIC_API_KEY — using local summary as-is")
        return incident

    time_now = datetime.now().strftime("%H:%M")
    user_content = (
        f"Draft summary: {incident.get('local_summary', '')}\n\n"
        f"Original transcript: {incident['raw_transcript']}"
    )

    try:
        client = get_client()
        msg = client.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=400,
            system=_POLISH_PROMPT.format(community_desc=COMMUNITY_DESC, time_now=time_now),
            messages=[{"role": "user", "content": user_content}],
        )
        response_text = msg.content[0].text.strip()
        incident = dict(incident)

        post_match = _POST_LINE.search(response_text)
        geo_match = _GEO_LINE.search(response_text)
        incident["summary"] = post_match.group(1).strip() if post_match else response_text

        # Absent unless the model answered, and callers publish only on True.
        reliable_match = _RELIABLE_LINE.search(response_text)
        if reliable_match:
            incident["reliable"] = (
                reliable_match.group(1).upper() == "YES"
                and _fact_check(incident["summary"], incident["raw_transcript"])
            )

        if geo_match:
            geo = geo_match.group(1).strip()
            if geo.upper() != "NONE":
                incident["geo_location"] = geo

        # Left absent (not True) when the model didn't answer, so callers can
        # tell "judged safe" apart from "never judged" and fall back to rules.
        # Internal metadata only — the word never appears in a published post.
        crisis_match = _CRISIS_LINE.search(response_text)
        if crisis_match:
            incident["crisis"] = crisis_match.group(1).upper() == "YES"

        publish_match = _PUBLISH_LINE.search(response_text)
        if publish_match:
            incident["publishable"] = publish_match.group(1).upper() == "YES"
            reason_match = _REASON_LINE.search(response_text)
            if reason_match and reason_match.group(1).strip().upper() != "NONE":
                incident["publish_note"] = reason_match.group(1).strip()

        log.info("Polished: %s", incident["summary"][:120])
    except Exception as exc:  # pylint: disable=broad-exception-caught
        log.error("Claude polish failed: %s — using local summary", exc)

    return incident
