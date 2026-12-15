from app.infrastructure.nats import TrafficCounter, _traffic_counters


def test_traffic_exposes_only_valid_counters_of_enrolled_accounts() -> None:
    row = {
        "authorized_user": "probe-a",
        "cid": 18,
        "start": "2026-12-15T12:13:14Z",
        "in_msgs": 4,
        "out_msgs": 0,
    }
    data = {
        "connections": [
            row,
            row | {"authorized_user": "core"},
            row | {"start": ""},
            row | {"out_msgs": -1},
            row | {"in_msgs": True},
            None,
        ]
    }
    assert _traffic_counters(data, {"probe-a"}) == [
        TrafficCounter("probe-a", "18/2026-12-15T12:13:14Z", 4, 0)
    ]
    assert not _traffic_counters(None, {"probe-a"})
