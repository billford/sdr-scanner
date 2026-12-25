import pytest

import config


def test_default_feeds_fit_the_plan(monkeypatch):
    monkeypatch.delenv("BROADCASTIFY_FEED_URLS", raising=False)
    monkeypatch.delenv("BROADCASTIFY_FEED_URL", raising=False)
    assert len(config._parse_feed_urls()) == 5


def test_more_feeds_than_the_plan_covers_is_an_error(monkeypatch):
    monkeypatch.setenv("BROADCASTIFY_FEED_URLS", "1,2,3,4,5")
    assert config._parse_feed_urls() == ["1", "2", "3", "4", "5"]
    monkeypatch.setenv("BROADCASTIFY_FEED_URLS", "1,2,3,4,5,6")
    with pytest.raises(ValueError, match="covers 5"):
        config._parse_feed_urls()
