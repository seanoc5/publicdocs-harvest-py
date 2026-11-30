import pytest

from publicdocs_harvest import http
from publicdocs_harvest.http import HttpError, post
from publicdocs_harvest.research import run_research


@pytest.fixture
def sleeps(monkeypatch):
    out = []
    monkeypatch.setattr(http.time, "sleep", out.append)
    return out


def test_503_503_200_succeeds_with_three_requests(fake_server, sleeps):
    url, calls, state = fake_server
    state["statuses"] = [503, 503]
    assert post(url + "/x", b"d", {}) == b"{}"
    assert len(calls) == 3
    assert sleeps == [2, 4]


def test_404_is_not_retried(fake_server, sleeps):
    url, calls, state = fake_server
    state["statuses"] = [404]
    with pytest.raises(HttpError) as ei:
        post(url + "/x", b"d", {})
    assert ei.value.status == 404
    assert len(calls) == 1 and sleeps == []


def test_500_is_not_retried(fake_server, sleeps):
    url, calls, state = fake_server
    state["statuses"] = [500]
    with pytest.raises(HttpError):
        post(url + "/x", b"d", {})
    assert len(calls) == 1


def test_retry_after_is_honoured_and_capped(fake_server, sleeps):
    url, _calls, state = fake_server
    state["statuses"] = [429, 429]
    state["headers"] = {"Retry-After": "1"}
    post(url + "/x", b"d", {})
    assert sleeps == [1, 1]
    sleeps.clear()
    state["statuses"] = [429]
    state["headers"] = {"Retry-After": "9999"}
    post(url + "/x", b"d", {})
    assert sleeps == [120]


def test_exhausted_retries_raise_last_error(fake_server, sleeps):
    url, calls, state = fake_server
    state["status"] = 502
    with pytest.raises(HttpError) as ei:
        post(url + "/x", b"d", {}, retries=2)
    assert ei.value.status == 502
    assert len(calls) == 2


def test_connection_refused_is_retried(sleeps):
    with pytest.raises(OSError):
        post("http://127.0.0.1:1/x", b"d", {}, retries=2)
    assert sleeps == [2]


def test_research_makes_one_request_on_429(fake_server, sleeps):
    url, calls, state = fake_server
    state["status"] = 429
    with pytest.raises(HttpError):
        run_research(url, "key", 1, 2, ["q"], None)
    assert len(calls) == 1 and sleeps == []
