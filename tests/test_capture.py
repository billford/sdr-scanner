import base64
import hmac
import json
import os
import struct
import numpy as np
import pytest
from unittest.mock import patch, MagicMock

import capture
import requests
from capture import is_silent, rms_level, stream_chunks


@pytest.fixture(autouse=True)
def fresh_gate(monkeypatch):
    monkeypatch.setattr(capture, "_GATE", capture._BlockGate())


def _make_pcm(frequency=440, sample_rate=8000, duration=0.1, amplitude=10000) -> bytes:
    """Generate a simple sine wave as 16-bit PCM bytes."""
    import math
    n_samples = int(sample_rate * duration)
    samples = [int(amplitude * math.sin(2 * math.pi * frequency * i / sample_rate))
               for i in range(n_samples)]
    return struct.pack(f"<{n_samples}h", *samples)


def _make_silence(n_bytes=8192) -> bytes:
    return bytes(n_bytes)


def _make_noise(n_bytes=8192) -> bytes:
    rng = np.random.default_rng(42)
    return bytes(rng.integers(0, 256, n_bytes, dtype=np.uint8).tolist())


# ── is_silent ─────────────────────────────────────────────────────────────────

def test_is_silent_with_zero_bytes():
    assert is_silent(_make_silence()) is True


def test_is_silent_short_chunk():
    assert is_silent(b"\x80" * 100) is True


def test_is_silent_empty():
    assert is_silent(b"") is True


def test_is_silent_high_entropy_noise():
    assert is_silent(_make_noise()) is False


def test_is_silent_single_repeated_byte():
    # Low variance — all the same byte value
    assert is_silent(bytes([128] * 4096)) is True


# ── rms_level ─────────────────────────────────────────────────────────────────

def test_rms_level_silence():
    assert rms_level(_make_silence()) == 0.0


def test_rms_level_sine_wave():
    pcm = _make_pcm(amplitude=10000)
    rms = rms_level(pcm)
    # RMS of a sine wave ≈ amplitude / sqrt(2) ≈ 7071
    assert 5000 < rms < 9000


def test_rms_level_invalid_data():
    # Odd number of bytes — numpy will truncate, should not raise
    assert rms_level(b"\x01\x02\x03") >= 0.0


# ── stream_chunks ─────────────────────────────────────────────────────────────

def test_stream_chunks_yields_target_size():
    from config import CHUNK_DURATION_SECONDS
    target = 4000 * CHUNK_DURATION_SECONDS  # BYTES_PER_SECOND * duration
    fake_data = bytes(target * 2 + 100)
    chunks_data = [fake_data[i:i+4096] for i in range(0, len(fake_data), 4096)]

    with patch("capture._open_stream", return_value=_make_mock_resp(chunks_data)):
        with patch("capture.dashboard.update_stream_status"):
            gen = stream_chunks("http://fake-url")
            chunk = next(gen)
            assert len(chunk) >= target


def _make_mock_resp(chunks_data):
    """Return a properly-configured context-manager mock for _open_stream."""
    mock_resp = MagicMock()
    mock_resp.__enter__ = lambda s: s   # resp inside 'with' must be the same object
    mock_resp.__exit__ = MagicMock(return_value=False)
    mock_resp.iter_content.return_value = iter(chunks_data)
    return mock_resp


def test_stream_chunks_reconnects_on_error():
    call_count = {"n": 0}
    target = 4000 * 60
    fake_data = bytes(target + 100)
    chunks_data = [fake_data[i:i+4096] for i in range(0, len(fake_data), 4096)]

    def mock_open_stream(_url):
        call_count["n"] += 1
        if call_count["n"] == 1:
            raise ConnectionError("simulated drop")
        return _make_mock_resp(chunks_data)

    with patch("capture._open_stream", side_effect=mock_open_stream):
        with patch("capture.time.sleep"):
            with patch("capture.dashboard.update_stream_status"):
                gen = stream_chunks("http://fake-url")
                chunk = next(gen)
                assert call_count["n"] == 2  # failed once, reconnected
                assert len(chunk) > 0


def test_stream_chunks_stall_reconnects():
    """If iter_content blocks and produces no data, reconnect after STALL_TIMEOUT_SECONDS."""
    import threading

    call_count = {"n": 0}
    target = 4000 * 60
    fake_data = bytes(target + 100)
    chunks_data = [fake_data[i:i+4096] for i in range(0, len(fake_data), 4096)]

    class _BlockForever:
        """Iterator whose __next__ blocks indefinitely — simulates a hung CDN connection."""
        _never = threading.Event()

        def __iter__(self):
            return self

        def __next__(self):
            self._never.wait()  # releases GIL; never set, so blocks forever
            raise StopIteration  # unreachable, but satisfies type checker

    def mock_open_stream(_url):
        call_count["n"] += 1
        if call_count["n"] == 1:
            mock_resp = MagicMock()
            mock_resp.__enter__ = lambda s: s
            mock_resp.__exit__ = MagicMock(return_value=False)
            mock_resp.iter_content.return_value = _BlockForever()
            return mock_resp
        return _make_mock_resp(chunks_data)

    # Use a tiny stall timeout so the test completes in ~0.2s rather than 90s
    with patch("capture._open_stream", side_effect=mock_open_stream):
        with patch("capture.STALL_TIMEOUT_SECONDS", 0.1):
            with patch("capture.time.sleep"):
                with patch("capture.dashboard.update_stream_status"):
                    gen = stream_chunks("http://fake-url")
                    chunk = next(gen)
                    assert call_count["n"] == 2  # stalled on first, reconnected on second
                    assert len(chunk) > 0


# ── account block ─────────────────────────────────────────────────────────────

def _http_error(status, reason):
    resp = requests.Response()
    resp.status_code, resp.reason, resp.url = status, reason, "https://feed"
    return requests.HTTPError(f"{status} Client Error: {reason}", response=resp)


@pytest.fixture
def clock(monkeypatch):
    """A clock that only moves when something sleeps, so an hour passes instantly."""
    now = {"t": 1000.0}
    monkeypatch.setattr(capture.time, "monotonic", lambda: now["t"])
    monkeypatch.setattr(capture.time, "sleep", lambda s: now.__setitem__("t", now["t"] + s))
    monkeypatch.setattr(capture.dashboard, "update_stream_status", lambda *_: None)
    return now


def test_blocked_account_is_tried_once_an_hour(clock, monkeypatch):
    attempts, alarms = [], []
    chunks = [bytes(4096)] * 60
    answers = [_http_error(403, "Blocked - TOS violation"), requests.ConnectionError("timed out"),
               _http_error(403, "Blocked - TOS violation"), _make_mock_resp(chunks)]

    def fake_open(_url):
        attempts.append(clock["t"])
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(capture, "_open_stream", fake_open)
    monkeypatch.setattr(capture, "_send_stream_alarm", lambda *a: alarms.append(a))
    assert next(stream_chunks("http://fake-url"))
    assert attempts == [1000.0, 4600.0, 8200.0, 11800.0]
    assert len(alarms) == 1


def test_one_refusal_holds_back_the_other_feeds(clock, monkeypatch):
    attempts = []

    def refuse(url):
        attempts.append((url, clock["t"]))
        raise _http_error(403, "Blocked - TOS violation")

    monkeypatch.setattr(capture, "_open_stream", refuse)
    monkeypatch.setattr(capture, "_send_stream_alarm", lambda *a: None)
    for url in ("a", "b", "c"):
        with pytest.raises(capture.StreamBlocked):
            capture._GATE.open(url)
    assert attempts == [("a", 1000.0), ("b", 4600.0), ("c", 8200.0)]


def test_a_feed_that_is_only_down_does_not_hold_back_the_others(clock, monkeypatch):
    monkeypatch.setattr(capture, "_open_stream", MagicMock(side_effect=_http_error(404, "Not Available")))
    for url in ("a", "b"):
        with pytest.raises(requests.HTTPError):
            capture._GATE.open(url)
    assert clock["t"] == 1000.0


def test_a_rejected_key_holds_back_every_feed(clock, monkeypatch):
    monkeypatch.setattr(capture, "_open_stream", MagicMock(side_effect=_http_error(401, "Unauthorized")))
    monkeypatch.setattr(capture, "_send_stream_alarm", lambda *a: None)
    for url in ("a", "b"):
        with pytest.raises(capture.StreamBlocked):
            capture._GATE.open(url)
    assert clock["t"] == 4600.0


# ── licensed key ──────────────────────────────────────────────────────────────

def _response(status, reason="OK", body=b""):
    resp = requests.Response()
    resp.status_code, resp.reason, resp._content = status, reason, body
    resp.raw = MagicMock()
    return resp


LOOKUP = b'{"feedId": 23058, "relay_server": "relay.example", "relay_mount": "hiddenmount"}'


@pytest.fixture
def web(monkeypatch):
    """Records each request and plays back the queued answers."""
    for name, value in (("ID", "kid1"), ("SECRET", "secret1"), ("ISSUER", "iss1")):
        monkeypatch.setattr(capture, f"BROADCASTIFY_KEY_{name}", value)
    calls, answers = [], []

    def fake_get(url, headers, **_kwargs):
        calls.append((url, headers))
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(capture.requests, "get", fake_get)
    return calls, answers


@pytest.mark.parametrize("feed", ["23058", "https://audio.broadcastify.com/23058.mp3"])
def test_open_stream_looks_up_the_address_with_the_key(web, feed):
    calls, answers = web
    playing = _response(200)
    answers += [_response(200, body=LOOKUP), playing]
    assert capture._open_stream(feed) is playing
    assert [url for url, _ in calls] == [capture.FEED_API + "23058", "https://relay.example/hiddenmount"]
    assert "Authorization" not in calls[1][1]  # the key's pass goes to the API only

    signed, _, signature = calls[0][1]["Authorization"].removeprefix("Bearer ").rpartition(".")
    header, payload = (json.loads(base64.urlsafe_b64decode(p + "==")) for p in signed.split("."))
    assert (header["alg"], header["kid"], payload["iss"]) == ("HS256", "kid1", "iss1")
    assert payload["exp"] - payload["iat"] == 60
    expected = hmac.new(b"secret1", signed.encode(), "sha256").digest()
    assert base64.urlsafe_b64decode(signature + "=") == expected


@pytest.mark.parametrize("failure", [
    requests.ConnectionError("Max retries exceeded with url: /hiddenmount"),
    _response(404, "Not Found"),
    _response(403, "Blocked - TOS violation"),
])
def test_stream_errors_do_not_reveal_the_address(web, failure):
    _, answers = web
    if isinstance(failure, requests.Response):
        failure.url = "https://relay.example/hiddenmount"
    answers += [_response(200, body=LOOKUP), failure]
    with pytest.raises(requests.RequestException) as caught:
        capture._open_stream("23058")
    assert "hiddenmount" not in str(caught.value) and "relay.example" not in str(caught.value)


def test_missing_key_is_reported_without_contacting_broadcastify(web, monkeypatch):
    calls, _ = web
    monkeypatch.setattr(capture, "BROADCASTIFY_KEY_SECRET", "")
    with pytest.raises(RuntimeError, match="BROADCASTIFY_KEY_"):
        capture._open_stream("23058")
    assert not calls
