"""Only the staged configuration's own NATS session may confirm a change."""

import functools
from typing import Any

import httpx
import pytest

from app.core.errors import ProbeNatsUnconfirmedError
from app.infrastructure import nats
from app.infrastructure.nats import NatsMonitoringClient, _probe_connected

USER = "mpp-berlin_01.lab"
NAME = "prtgmpprobe-web-1111111111111111"
SESSION = {"authorized_user": USER, "name": NAME, "subscriptions": 7}


@pytest.mark.parametrize(
    "snapshot",
    [
        None,
        {},
        {"connections": None},
        {"connections": {}},
        {"connections": "SESSION"},
        {"connections": []},
        {"connections": [None, "x", 7, []]},
        {"connections": [SESSION | {"subscriptions": True}]},
        {"connections": [SESSION | {"subscriptions": "7"}]},
        {"connections": [SESSION | {"subscriptions": 7.0}]},
        {"connections": [SESSION | {"subscriptions": 0}]},
        {"connections": [{"authorized_user": USER, "name": NAME}]},
        {"connections": [SESSION | {"stop": "2026-12-15T10:00:00Z"}]},
        {"connections": [SESSION | {"name": "prtgmpprobe"}]},
        {"connections": [SESSION | {"authorized_user": "mpp-berlin_01-lab"}]},
    ],
)
def test_anything_but_a_live_session_of_the_candidate_is_rejected(
    snapshot: dict[str, Any] | None,
) -> None:
    assert not _probe_connected(snapshot, USER, NAME)


def test_the_candidates_session_is_found_among_others() -> None:
    other = SESSION | {"name": "prtgmpprobe"}
    assert _probe_connected({"connections": [other, None, SESSION]}, USER, NAME)


def _mock_monitoring(
    monkeypatch: pytest.MonkeyPatch, handler: Any
) -> list[httpx.Request]:
    requests: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    client = functools.partial(httpx.AsyncClient, transport=httpx.MockTransport(record))
    monkeypatch.setattr(nats.httpx, "AsyncClient", client)
    monkeypatch.setattr(nats, "CONNECTION_POLL_INTERVAL", 0)
    monkeypatch.setattr(nats, "CONNECTION_TIMEOUT", 0.2)
    return requests


async def test_the_query_names_the_account_and_waits_for_the_new_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers = [
        httpx.Response(200, content=b"not json"),
        httpx.Response(503),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"connections": [SESSION | {"name": "old"}]}),
        httpx.Response(200, json={"connections": [SESSION]}),
    ]
    requests = _mock_monitoring(monkeypatch, lambda _: answers.pop(0))

    await NatsMonitoringClient("http://nats.example.test:8222/").wait_for_probe(
        USER, client_name=NAME
    )

    assert not answers
    assert {request.url.path for request in requests} == {"/connz"}
    assert dict(requests[0].url.params) == {
        "auth": "1",
        "state": "open",
        "user": USER,
    }


async def test_an_old_session_alone_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    old = SESSION | {"name": "prtgmpprobe"}
    _mock_monitoring(
        monkeypatch, lambda _: httpx.Response(200, json={"connections": [old]})
    )

    with pytest.raises(ProbeNatsUnconfirmedError) as raised:
        await NatsMonitoringClient("http://nats.example.test:8222").wait_for_probe(
            USER, client_name=NAME
        )
    assert "No new NATS session" in (raised.value.details or "")
