from unittest.mock import MagicMock

import pytest

import review

POST = "[04:38] Medical Alarm — East 112th Street — Medics responded to the Sam Sample residence."
CLEAN = "[04:38] Medical Alarm — East 112th Street — Medics responded to a residence."


def _reply(kind="FIRE", place="YES", private="NO", names="NONE", clean="NONE", same_as="NONE"):
    return f"KIND: {kind}\nPLACE: {place}\nPRIVATE: {private}\nNAMES: {names}\nCLEAN: {clean}\nSAME_AS: {same_as}"


def _answer(**kw):
    return review._parse(_reply(**kw))


def _incident(**kw):
    return {"summary": POST, "raw_transcript": "t", "type": "Medical", "location": "East 112th Street", **kw}


@pytest.fixture
def client(monkeypatch):
    fake = MagicMock()
    monkeypatch.setattr(review, "get_client", lambda: fake)
    return fake


def test_ask_sends_recent_reports_and_reads_the_answer(client):
    client.messages.create.return_value.content = [MagicMock(text=_reply(same_as="#7"))]
    answer = review.ask(_incident(), [{"id": 7, "summary": "earlier fire"}])
    assert answer == {"kind": "FIRE", "place": True, "private": False, "names": [], "clean": "", "same_as": 7}
    assert "7: earlier fire" in client.messages.create.call_args.kwargs["messages"][0]["content"]


def test_ask_returns_none_without_a_usable_answer(client):
    client.messages.create.return_value.content = [MagicMock(text="KIND: FIRE\nPRIVATE: NO")]
    assert review.ask(_incident(), []) is None
    client.messages.create.side_effect = RuntimeError("API down")
    assert review.ask(_incident(), []) is None


# ── names ─────────────────────────────────────────────────────────────────────

def test_name_is_removed_from_every_published_field():
    answer = _answer(names="Sam Sample", clean=CLEAN)
    cleaned = review.without_names(_incident(location="Sam Sample residence"), answer)
    assert cleaned["summary"] == CLEAN
    assert cleaned["location"] is None
    assert cleaned["type"] == "Medical"


@pytest.mark.parametrize("clean", ["NONE", POST])
def test_post_is_refused_when_the_name_is_still_there(clean):
    assert review.without_names(_incident(), _answer(names="Sam Sample", clean=clean)) is None


def test_name_only_in_the_transcript_leaves_the_post_alone():
    answer = _answer(names="Med", clean="something else")
    assert review.without_names(_incident(), answer) == _incident()


# ── what goes to Facebook ─────────────────────────────────────────────────────

@pytest.mark.parametrize("answer, earlier, expected", [
    ({}, None, None),
    ({"kind": "OTHER"}, None, review.MINOR),
    ({"place": "NO"}, None, review.MINOR),
    ({"private": "YES"}, None, review.PRIVATE),
    ({"same_as": "7"}, "123_456", review.REPEAT),
    ({"same_as": "7"}, None, review.REPEAT),            # saved, waiting for the cooldown
    ({"same_as": "7"}, review.REPEAT, review.REPEAT),
    ({"same_as": "7"}, review.PRIVATE, review.PRIVATE),
    ({"same_as": "7"}, review.MINOR, None),             # sounded minor, now it's news
    ({"same_as": "99"}, "123_456", None),               # not a report we listed
])
def test_keep_off_facebook(answer, earlier, expected):
    recent = [{"id": 7, "post_id": earlier}]
    assert review.keep_off_facebook(_answer(**answer), recent) == expected
