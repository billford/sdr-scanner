"""
Captures a rolling stream from Broadcastify and yields fixed-duration audio chunks
as raw bytes (MP3 frames). Handles reconnects transparently.
"""
import base64
import hmac
import io
import json
import queue
import re
import threading
import time
import logging
from typing import Iterator

import subprocess  # nosec B404 — needed for osascript notification; no user input

import numpy as np

import requests

import dashboard

from config import (
    BROADCASTIFY_FEED_URL,
    BROADCASTIFY_KEY_ID,
    BROADCASTIFY_KEY_ISSUER,
    BROADCASTIFY_KEY_SECRET,
    CHUNK_DURATION_SECONDS,
    SILENCE_THRESHOLD_RMS,
    STREAM_READ_TIMEOUT,
    STREAM_CHUNK_BYTES,
)

log = logging.getLogger(__name__)

# MP3 at 16 kbps mono ≈ 2000 bytes/sec; at 32 kbps ≈ 4000 bytes/sec.
# Broadcastify typically streams 16–32 kbps. We use 4000 bytes/sec as a safe
# upper bound so we don't under-collect a chunk.
BYTES_PER_SECOND = 4000

# Fire the stream-down alarm after this many consecutive failures.
ALARM_FAIL_THRESHOLD = 3

# If no bytes arrive within this window, treat the connection as hung and reconnect.
# requests' socket timeout only applies to the initial connect; iter_content can block
# indefinitely when the CDN keeps the TCP connection alive but stops sending audio frames.
STALL_TIMEOUT_SECONDS = 90


FEED_API = "https://api.bcfy.io/feeds/v1/feed/"

# How long to leave Broadcastify alone after it blocks the account or rejects the key.
BLOCK_RETRY_SECONDS = 3600


class StreamBlocked(ConnectionError):
    """Broadcastify refused the account itself: "403 Blocked - TOS violation", or 401 for a bad key."""


class _BlockGate:
    """Limits all feeds together to one attempt an hour while the account is blocked.

    A block applies to the account, so when one feed is refused the rest would be too.
    Until a first answer shows the account is accepted, feeds take turns: at startup
    that means a block costs one request instead of one per feed.
    """

    def __init__(self) -> None:
        self._turn = threading.Lock()
        self._accepted = threading.Event()
        self._retry_at: float | None = None

    def _refused(self, url: str, exc: Exception) -> None:
        first = self._retry_at is None
        self._accepted.clear()
        self._retry_at = time.monotonic() + BLOCK_RETRY_SECONDS
        log.warning("Broadcastify is refusing this account (%s) — trying again in %d minutes",
                    exc, BLOCK_RETRY_SECONDS // 60)
        if first:
            _send_stream_alarm(url, exc)

    def _answered(self) -> None:
        self._retry_at = None
        self._accepted.set()

    def open(self, url: str):
        """Open the stream, waiting first if the account is blocked."""
        if self._accepted.is_set():
            return self._attempt(url)
        if self._retry_at is not None:
            dashboard.update_stream_status(url, "offline")
        with self._turn:
            if not self._accepted.is_set() and self._retry_at is not None:
                time.sleep(max(0.0, self._retry_at - time.monotonic()))
            return self._attempt(url)

    def _attempt(self, url: str):
        try:
            resp = _open_stream(url)
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else None
            if status == 401 or (status == 403 and "TOS" in str(exc)):
                self._refused(url, exc)
                raise StreamBlocked(str(exc)) from exc
            self._answered()  # e.g. 404: this feed is down, but the account is fine
            raise
        except Exception as exc:
            if self._retry_at is not None:  # still blocked as far as we know
                self._refused(url, exc)
                raise StreamBlocked(str(exc)) from exc
            raise
        self._answered()
        return resp


_GATE = _BlockGate()


def _send_stream_alarm(url: str, exc: Exception) -> None:
    """Fire a stream-down alarm: macOS notification + Zapier webhook."""
    feed_id = url.rstrip("/").split("/")[-1]
    title = "Scanner Stream Offline"
    msg = f"Feed {feed_id} is down: {exc}"

    # macOS notification (no-op on non-Mac or when running headless)
    try:
        script = f'display notification "{msg}" with title "{title}" sound name "Sosumi"'
        subprocess.run(["osascript", "-e", script], check=False, timeout=5)  # nosec — hardcoded cmd, no user input
    except Exception:  # pylint: disable=broad-exception-caught  # nosec B110 — fire-and-forget notification
        log.debug("osascript notification failed")

    dashboard.update_stream_status(url, "offline")
    log.error("Stream alarm sent for %s", url)


def _api_token() -> str:
    """A one-minute pass (HS256 JWT) signed with the licensed key."""
    def encode(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT", "kid": BROADCASTIFY_KEY_ID}
    payload = {"iss": BROADCASTIFY_KEY_ISSUER, "iat": now, "exp": now + 60}
    signed = f"{encode(json.dumps(header).encode())}.{encode(json.dumps(payload).encode())}"
    signature = hmac.new(BROADCASTIFY_KEY_SECRET.encode(), signed.encode(), "sha256").digest()
    return f"{signed}.{encode(signature)}"


def _get(what: str, url: str, headers: dict, **kwargs) -> requests.Response:
    """GET whose errors never contain the address, because stream addresses must stay private."""
    headers = {"User-Agent": "scanner-monitor/1.0", **headers}
    try:
        resp = requests.get(url, headers=headers, timeout=STREAM_READ_TIMEOUT, **kwargs)
    except requests.RequestException as exc:
        raise requests.ConnectionError(f"{what} failed: {type(exc).__name__}") from None
    if not resp.ok:
        resp.close()
        raise requests.HTTPError(f"{what} refused: {resp.status_code} {resp.reason}", response=resp)
    return resp


def _open_stream(url: str) -> requests.Response:
    """Look up where the feed is playing right now, then connect to it.

    Only the feed number is taken from url; the lookup gives the real address.
    """
    if not (BROADCASTIFY_KEY_ID and BROADCASTIFY_KEY_ISSUER and BROADCASTIFY_KEY_SECRET):
        raise RuntimeError("the BROADCASTIFY_KEY_ settings are missing from .env")
    match = re.search(r"(\d+)(?:\.mp3)?/?$", url)
    if not match:
        raise ValueError(f"no feed number in {url}")
    feed = _get("feed lookup", FEED_API + match[1], {"Authorization": f"Bearer {_api_token()}"}).json()
    address = f"https://{feed['relay_server']}/{feed['relay_mount']}"
    return _get("stream", address, {"Icy-MetaData": "0"}, stream=True)


def stream_chunks(url: str = BROADCASTIFY_FEED_URL) -> Iterator[bytes]:
    """Yields one bytes blob per CHUNK_DURATION_SECONDS of captured audio."""
    target_bytes = BYTES_PER_SECOND * CHUNK_DURATION_SECONDS
    buf = io.BytesIO()
    backoff = 5
    fail_count = 0
    alarm_sent = False

    while True:
        try:
            log.info("Connecting to stream: %s", url)
            with _GATE.open(url) as resp:
                if alarm_sent:
                    log.warning("Stream %s reconnected — clearing alarm", url)
                    alarm_sent = False
                dashboard.update_stream_status(url, "online")
                backoff = 5
                fail_count = 0
                buf = io.BytesIO()

                # Run iter_content in a daemon thread so we can enforce a stall timeout.
                raw_q: queue.Queue = queue.Queue(maxsize=64)

                def _reader(r=resp, _q=raw_q) -> None:
                    try:
                        for raw in r.iter_content(chunk_size=STREAM_CHUNK_BYTES):
                            _q.put(raw or b"")
                    except Exception as reader_exc:  # pylint: disable=broad-exception-caught
                        log.debug("Stream reader exited: %s", reader_exc)
                    _q.put(None)  # sentinel: stream ended or errored

                threading.Thread(target=_reader, daemon=True).start()

                while True:
                    try:
                        raw = raw_q.get(timeout=STALL_TIMEOUT_SECONDS)
                    except queue.Empty as exc:
                        raise TimeoutError(
                            f"stream stalled — no data for {STALL_TIMEOUT_SECONDS}s"
                        ) from exc
                    if raw is None:
                        raise ConnectionResetError("stream closed by server")
                    if not raw:
                        continue
                    buf.write(raw)
                    if buf.tell() >= target_bytes:
                        chunk = buf.getvalue()
                        buf = io.BytesIO()
                        yield chunk
        except StreamBlocked:
            continue  # already logged, and the gate does the waiting
        except Exception as exc:  # pylint: disable=broad-exception-caught
            fail_count += 1
            if fail_count <= 3:
                log.warning("Stream error (%s), reconnecting in %ds…", exc, backoff)
            else:
                log.debug("Stream still unavailable (%s), retrying in %ds…", exc, backoff)
            if not alarm_sent and fail_count >= ALARM_FAIL_THRESHOLD:
                _send_stream_alarm(url, exc)
                alarm_sent = True
            # After alarm fires, poll slowly to keep logs quiet
            sleep_for = 600 if alarm_sent else backoff
            time.sleep(sleep_for)
            if not alarm_sent:
                backoff = min(backoff * 2, 300)


def stream_chunks_multi(urls: list[str]) -> Iterator[bytes]:
    """Merges chunks from multiple Broadcastify feeds into one stream."""
    if len(urls) == 1:
        yield from stream_chunks(urls[0])
        return

    q: queue.Queue[bytes] = queue.Queue(maxsize=32)

    def _feed(url: str) -> None:
        for chunk in stream_chunks(url):
            q.put(chunk)

    for url in urls:
        t = threading.Thread(target=_feed, args=(url,), daemon=True)
        t.start()

    while True:
        yield q.get()


def rms_level(audio_bytes: bytes) -> float:
    """Rough RMS of raw PCM-16 bytes. Returns 0 on error."""
    try:
        samples = np.frombuffer(audio_bytes, dtype=np.int16).astype(np.float32)
        return float(np.sqrt(np.mean(samples ** 2)))
    except Exception:  # pylint: disable=broad-exception-caught
        return 0.0


def is_silent(chunk: bytes, threshold: int = SILENCE_THRESHOLD_RMS) -> bool:
    """
    Heuristic silence check on a compressed audio chunk.
    We look at the byte-value variance as a proxy; low variance → silence/dead-air.
    A proper implementation would decode to PCM first — this is fast-and-good-enough
    for clear dispatch audio where active speech has high byte entropy.
    """
    if len(chunk) < 512:
        return True
    sample = chunk[: min(len(chunk), 8192)]
    mean = sum(sample) / len(sample)
    variance = sum((b - mean) ** 2 for b in sample) / len(sample)
    # Empirically: silence/noise ≈ variance < 400, speech ≈ variance > 800
    return variance < threshold
