from __future__ import annotations

from datetime import UTC, datetime

import pytest

from riskgate.ledger import views
from riskgate.ledger.analytics import calibration, compute_stats
from riskgate.ledger.demo import demo_store


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://gitlab.com/x", "https://gitlab.com/x"),
        (" http://localhost:8080/a ", "http://localhost:8080/a"),
        ("javascript:alert(1)", None),
        ("data:text/html,<b>x</b>", None),
        ("/relative", None),
        ("https://", None),
        (None, None),
        (42, None),
    ],
)
def test_safe_url(url, expected):
    assert views.safe_url(url) == expected


@pytest.mark.parametrize(
    ("value", "text"),
    [(None, "—"), (0.2345, "23%"), (0.0, "0%")],
)
def test_fmt_pct(value, text):
    assert views.fmt_pct(value) == text


def test_formatters():
    assert views.fmt_score(0.2) == "0.200"
    assert views.fmt_score(True) == "—"
    assert views.fmt_number(0.71600) == "0.716"
    assert views.fmt_number(2.0) == "2"
    assert views.fmt_number([1, 2]) == "2 items"
    assert views.fmt_minutes(14.2) == "14 min"
    assert views.fmt_minutes(150) == "2.5 h"
    assert views.fmt_when("2026-10-10T09:05:00Z") == "Oct 10, 09:05 UTC"
    assert views.fmt_when("garbage") == "—"
    assert views.humanize("area_failure_rate") == "Area failure rate"


def test_calibration_chart_geometry():
    chart = views.calibration_chart(
        calibration(
            [
                {"score": 0.1, "outcome": "promoted"},
                {"score": 0.9, "outcome": "rolled_back"},
                {"score": 0.95, "outcome": "rolled_back"},
            ]
        )
    )

    assert chart["diagonal"] == {
        "x1": chart["left"],
        "y1": chart["bottom"],
        "x2": chart["right"],
        "y2": chart["top"],
    }
    first, last = chart["points"]
    assert first["cy"] == chart["bottom"]  # observed 0%
    assert last["cy"] == chart["top"]  # observed 100%
    assert chart["left"] < first["cx"] < last["cx"] < chart["right"]
    assert last["r"] > first["r"] >= 4
    assert all(p["label_y"] < p["cy"] for p in chart["points"])


def test_autonomy_and_outcome_rows():
    stats = compute_stats(
        [
            {"autonomy": "hands-off", "outcome": "promoted", "score": 0.1},
            {"autonomy": "hands-off", "outcome": "rolled_back", "score": 0.2},
            {"autonomy": "assisted", "outcome": "human_review", "score": 0.8},
        ]
    )

    rows = views.autonomy_rows(stats)
    assert [(r["level"], r["count"], r["width"]) for r in rows] == [
        ("hands-off", 2, 100.0),
        ("supervised", 0, 0.0),
        ("assisted", 1, 50.0),
    ]
    outcomes = {r["label"]: r["count"] for r in views.outcome_rows(stats)}
    assert outcomes == {"Promoted": 1, "Rolled back": 1, "Waiting on a human": 1, "In flight": 0}


def test_trust_rows_sorted_by_risk():
    rows = views.trust_rows(
        {
            "areas": [
                {"area": "a", "successes": 9, "failures": 0, "failure_rate": 0.0526},
                {"area": "b", "successes": 0, "failures": 2, "failure_rate": 0.25},
                {"area": "c", "successes": 0, "failures": 0, "failure_rate": 0.1},
            ]
        }
    )

    assert [(r["area"], r["label"]) for r in rows] == [("b", "Watch"), ("c", "No history"), ("a", "Trusted")]
    assert rows[0]["width"] == 50.0


def test_timeline_orders_decisions_and_outcomes():
    record = {
        "score": 0.2,
        "autonomy": "hands-off",
        "context": {"created_at": "2026-10-10T12:00:00Z", "sha": "bbbbbbbbbbbb"},
        "history": [
            {
                "score": 0.6,
                "autonomy": "supervised",
                "sha": "aaaaaaaaaa",
                "created_at": "2026-10-10T11:00:00Z",
            }
        ],
        "outcome_history": [
            {"outcome": "promoted", "detail": "ok", "at": "2026-10-10T12:20:00.000Z"},
            {"outcome": "merged", "detail": "", "at": "2026-10-10T12:05:00.000Z"},
        ],
    }

    events = views.timeline(record)

    assert [e["title"] for e in events] == [
        "Scored 0.600 → Supervised",
        "Scored 0.200 → Hands-off",
        "Merged",
        "Promoted",
    ]
    assert events[0]["superseded"] and not events[1]["superseded"]
    assert events[1]["detail"] == "commit bbbbbbbb"


def test_contribution_rows_scale_to_the_largest():
    rows = views.contribution_rows(
        {
            "top_drivers": ["b"],
            "contributions": [
                {"feature": "a", "raw": 1, "value": 0.5, "weight": 1.0, "contribution": 0.5},
                {"feature": "b", "raw": 1, "value": 1.0, "weight": 2.0, "contribution": 2.0},
                {"feature": "c", "raw": 0, "value": 0.0, "weight": 1.0, "contribution": 0.0},
            ],
        }
    )

    assert [(r["feature"], r["width"], r["driver"]) for r in rows] == [
        ("b", 100.0, True),
        ("a", 25.0, False),
        ("c", 0.0, False),
    ]


def test_demo_data_is_consistent():
    store = demo_store(datetime(2026, 10, 9, 12, tzinfo=UTC))
    records = store.list_decisions()

    assert len(records) == 13
    assert {r["autonomy"] for r in records} == {"hands-off", "supervised", "assisted"}
    assert {"promoted", "rolled_back", "pending"} <= {r["outcome"] for r in records}
    assert any(r["history"] for r in records)
    for r in records:
        assert r["context"]["mr_url"].startswith("https://gitlab.example.com/")
        assert 0 <= r["score"] <= 1
    assert calibration(records)["finished"] >= 8
