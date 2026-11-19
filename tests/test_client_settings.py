"""Tests for the client's timeout, rate-limit and backoff arguments.

Every request the client sends, fallbacks and the ``/music`` confirmation
included, has to carry the configured timeout, and the defaults have to stay
what they were before the arguments existed.
"""

import math
from decimal import Decimal

import pytest

from bandcamp_explorer.core import client as client_module
from bandcamp_explorer.core.client import (
    CHALLENGE_BACKOFF_SECONDS,
    REQUEST_TIMEOUT,
    BandcampClient,
    ChallengeBackoffError,
    ChallengeError,
    NotFoundError,
)

from .conftest import FakeResponse, FakeSession, make_client

CHALLENGE_BODY = "<html><head><title>Client Challenge</title></head></html>"


def test_the_defaults_are_unchanged():
    client = BandcampClient()
    assert client.timeout == REQUEST_TIMEOUT == 15
    assert client.rate_limit_seconds == 1.0
    assert client.crawl_delay == 5.0
    assert client.challenge_backoff_seconds == CHALLENGE_BACKOFF_SECONDS == 120.0


def test_the_fingerprint_arguments_still_work_positionally():
    client = BandcampClient("firefox144", (), ())
    assert client.impersonate == "firefox144"


def test_the_new_arguments_are_keyword_only():
    with pytest.raises(TypeError):
        BandcampClient("chrome", (), (), 30)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"timeout": 0},
        {"timeout": 0.0005},
        {"timeout": math.nan},
        {"timeout": math.inf},
        {"timeout": 1e20},
        {"timeout": True},
        {"timeout": "15"},
        {"rate_limit_seconds": -1},
        {"crawl_delay": math.nan},
        {"crawl_delay": 1e10},
        {"challenge_backoff_seconds": -5},
        {"challenge_backoff_seconds": math.inf},
    ],
)
def test_invalid_values_are_rejected_when_the_client_is_built(kwargs):
    with pytest.raises(ValueError):
        BandcampClient(**kwargs)


def test_other_numeric_types_are_stored_as_float():
    client = BandcampClient(timeout=Decimal("30"), rate_limit_seconds=Decimal("0.5"), crawl_delay=2)
    assert (client.timeout, client.rate_limit_seconds, client.crawl_delay) == (30.0, 0.5, 2.0)
    assert all(type(v) is float for v in (client.timeout, client.rate_limit_seconds, client.crawl_delay))


def test_the_upper_bound_is_inclusive():
    limit = client_module._MAX_SECONDS
    assert BandcampClient(timeout=limit, crawl_delay=limit).timeout == limit
    with pytest.raises(ValueError):
        BandcampClient(timeout=limit + 1)
    with pytest.raises(ValueError):
        BandcampClient(crawl_delay=limit + 1)


def test_a_sub_second_backoff_is_not_reported_as_zero():
    assert "0.4s left" in str(ChallengeBackoffError("https://x.bandcamp.com", 0.4))
    assert "0.04s left" in str(ChallengeBackoffError("https://x.bandcamp.com", 0.04))
    assert "42s left" in str(ChallengeBackoffError("https://x.bandcamp.com", 42.0))


def test_the_default_timeout_is_sent():
    FakeSession.responses["chrome"] = [FakeResponse(200)]
    make_client().get("https://x.bandcamp.com/album/a")
    assert FakeSession.timeouts == [15]


def test_the_timeout_reaches_get_post_and_bytes():
    FakeSession.responses["chrome"] = [FakeResponse(200), FakeResponse(200, "{}"), FakeResponse(200)]
    client = make_client(timeout=60)
    client.get("https://x.bandcamp.com/album/a")
    client.post_json("https://bandcamp.com/api/x", {})
    client.get_bytes("https://f4.bcbits.com/img/a.jpg")
    assert FakeSession.timeouts == [60, 60, 60]


def test_the_timeout_reaches_the_404_ladder():
    FakeSession.responses["chrome"] = [FakeResponse(404)]
    FakeSession.responses["firefox144"] = [FakeResponse(404)]
    client = make_client(fallback_impersonate=("firefox144",), timeout=60)
    with pytest.raises(NotFoundError):
        client.get("https://x.bandcamp.com/album/a")
    assert FakeSession.timeouts == [60, 60]


def test_the_timeout_reaches_the_challenge_failover_and_the_music_check():
    root = "https://x.bandcamp.com"
    FakeSession.responses["chrome"] = [
        FakeResponse(200, CHALLENGE_BODY),
        FakeResponse(200, "<html>live</html>"),
    ]
    FakeSession.responses["firefox144"] = [FakeResponse(200, "<html>rescued</html>")]
    client = make_client(challenge_fallback_impersonate=("firefox144",), timeout=60)
    assert client.get(root) == "<html>rescued</html>"
    assert FakeSession.calls == [("chrome", root), ("chrome", root + "/music"), ("firefox144", root)]
    assert FakeSession.timeouts == [60, 60, 60]


def test_the_challenge_backoff_lasts_as_long_as_configured():
    FakeSession.responses["chrome"] = [FakeResponse(200, CHALLENGE_BODY)]
    client = make_client(challenge_backoff_seconds=30)
    with pytest.raises(ChallengeError):
        client.get("https://x.bandcamp.com/album/a")
    with pytest.raises(ChallengeBackoffError) as refused:
        client.get("https://x.bandcamp.com/album/b")
    assert 29 < refused.value.retry_after <= 30


def test_a_zero_backoff_lets_the_next_request_through():
    FakeSession.responses["chrome"] = [FakeResponse(200, CHALLENGE_BODY), FakeResponse(200)]
    client = make_client(challenge_backoff_seconds=0)
    with pytest.raises(ChallengeError):
        client.get("https://x.bandcamp.com/album/a")
    assert client.get("https://x.bandcamp.com/album/b") == "ok"


@pytest.mark.parametrize(("crawl", "expected"), [(False, 0.25), (True, 2.0)])
def test_the_configured_delays_are_waited(monkeypatch, crawl, expected):
    waits = []
    monkeypatch.setattr(client_module.time, "sleep", waits.append)
    FakeSession.responses["chrome"] = [FakeResponse(200), FakeResponse(200)]
    client = make_client(rate_limit_seconds=0.25, crawl_delay=2.0)
    client.get("https://x.bandcamp.com/album/a", crawl=crawl)
    client.get("https://x.bandcamp.com/album/b", crawl=crawl)
    assert len(waits) == 1
    assert expected - 0.05 < waits[0] <= expected
