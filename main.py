#!/usr/bin/env python3
"""
Chagrin Valley Scanner Page — main loop.

Pipeline:
  stream → whisper → keyword_check (free) → ollama_classify (local)
         → claude_polish (API, only on real incidents) → review → post/queue
"""
import logging
import signal
import time
from datetime import datetime, timezone, timedelta

import requests

import db
import capture
import transcribe
import classify
import summarize
import geocode
import moderate
import review
import post
import dashboard
from config import POST_COOLDOWN_MINUTES, POST_MAX_AGE_HOURS, BROADCASTIFY_FEED_URLS

_REPEAT_HOURS = 3  # how far back to look for the same event
_DASHBOARD_INTERVAL = 300  # regenerate and push even when quiet

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("main")

_RUNNING = True


def _handle_signal(_sig, _frame):
    global _RUNNING  # pylint: disable=global-statement
    log.info("Shutting down…")
    _RUNNING = False


def _cooldown_ok(incident_type: str | None) -> bool:
    return not db.posted_within(POST_COOLDOWN_MINUTES, incident_type)


def _handle_post_failure(incident_id: int, exc: Exception) -> None:
    """Decide whether a failed post may be retried, and close it out if not.

    Retrying a post Facebook may already have accepted is what published the
    same incident two and three times: /feed has no idempotency key, so a read
    timeout after delivery is indistinguishable from never sending. Unless we
    know nothing was created, close the incident rather than retry it — a
    missed scanner post is cheaper than a duplicate one.
    """
    # PostFailed carries the verdict; for anything else a bare ConnectionError
    # is the one case we can be sure never reached the far end.
    retryable = getattr(exc, "retryable", isinstance(exc, requests.ConnectionError))
    if retryable:
        log.warning("Post failed for incident #%s (%s) — will retry", incident_id, exc)
        return
    sentinel = "uncertain" if getattr(exc, "maybe_delivered", True) else "rejected"
    log.warning("Post failed for incident #%s (%s) — recording '%s', not retrying",
                incident_id, exc, sentinel)
    db.mark_posted(incident_id, sentinel)


def _flush_unposted() -> None:
    """Drain the unposted queue: drop stale incidents, post at most one fresh one per call."""
    cutoff = datetime.now(timezone.utc) - timedelta(hours=POST_MAX_AGE_HOURS)
    for row in db.unposted_incidents():
        created = datetime.fromisoformat(row["created_at"])
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        if created < cutoff:
            log.info("Dropping stale incident #%d (older than %dh)", row["id"], POST_MAX_AGE_HOURS)
            db.mark_posted(row["id"], "stale")
            continue
        if _cooldown_ok(row.get("incident_type")):
            log.info("Flushing held incident #%d: %s", row["id"], row["summary"][:80])
            incident = {
                "summary": row["summary"],
                "type": row["incident_type"],
                "location": row["location"],
                "time": row["incident_time"],
            }
            try:
                post_id = post.post_incident(incident)
            except requests.RequestException as exc:
                _handle_post_failure(row["id"], exc)
                return
            db.mark_posted(row["id"], post_id)
            return  # one post per flush cycle — drains at ~1/min


def main():
    """Run the scanner pipeline until interrupted."""
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    db.init_db()
    dashboard.generate()
    log.info("Scanner monitor started. Backend: %s | Feeds: %s", post.POST_BACKEND, BROADCASTIFY_FEED_URLS)

    _last_dashboard = time.monotonic()
    chunk_count = 0
    for audio_chunk in capture.stream_chunks_multi(BROADCASTIFY_FEED_URLS):
        if not _RUNNING:
            break

        _flush_unposted()
        chunk_count += 1

        if time.monotonic() - _last_dashboard >= _DASHBOARD_INTERVAL:
            dashboard.generate()
            _last_dashboard = time.monotonic()

        if capture.is_silent(audio_chunk):
            log.debug("Chunk #%d: silent, skipping.", chunk_count)
            continue

        transcript = transcribe.transcribe(audio_chunk)
        if not transcript:
            log.debug("Chunk #%d: empty transcript.", chunk_count)
            continue

        log.info("Chunk #%d: %s", chunk_count, transcript[:100])

        h = db.transcript_hash(transcript)
        if db.chunk_seen(h):
            log.debug("Duplicate chunk, skipping.")
            continue

        # Stage 1: keyword pre-filter (free)
        if not classify.keyword_check(transcript):
            log.info("No incident keywords — skipping Ollama.")
            db.log_chunk(h, had_incident=False)
            continue

        # Stage 2: local Ollama classification (free)
        incident = classify.local_classify(transcript)
        db.log_chunk(h, had_incident=incident is not None)

        if incident is None:
            log.info("Ollama: NO_INCIDENT.")
            continue

        log.info("Ollama confirmed incident: %s", incident.get("local_summary", "")[:80])

        # Stage 3: Claude polish (API — only hits here on real incidents)
        incident = summarize.polish(incident)

        coords = geocode.geocode(incident.get("geo_location") or incident.get("location"))
        if coords:
            incident["lat"], incident["lon"] = coords

        # No verdict (e.g. the API was down) counts as unclear: the only summary left
        # is the small local model's, which is often wrong.
        unclear = incident.get("reliable") is not True
        off_facebook = None
        if not unclear:
            recent = db.accepted_since(_REPEAT_HOURS)
            answer = review.ask(incident, recent)
            cleaned = review.without_names(incident, answer) if answer else None
            if cleaned is None:
                unclear = True  # never reviewed, or a name we couldn't remove
            else:
                incident = cleaned
                off_facebook = review.keep_off_facebook(answer, recent)
        incident["hidden"] = unclear

        incident_id = db.save_incident(incident)
        if incident_id is None:
            log.info("Duplicate incident in DB.")
            continue

        if unclear:
            log.info("Not publishing incident #%s: unclear or not reviewed", incident_id)
            db.mark_posted(incident_id, "unclear")
            continue

        withheld = moderate.block_reason(incident)
        if withheld:
            # Stored and shown on the dashboard, just never sent to Facebook.
            # Closed out rather than left queued so the flush doesn't post it later.
            log.info("Withholding incident #%s from Facebook: %s", incident_id, withheld)
            db.mark_posted(incident_id, "withheld")
        elif off_facebook:
            log.info("Keeping incident #%s off Facebook: %s", incident_id, off_facebook)
            db.mark_posted(incident_id, off_facebook)
        elif _cooldown_ok(incident.get("type")):
            try:
                post_id = post.post_incident(incident)
                db.mark_posted(incident_id, post_id)
            except requests.RequestException as exc:
                _handle_post_failure(incident_id, exc)
        else:
            log.info("Cooldown active — saved but not posted.")

        dashboard.generate()


if __name__ == "__main__":
    main()
