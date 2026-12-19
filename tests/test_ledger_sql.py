"""The SQL reports, on a ledger written by hand so every expected number can be worked out by eye."""
import json

import pytest

from llmserve import ledger


def row(ts, key, outcome, prompt=0, completion=0, backend="", attempts=1, ttft=0.0, total=0.0):
    status = {"ok": 200, "cached": 200, "rate_limited_tokens": 429, "rate_limited_requests": 429, "upstream_error": 502, "no_backend": 503, "unauthorized": 401}[outcome]
    return {"ts": ts, "id": f"cmpl-{ts}", "key": key, "status": status, "outcome": outcome, "prompt_tokens": prompt, "completion_tokens": completion,
            "cached": outcome == "cached", "stream": False, "backend": backend, "attempts": attempts, "ttft_ms": ttft, "total_ms": total}


@pytest.fixture
def con(tmp_path):
    rows = [
        row(1_000, "a", "ok", 10, 20, "r0", 1, 5.0, 50.0),
        row(1_500, "a", "ok", 10, 30, "r1", 2, 7.0, 70.0),
        row(2_000, "a", "cached", attempts=0),
        row(2_500, "a", "rate_limited_tokens", attempts=0),
        row(3_000, "b", "ok", 100, 400, "r0", 1, 9.0, 90.0),
        row(61_500, "b", "ok", 100, 400, "r0", 1, 11.0, 110.0),
        row(62_000, "b", "upstream_error", 0, 0, "r1", 3),
        row(62_500, "", "unauthorized", attempts=0),
    ]
    path = tmp_path / "ledger.ndjson"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return ledger.connect(path, price_prompt=1.0, price_completion=2.0)


def test_usage_by_key(con):
    rows = ledger.run(con, "usage_by_key")
    assert [r["key"] for r in rows] == ["b", "a"]                      # most expensive first; no row for the empty key
    a, b = rows[1], rows[0]
    assert (a["requests"], a["served_by_model"], a["served_from_cache"], a["rate_limited"]) == (4, 2, 1, 1)
    assert (a["prompt_tokens"], a["completion_tokens"]) == (20, 50)
    assert a["cost"] == pytest.approx((20 * 1.0 + 50 * 2.0) / 1e6)
    assert b["cost"] == pytest.approx((200 * 1.0 + 800 * 2.0) / 1e6)


def test_outcomes_sum_to_100_percent(con):
    rows = ledger.run(con, "outcomes")
    assert rows[0] == {"outcome": "ok", "requests": 4, "percent": 50.0}
    assert sum(r["requests"] for r in rows) == 8 and sum(r["percent"] for r in rows) == pytest.approx(100.0)


def test_latency_by_backend_uses_served_requests_only(con):
    rows = {r["backend"]: r for r in ledger.run(con, "latency_by_backend")}
    assert rows["r0"]["requests"] == 3 and rows["r0"]["ttft_p50_ms"] == 9.0 and rows["r0"]["total_p50_ms"] == 90.0
    assert rows["r1"]["requests"] == 1 and rows["r1"]["mean_attempts"] == 2.0


def test_peak_tokens_per_minute_uses_a_sliding_window(con):
    rows = {r["key"]: r["peak_tokens_in_60s"] for r in ledger.run(con, "peak_tokens_per_minute")}
    assert rows == {"a": 70, "b": 1000}       # b's two requests are 58.5 s apart, so both fall in one window


def test_retries(con):
    assert ledger.run(con, "retries") == [
        {"attempts": 1, "requests": 3, "served": 3}, {"attempts": 2, "requests": 1, "served": 1}, {"attempts": 3, "requests": 1, "served": 0}]


def test_per_second_timeline(con):
    rows = {r["second"]: r for r in ledger.run(con, "per_second")}
    assert rows[0]["requests"] == 2 and rows[0]["served"] == 2 and rows[0]["retried"] == 1
    assert rows[61]["failed"] == 1 and rows[1]["served"] == 1


def test_every_named_query_runs(con):
    names = set(ledger.queries())
    assert names == {"usage_by_key", "outcomes", "latency_by_backend", "peak_tokens_per_minute", "retries", "per_second"}
    for name in names:
        ledger.run(con, name)
