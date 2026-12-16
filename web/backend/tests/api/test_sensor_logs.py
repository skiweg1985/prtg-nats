"""Sensor logs: what a probe sends over its return channel, and reading it back.

The probe's identity is established by the TLS layer in front of the API and
handed to the routes by get_probe_identity. These tests stand in for that layer
by overriding the dependency, the way the other API tests stand in for the
probe transport; the tests that keep the real dependency check that it honours
the header and the inventory.
"""

from __future__ import annotations

import json
import runpy
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient

from app.api.probe.deps import get_probe_identity
from app.core.config import Settings
from app.services.events import get_broadcaster, sensor_log_topic
from app.workers.sensor_log_cleanup import SensorLogCleanup
from tests.conftest import REPO_ROOT, SETUP_CODE, write_probe_inventory

PASSWORD = "correct-horse-battery"
PROBE = "mpp-berlin-01"

RECORD_ID = "0b6f3c1e-8f0a-4d7e-9a43-6a2f1c9e5d10"

# The day the records below were measured. Spelled out in every query so the
# tests do not depend on the clock of the machine running them.
DAY = {"since": "2025-03-08T00:00:00Z", "until": "2025-03-08T23:59:59Z"}


def record(
    record_id: str = RECORD_ID,
    *,
    time: str = "2025-03-08T09:15:00Z",
    result: str = "error",
    sensor: str = "wlan-auth",
    ssid: str = "Example-Corp",
    raw: str = "CTRL-EVENT-EAP-FAILURE EAP authentication failed",
    **extra: Any,
) -> dict[str, Any]:
    return {
        "id": record_id,
        "sensor": sensor,
        "job": "a1b2c3d4e5f6",
        "time": time,
        "result": result,
        "code": "eap_failure" if result == "error" else None,
        "summary": "EAP authentication failed",
        "body": {"ssid": ssid, "supplicant_lines": [raw]},
        **extra,
    }


@pytest.fixture
def as_probe(app: Any) -> Iterator[None]:
    """Requests arrive as PROBE, as if its client certificate had been verified."""
    app.dependency_overrides[get_probe_identity] = lambda: PROBE
    yield
    app.dependency_overrides.pop(get_probe_identity, None)


async def sign_in(client: AsyncClient) -> None:
    response = await client.post(
        "/api/v1/auth/setup",
        json={"setup_code": SETUP_CODE, "username": "admin", "password": PASSWORD},
    )
    assert response.status_code == 201, response.text


async def test_a_submitted_record_is_readable_through_list_and_detail(
    client: AsyncClient, as_probe: None
) -> None:
    response = await client.post("/probe/v1/records", json={"records": [record()]})
    assert response.status_code == 200, response.text
    assert response.json() == {"stored": [RECORD_ID], "duplicates": []}

    await sign_in(client)
    listed = await client.get("/api/v1/sensor-logs", params=DAY)
    assert listed.status_code == 200, listed.text
    items = listed.json()["items"]
    assert [item["id"] for item in items] == [RECORD_ID]
    assert items[0]["probe"] == PROBE
    assert items[0]["result"] == "error"

    detail = await client.get(f"/api/v1/sensor-logs/{RECORD_ID}")
    assert detail.status_code == 200, detail.text
    assert detail.json()["body"]["supplicant_lines"] == [
        "CTRL-EVENT-EAP-FAILURE EAP authentication failed"
    ]


async def test_offline_sensor_runs_replay_once_through_readback(
    client: AsyncClient, project_dir: Path, tmp_path: Path
) -> None:
    checks = runpy.run_path(str(REPO_ROOT / "tests/sensor-checks.py"))
    service = checks["load_return_channel"](str(tmp_path))
    # Unix socket paths have a 104-byte limit on macOS.
    with checks["return_channel_stub"]() as (path, stored):
        checks["exercise_sensor_logs"](str(tmp_path), path)
        records = stored()
        assert len(records) == 2 * len(checks["sensor_names"]())
        directory = str(Path(path).parent / "buffer")
        buffer = service.Buffer(directory)

        def offline(*_: object) -> None:
            raise OSError("offline")

        with pytest.raises(OSError, match="offline"):
            service.deliver_once(buffer, offline)
        write_probe_inventory(project_dir, PROBE)
        await sign_in(client)
        for lost in (True, False):
            # A restart before delivery and again after the first ACK is lost.
            buffer = service.Buffer(directory)
            assert buffer.batch() == records
            response = await client.post(
                "/probe/v1/records",
                headers={"X-Probe-Identity": f"CN={PROBE}"},
                json={"records": buffer.batch(), "buffer": buffer.stats()},
            )
            assert response.status_code == 200, response.text
            ack = response.json()
            assert len(ack["stored" if lost else "duplicates"]) == len(records)
            if not lost:
                service.acknowledge(buffer, response.status_code, ack)
        assert not buffer.pending()
    listed = await client.get("/api/v1/sensor-logs", params={"probe": PROBE})
    assert listed.json()["total"] == len(records)
    for item in records:
        detail = (await client.get(f"/api/v1/sensor-logs/{item['id']}")).json()
        assert detail["probe"] == PROBE
        assert detail["body"] == item["body"]
        assert datetime.fromisoformat(detail["time"]) == datetime.fromisoformat(
            item["time"]
        )
        assert detail["job"] == item["job"]


async def test_jobs_separate_targets_in_lists_timeline_and_navigation(
    client: AsyncClient, as_probe: None
) -> None:
    runs = [
        record(
            f"00000000-0000-4000-8000-00000000000{index}",
            sensor="internet-speed",
            job=job,
            time=f"2025-03-08T09:1{index}:00Z",
            body={"target": job, "server_id": str(index)},
        )
        for index, job in enumerate(["auto", "pinned", "auto"])
    ]
    await client.post("/probe/v1/records", json={"records": runs})
    await sign_in(client)
    params = {**DAY, "probe": PROBE, "sensor": "internet-speed"}
    url = "/api/v1/sensor-logs"
    page = (await client.get(url, params={**params, "job": "auto"})).json()
    assert [item["target"] for item in page["items"]] == ["auto", "auto"]
    timeline = (await client.get(url + "/timeline", params=params)).json()
    assert {s["target"]: s["error"] for s in timeline["streams"]} == {
        "auto": 2,
        "pinned": 1,
    }
    near = (await client.get(f"{url}/{runs[2]['id']}/neighbours")).json()
    assert near["previous"]["id"] == runs[0]["id"]


@pytest.mark.parametrize(
    "when",
    [
        pytest.param("2031-01-01T00:00:00Z", id="a clock years ahead"),
        pytest.param("0001-01-01T00:00:00+05:00", id="before year one in UTC"),
        pytest.param("9999-12-31T23:00:00-05:00", id="after year 9999 in UTC"),
    ],
)
async def test_a_record_with_an_impossible_time_is_filed_under_its_arrival(
    client: AsyncClient, as_probe: None, when: str
) -> None:
    # Refusing it would make the probe drop the whole batch, and a time
    # far ahead would keep its day file out of the retention for years.
    before = datetime.now(UTC)
    response = await client.post(
        "/probe/v1/records", json={"records": [record(time=when)]}
    )
    assert response.status_code == 200, response.text
    assert response.json()["stored"] == [RECORD_ID]

    await sign_in(client)
    detail = await client.get(f"/api/v1/sensor-logs/{RECORD_ID}")
    assert detail.status_code == 200, detail.text
    stored = datetime.fromisoformat(detail.json()["time"])
    assert before - timedelta(seconds=1) <= stored <= datetime.now(UTC)


async def test_resubmitting_a_batch_stores_nothing_twice(
    client: AsyncClient, as_probe: None, settings: Settings
) -> None:
    other = "5d7e2a90-3c4b-4f1e-8a6d-0e9b8c7a6f51"
    first = await client.post("/probe/v1/records", json={"records": [record()]})
    assert first.json()["stored"] == [RECORD_ID]

    again = await client.post(
        "/probe/v1/records", json={"records": [record(), record(other)]}
    )
    assert again.status_code == 200, again.text
    assert again.json() == {"stored": [other], "duplicates": [RECORD_ID]}

    day_file = settings.sensor_log_dir / PROBE / "wlan-auth" / "2025-03-08.jsonl"
    ids = [json.loads(line)["id"] for line in day_file.read_text().splitlines()]
    assert ids == [RECORD_ID, other]


async def test_records_land_as_json_lines_per_probe_sensor_and_day(
    client: AsyncClient, as_probe: None, settings: Settings
) -> None:
    batch = [
        record("11111111-0000-4000-8000-000000000001"),
        record("11111111-0000-4000-8000-000000000002", time="2025-03-09T00:30:00Z"),
        record(
            "11111111-0000-4000-8000-000000000003",
            sensor="aruba-uplink",
            # Local time on the probe; the day is the UTC day.
            time="2025-03-09T00:30:00+02:00",
        ),
    ]
    response = await client.post("/probe/v1/records", json={"records": batch})
    assert response.status_code == 200, response.text

    root = settings.sensor_log_dir / PROBE
    files = sorted(str(path.relative_to(root)) for path in root.rglob("*.jsonl"))
    assert files == [
        "aruba-uplink/2025-03-08.jsonl",
        "wlan-auth/2025-03-08.jsonl",
        "wlan-auth/2025-03-09.jsonl",
    ]
    line = json.loads((root / "aruba-uplink" / "2025-03-08.jsonl").read_text())
    assert line["time"] == "2025-03-08T22:30:00Z"
    assert line["probe"] == PROBE


async def test_the_identity_in_the_body_is_ignored(
    client: AsyncClient, as_probe: None
) -> None:
    claimed = record(probe="mpp-hamburg-02")
    response = await client.post("/probe/v1/records", json={"records": [claimed]})
    assert response.status_code == 200, response.text

    await sign_in(client)
    detail = await client.get(f"/api/v1/sensor-logs/{RECORD_ID}")
    assert detail.json()["probe"] == PROBE


async def test_a_gap_record_is_stored_and_returned_as_a_gap(
    client: AsyncClient, as_probe: None
) -> None:
    gap = {
        "id": RECORD_ID,
        "sensor": "wlan-auth",
        "time": "2025-03-08T10:00:00Z",
        "result": "gap",
        "summary": "37 records dropped from a full buffer",
        "body": {
            "from": "2025-03-08T06:00:00Z",
            "until": "2025-03-08T09:45:00Z",
            "lost": 37,
        },
    }
    response = await client.post("/probe/v1/records", json={"records": [gap]})
    assert response.status_code == 200, response.text

    await sign_in(client)
    listed = await client.get("/api/v1/sensor-logs", params={**DAY, "result": "gap"})
    assert [item["result"] for item in listed.json()["items"]] == ["gap"]
    detail = await client.get(f"/api/v1/sensor-logs/{RECORD_ID}")
    assert detail.json()["body"]["lost"] == 37


# --- Who may report ----------------------------------------------------------
# No override here: these go through the real get_probe_identity.


async def test_an_enrolled_probe_is_known_by_the_header_the_proxy_sets(
    client: AsyncClient, project_dir: Path
) -> None:
    write_probe_inventory(project_dir, PROBE)
    response = await client.post(
        "/probe/v1/records",
        json={"records": [record()]},
        headers={"X-Probe-Identity": f"CN={PROBE}"},
    )
    assert response.status_code == 200, response.text

    await sign_in(client)
    detail = await client.get(f"/api/v1/sensor-logs/{RECORD_ID}")
    assert detail.json()["probe"] == PROBE


@pytest.mark.parametrize(
    "headers",
    [
        pytest.param({}, id="no identity"),
        pytest.param({"X-Probe-Identity": "CN=mpp-unknown-09"}, id="not enrolled"),
        pytest.param({"X-Probe-Identity": "CN=../probes/mpp-berlin-01"}, id="a path"),
    ],
)
async def test_an_unknown_identity_is_rejected(
    client: AsyncClient,
    project_dir: Path,
    settings: Settings,
    headers: dict[str, str],
) -> None:
    write_probe_inventory(project_dir, PROBE)
    response = await client.post(
        "/probe/v1/records", json={"records": [record()]}, headers=headers
    )
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "auth.probe_not_enrolled"
    assert not settings.sensor_log_dir.exists()


async def test_a_retired_probe_is_rejected_on_its_next_request(
    client: AsyncClient, project_dir: Path, settings: Settings
) -> None:
    write_probe_inventory(project_dir, PROBE)
    headers = {"X-Probe-Identity": f"CN={PROBE}"}
    first = await client.post(
        "/probe/v1/records", json={"records": [record()]}, headers=headers
    )
    assert first.status_code == 200, first.text

    (settings.probe_dir / f"{PROBE}.env").unlink()
    again = await client.post(
        "/probe/v1/records",
        json={"records": [record("5d7e2a90-3c4b-4f1e-8a6d-0e9b8c7a6f51")]},
        headers=headers,
    )
    assert again.status_code == 403, again.text


# --- Reading -----------------------------------------------------------------


async def test_reading_needs_a_signed_in_user(
    client: AsyncClient, as_probe: None
) -> None:
    await client.post("/probe/v1/records", json={"records": [record()]})
    for path in (
        "/api/v1/sensor-logs",
        f"/api/v1/sensor-logs/{RECORD_ID}",
        "/api/v1/sensor-logs/events",
    ):
        response = await client.get(path)
        assert response.status_code == 401, (path, response.text)


async def test_each_filter_narrows_the_list(
    client: AsyncClient, as_probe: None
) -> None:
    ids = [f"22222222-0000-4000-8000-00000000000{n}" for n in range(1, 6)]
    batch = [
        record(ids[0], result="ok", ssid="Example-Corp", raw="EAP success"),
        record(ids[1], result="error", ssid="Example-Guest", raw="dhclient: no lease"),
        record(ids[2], result="error", sensor="aruba-uplink", raw="link down"),
        record(ids[3], result="ok", time="2025-03-08T20:00:00Z", raw="EAP success"),
        record(ids[4], result="error", time="2025-03-07T20:00:00Z"),
    ]
    response = await client.post("/probe/v1/records", json={"records": batch})
    assert response.status_code == 200, response.text
    await sign_in(client)

    async def listed(**params: str) -> list[str]:
        answer = await client.get("/api/v1/sensor-logs", params={**DAY, **params})
        assert answer.status_code == 200, answer.text
        return sorted(item["id"] for item in answer.json()["items"])

    assert await listed() == sorted(ids[:4])
    assert await listed(probe=PROBE) == sorted(ids[:4])
    assert await listed(probe="mpp-hamburg-02") == []
    assert await listed(sensor="aruba-uplink") == [ids[2]]
    assert await listed(ssid="Example-Guest") == [ids[1]]
    assert await listed(result="ok") == sorted([ids[0], ids[3]])
    assert await listed(q="NO LEASE") == [ids[1]]
    assert await listed(since="2025-03-08T12:00:00Z") == [ids[3]]
    assert await listed(since="2025-03-07T00:00:00Z") == sorted(ids)
    bad = await client.get("/api/v1/sensor-logs", params={"result": "pending"})
    assert bad.status_code == 422


async def test_the_text_search_matches_raw_output_as_it_was_written(
    client: AsyncClient, as_probe: None
) -> None:
    """Quotes and backslashes are searched for as the supplicant printed
    them, not in the escaped form they take in the stored JSON."""
    quoted = "66666666-0000-4000-8000-000000000001"
    other = "66666666-0000-4000-8000-000000000002"
    batch = [
        record(quoted, raw='wlan0: SSID "Example-Corp" rejected, user DOMAIN\\alice'),
        record(other, raw="wlan0: CTRL-EVENT-DISCONNECTED reason=3"),
    ]
    response = await client.post("/probe/v1/records", json={"records": batch})
    assert response.status_code == 200, response.text
    await sign_in(client)

    async def listed(text: str) -> list[str]:
        answer = await client.get("/api/v1/sensor-logs", params={**DAY, "q": text})
        assert answer.status_code == 200, answer.text
        return [item["id"] for item in answer.json()["items"]]

    assert await listed('SSID "Example-Corp"') == [quoted]
    assert await listed("DOMAIN\\alice") == [quoted]
    # Field names and JSON punctuation are not part of what was written.
    assert await listed("supplicant_lines") == []
    assert await listed('", "') == []


async def test_without_a_time_range_the_last_24_hours_are_listed(
    client: AsyncClient, as_probe: None
) -> None:
    now = datetime.now(UTC)
    recent = "33333333-0000-4000-8000-000000000001"
    old = "33333333-0000-4000-8000-000000000002"
    batch = [
        record(recent, time=(now - timedelta(hours=2)).isoformat()),
        record(old, time=(now - timedelta(hours=30)).isoformat()),
    ]
    await client.post("/probe/v1/records", json={"records": batch})
    await sign_in(client)

    listed = await client.get("/api/v1/sensor-logs")
    assert [item["id"] for item in listed.json()["items"]] == [recent]


async def test_the_list_pages_newest_first(client: AsyncClient, as_probe: None) -> None:
    ids = [f"44444444-0000-4000-8000-00000000000{n}" for n in range(5)]
    batch = [
        record(record_id, time=f"2025-03-08T1{n}:00:00Z")
        for n, record_id in enumerate(ids)
    ]
    await client.post("/probe/v1/records", json={"records": batch})
    await sign_in(client)

    first = await client.get("/api/v1/sensor-logs", params={**DAY, "limit": 2})
    second = await client.get(
        "/api/v1/sensor-logs", params={**DAY, "limit": 2, "offset": 2}
    )
    assert first.json()["total"] == 5
    assert [item["id"] for item in first.json()["items"]] == [ids[4], ids[3]]
    assert [item["id"] for item in second.json()["items"]] == [ids[2], ids[1]]


async def test_an_unknown_record_is_not_found(client: AsyncClient) -> None:
    await sign_in(client)
    response = await client.get(f"/api/v1/sensor-logs/{RECORD_ID}")
    assert response.status_code == 404


# --- Announcing and forgetting -----------------------------------------------


async def test_new_records_are_announced_on_the_event_stream(
    client: AsyncClient, as_probe: None
) -> None:
    broadcaster = get_broadcaster()
    queue = await broadcaster.register(sensor_log_topic())
    try:
        await client.post("/probe/v1/records", json={"records": [record()]})
        # The same batch again is not news.
        await client.post("/probe/v1/records", json={"records": [record()]})
        events = [queue.get_nowait() for _ in range(queue.qsize())]
    finally:
        await broadcaster.unregister(sensor_log_topic(), queue)

    assert [event.kind for event in events] == ["sensor_log.record"]
    assert events[0].payload["id"] == RECORD_ID
    assert events[0].payload["probe"] == PROBE
    assert "body" not in events[0].payload


async def test_cleanup_removes_day_files_older_than_the_retention(
    client: AsyncClient, as_probe: None, settings: Settings
) -> None:
    """Fourteen days of retention keep today and the thirteen days before
    it - fourteen day files, not fifteen."""
    assert settings.sensor_log_retention_days == 14
    today = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
    kept = "55555555-0000-4000-8000-000000000001"
    expired = "55555555-0000-4000-8000-000000000002"
    batch = [
        record(kept, time=(today - timedelta(days=13)).isoformat()),
        record(expired, time=(today - timedelta(days=14)).isoformat()),
    ]
    await client.post("/probe/v1/records", json={"records": batch})

    await SensorLogCleanup(settings=settings).run_once()

    await sign_in(client)
    listed = await client.get(
        "/api/v1/sensor-logs",
        params={"since": (today - timedelta(days=30)).isoformat()},
    )
    assert [item["id"] for item in listed.json()["items"]] == [kept]
    remaining = list((settings.sensor_log_dir / PROBE).rglob("*.jsonl"))
    assert len(remaining) == 1


async def test_the_streams_fold_runs_that_ended_the_same_way(
    client: AsyncClient, as_probe: None
) -> None:
    # A network checked every minute: OK, one failure, OK again - and a
    # second network beside it. The failure must stay its own line.
    def run(n: int, result: str, ssid: str = "Example-Corp") -> dict[str, Any]:
        return record(
            f"55555555-0000-4000-8000-{n:012d}",
            time=f"2025-03-08T10:{n:02d}:00Z",
            result=result,
            ssid=ssid,
        )

    batch = [run(n, "ok") for n in range(0, 10)]
    batch.append(run(10, "error"))
    batch += [run(n, "ok") for n in range(11, 30)]
    batch.append(run(40, "ok", ssid="Example-Guest"))
    await client.post("/probe/v1/records", json={"records": batch})
    await sign_in(client)

    response = await client.get(
        "/api/v1/sensor-logs/streams", params={**DAY, "probe": PROBE}
    )
    assert response.status_code == 200, response.text
    streams = response.json()
    assert [(s["sensor"], s["ssid"]) for s in streams] == [
        ("wlan-auth", "Example-Corp"),
        ("wlan-auth", "Example-Guest"),
    ]
    corp = streams[0]
    assert corp["total"] == 30
    assert corp["results"] == {"ok": 29, "error": 1}
    assert [(s["result"], s["count"]) for s in corp["segments"]] == [
        ("ok", 19),
        ("error", 1),
        ("ok", 10),
    ]
    newest = corp["segments"][0]
    assert newest["first"]["time"].startswith("2025-03-08T10:11")
    assert newest["last"]["time"].startswith("2025-03-08T10:29")
    assert corp["more_segments"] == 0

    capped = await client.get(
        "/api/v1/sensor-logs/streams",
        params={**DAY, "probe": PROBE, "segments": 2},
    )
    assert [s["count"] for s in capped.json()[0]["segments"]] == [19, 1]
    assert capped.json()[0]["more_segments"] == 1


async def test_the_timeline_slices_a_sensor_into_buckets_per_network(
    client: AsyncClient, as_probe: None
) -> None:
    # One run a minute from 10:00. A single failure at 10:05 between passing
    # runs, two failures in a row at 10:20 and 10:21, nothing after 10:29,
    # and a second network with one run.
    def run(n: int, result: str, ssid: str = "Example-Corp") -> dict[str, Any]:
        return record(
            f"66666666-0000-4000-8000-{n:012d}",
            time=f"2025-03-08T10:{n:02d}:00Z",
            result=result,
            ssid=ssid,
        )

    batch = [run(n, "error" if n in (5, 20, 21) else "ok") for n in range(30)]
    batch.append(run(40, "ok", ssid="Example-Guest"))
    batch.append(record("66666666-0000-4000-8000-999999999999", sensor="aruba-uplink"))
    await client.post("/probe/v1/records", json={"records": batch})
    await sign_in(client)

    response = await client.get(
        "/api/v1/sensor-logs/timeline",
        params={
            "probe": PROBE,
            "sensor": "wlan-auth",
            "since": "2025-03-08T10:00:00Z",
            "until": "2025-03-08T11:00:00Z",
            "bucket": 600,
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["bucket_seconds"] == 600
    assert body["start"].startswith("2025-03-08T10:00")
    assert [s["ssid"] for s in body["streams"]] == ["Example-Corp", "Example-Guest"]

    corp = body["streams"][0]
    assert [b["state"] for b in corp["buckets"]] == [
        "outlier",
        "ok",
        "failing",
        # 10:30 is still within a minute and a half of the run at 10:29.
        "ok",
        "none",
        "none",
    ]
    assert corp["buckets"][2]["error"] == 2
    assert corp["buckets"][2]["code"] == "eap_failure"
    assert (corp["ok"], corp["error"]) == (27, 3)
    assert corp["success_rate"] == pytest.approx(0.9)
    # 30 runs over the four buckets they cover: 45 an hour, the last bucket
    # held only the tail of the run at 10:29.
    assert corp["runs_per_hour"] == pytest.approx(45)
    assert corp["last_failure"]["time"].startswith("2025-03-08T10:21")


async def test_a_failure_at_the_newest_end_counts_as_failing(
    client: AsyncClient, as_probe: None
) -> None:
    batch = [
        record(
            f"77777777-0000-4000-8000-{n:012d}",
            time=f"2025-03-08T10:{n:02d}:00Z",
            result="error" if n == 9 else "ok",
        )
        for n in range(10)
    ]
    await client.post("/probe/v1/records", json={"records": batch})
    await sign_in(client)

    response = await client.get(
        "/api/v1/sensor-logs/timeline",
        params={
            "probe": PROBE,
            "sensor": "wlan-auth",
            "since": "2025-03-08T10:00:00Z",
            "until": "2025-03-08T10:10:00Z",
            "bucket": 300,
        },
    )
    states = [b["state"] for b in response.json()["streams"][0]["buckets"]]
    assert states == ["ok", "failing"]


async def test_the_timeline_caps_the_number_of_buckets(
    client: AsyncClient, as_probe: None
) -> None:
    await sign_in(client)
    response = await client.get(
        "/api/v1/sensor-logs/timeline",
        params={
            "probe": PROBE,
            "sensor": "wlan-auth",
            "since": "2024-01-01T00:00:00Z",
            "until": "2025-03-08T00:00:00Z",
            "bucket": 300,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["streams"] == []
    start = datetime.fromisoformat(response.json()["start"])
    assert datetime(2025, 3, 8, tzinfo=UTC) - start <= timedelta(seconds=300 * 1000)


async def test_a_sensor_that_runs_rarely_covers_the_buckets_in_between(
    client: AsyncClient, as_probe: None
) -> None:
    # Every half hour from 08:00 to 10:00, then nothing until 12:00. The
    # 15-minute buckets between two runs belong to the run before them; the
    # two hours of silence do not.
    times = ["08:00", "08:30", "09:00", "09:30", "10:00", "12:00"]
    batch = [
        record(
            f"88888888-0000-4000-8000-{n:012d}",
            time=f"2025-03-08T{moment}:00Z",
            result="error" if moment in ("09:00", "09:30") else "ok",
        )
        for n, moment in enumerate(times)
    ]
    await client.post("/probe/v1/records", json={"records": batch})
    await sign_in(client)

    response = await client.get(
        "/api/v1/sensor-logs/timeline",
        params={
            "probe": PROBE,
            "sensor": "wlan-auth",
            "since": "2025-03-08T08:00:00Z",
            "until": "2025-03-08T12:15:00Z",
            "bucket": 900,
        },
    )
    corp = response.json()["streams"][0]
    states = [b["state"] for b in corp["buckets"]]
    assert states[:8] == [
        "ok",  # 08:00
        "ok",
        "ok",  # 08:30
        "ok",
        "failing",  # 09:00
        "failing",
        "failing",  # 09:30
        "failing",
    ]
    assert states[8:11] == ["ok", "ok", "ok"]  # 10:00 and its interval
    assert set(states[11:16]) == {"none"}
    assert states[16] == "ok"  # 12:00
    # Six runs over the three hours they cover: twice an hour.
    assert corp["runs_per_hour"] == pytest.approx(2)


async def test_without_a_sensor_the_timeline_covers_every_sensor_of_the_probe(
    client: AsyncClient, as_probe: None
) -> None:
    batch = [
        record("99999999-0000-4000-8000-000000000001", result="ok"),
        record(
            "99999999-0000-4000-8000-000000000002",
            sensor="aruba-uplink",
            ssid="",
            result="ok",
        ),
    ]
    await client.post("/probe/v1/records", json={"records": batch})
    await sign_in(client)
    response = await client.get(
        "/api/v1/sensor-logs/timeline",
        params={**DAY, "probe": PROBE, "bucket": 3600},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["sensor"] is None
    assert [s["sensor"] for s in body["streams"]] == ["aruba-uplink", "wlan-auth"]
    assert len(body["streams"][0]["buckets"]) == 24


async def test_a_network_that_stopped_while_the_others_went_on_has_ended(
    client: AsyncClient, as_probe: None
) -> None:
    # A changed configuration: "Old-SSID" ran every minute until 10:09, the
    # new one from 10:10 on. Three minutes without a run while the sensor
    # kept measuring the other means PRTG no longer asks for it.
    def run(n: int, ssid: str) -> dict[str, Any]:
        return record(
            f"aaaaaaaa-0000-4000-8000-{n:012d}",
            time=f"2025-03-08T10:{n:02d}:00Z",
            result="ok",
            ssid=ssid,
        )

    batch = [run(n, "Old-SSID") for n in range(10)]
    batch += [run(n, "New-SSID") for n in range(10, 30)]
    await client.post("/probe/v1/records", json={"records": batch})
    await sign_in(client)
    response = await client.get(
        "/api/v1/sensor-logs/timeline",
        params={**DAY, "probe": PROBE, "sensor": "wlan-auth", "bucket": 900},
    )
    streams = {s["ssid"]: s for s in response.json()["streams"]}
    assert streams["Old-SSID"]["ended"] is True
    assert streams["Old-SSID"]["last_run"].startswith("2025-03-08T10:09")
    assert streams["New-SSID"]["ended"] is False


async def test_a_probe_that_went_quiet_has_not_ended_its_networks(
    client: AsyncClient, as_probe: None
) -> None:
    # Both networks stop at the same time: the probe went offline, which is
    # not a configuration nobody asks for.
    batch = [
        record(
            f"bbbbbbbb-0000-4000-8000-{n:012d}",
            time=f"2025-03-08T10:{n % 10:02d}:00Z",
            result="ok",
            ssid="Corp" if n < 10 else "Guest",
        )
        for n in range(20)
    ]
    await client.post("/probe/v1/records", json={"records": batch})
    await sign_in(client)
    response = await client.get(
        "/api/v1/sensor-logs/timeline",
        params={**DAY, "probe": PROBE, "sensor": "wlan-auth", "bucket": 900},
    )
    assert [s["ended"] for s in response.json()["streams"]] == [False, False]


def variant_run(n: int, result: str, variant: str | None) -> dict[str, Any]:
    """A run of "corp-wifi" at 10:nn, with or without a variant (--profile)."""
    entry = record(
        f"cccccccc-0000-4000-8000-{n:012d}",
        time=f"2025-03-08T10:{n:02d}:00Z",
        result=result,
        ssid="corp-wifi",
    )
    if variant is not None:
        entry["body"]["profile"] = variant
    return entry


async def test_two_variants_of_one_ssid_are_rows_of_their_own(
    client: AsyncClient, as_probe: None
) -> None:
    # The same SSID twice on one probe: signing in with PEAP never fails,
    # the EAP-TLS variant fails every second run. Folded into one row the
    # success rate would read 75 % and hide which configuration is broken.
    # Runs from before the variant was recorded stay in the plain row.
    batch = [variant_run(n, "ok", "corp-peap") for n in range(0, 20, 2)]
    batch += [
        variant_run(n, "error" if n % 4 == 1 else "ok", "corp-certauth")
        for n in range(1, 21, 2)
    ]
    batch += [variant_run(n, "ok", None) for n in (40, 41)]
    await client.post("/probe/v1/records", json={"records": batch})
    await sign_in(client)

    response = await client.get(
        "/api/v1/sensor-logs/timeline",
        params={**DAY, "probe": PROBE, "sensor": "wlan-auth", "bucket": 900},
    )
    assert response.status_code == 200, response.text
    streams = response.json()["streams"]
    assert [(s["ssid"], s["variant"]) for s in streams] == [
        ("corp-wifi", None),
        ("corp-wifi", "corp-certauth"),
        ("corp-wifi", "corp-peap"),
    ]
    plain, certauth, peap = streams
    assert (plain["ok"], plain["error"]) == (2, 0)
    assert (certauth["ok"], certauth["error"]) == (5, 5)
    assert certauth["success_rate"] == pytest.approx(0.5)
    assert certauth["last_failure"]["variant"] == "corp-certauth"
    assert certauth["last_failure"]["time"].startswith("2025-03-08T10:17")
    assert (peap["ok"], peap["error"]) == (10, 0)
    assert peap["success_rate"] == pytest.approx(1.0)
    assert peap["last_failure"] is None
    # One run every two minutes per variant, not one a minute for the SSID.
    assert peap["runs_per_hour"] == pytest.approx(10 / 0.5)


async def test_the_list_filters_by_variant_and_names_it(
    client: AsyncClient, as_probe: None
) -> None:
    batch = [
        variant_run(0, "ok", "corp-peap"),
        variant_run(1, "error", "corp-certauth"),
        variant_run(2, "ok", None),
    ]
    await client.post("/probe/v1/records", json={"records": batch})
    await sign_in(client)

    response = await client.get(
        "/api/v1/sensor-logs",
        params={**DAY, "probe": PROBE, "variant": "corp-certauth"},
    )
    assert response.status_code == 200, response.text
    items = response.json()["items"]
    assert [item["variant"] for item in items] == ["corp-certauth"]

    everything = await client.get("/api/v1/sensor-logs", params={**DAY, "probe": PROBE})
    assert sorted((item["variant"] or "") for item in everything.json()["items"]) == [
        "",
        "corp-certauth",
        "corp-peap",
    ]
