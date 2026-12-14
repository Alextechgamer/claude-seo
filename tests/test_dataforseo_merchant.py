"""
Tests for scripts/dataforseo_merchant.py. All HTTP is mocked; no real
DataForSEO calls are made.

- R114: a terminal task-level failure inside a successful envelope (with an
  empty or null result) must surface as a structured failure, never as an
  empty market, and a comparison where both sources failed must not report
  success.
- R253: the price median must average the middle pair for even-sized lists.
"""

from __future__ import annotations

import argparse
import importlib
import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

pytest.importorskip("requests")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
merchant = importlib.import_module("dataforseo_merchant")


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


POST_OK = {"status_code": 20000, "tasks": [{"id": "task-1", "status_code": 20100}]}


def _envelope(task_status, result, message="Task failed"):
    return {
        "status_code": 20000,
        "status_message": "Ok.",
        "tasks": [{"id": "task-1", "status_code": task_status,
                   "status_message": message, "result": result}],
    }


def _products(*prices):
    return [{"items": [{"title": f"p{i}", "price": p} for i, p in enumerate(prices)]}]


@pytest.fixture
def api(monkeypatch):
    """Route merchant HTTP calls to canned responses, keyed by marketplace."""
    responses: dict[str, dict] = {}

    def fake_post(url, **_kw):
        return _Resp(POST_OK)

    def fake_get(url, **_kw):
        key = "amazon" if "/amazon/" in url else "google"
        return _Resp(responses[key])

    monkeypatch.setenv("DATAFORSEO_USERNAME", "user")
    monkeypatch.setenv("DATAFORSEO_PASSWORD", "pass")
    monkeypatch.setattr(merchant.requests, "post", fake_post)
    monkeypatch.setattr(merchant.requests, "get", fake_get)
    monkeypatch.setattr(merchant.time, "sleep", lambda _s: None)
    return responses


def _args(**kw):
    base = dict(keyword="widget", location=2840, language="en", depth=10,
                marketplace="google", sort_by=None, price_min=None, price_max=None)
    base.update(kw)
    return argparse.Namespace(**base)


def _call(fn, args):
    buf = io.StringIO()
    with redirect_stdout(buf):
        fn(args)
    return json.loads(buf.getvalue())


@pytest.mark.parametrize("result", [[], None])
def test_failed_task_in_successful_envelope_is_a_structured_failure(api, result):
    api["google"] = _envelope(40501, result, "Invalid Field")
    out = _call(merchant.cmd_search, _args())
    assert out["error"] == "task_error"
    assert out["status_code"] == 40501
    assert out.get("status") != "success"

    out = _call(merchant.cmd_sellers, _args())
    assert out["error"] == "task_error"


def test_null_result_on_completed_task_does_not_crash(api):
    api["google"] = _envelope(20000, None, "Ok.")
    out = _call(merchant.cmd_search, _args())
    assert out["status"] == "success"
    assert out["total_results"] == 0
    assert out["summary"]["price_median"] is None


def test_comparison_with_two_failed_sources_is_not_success(api):
    api["google"] = _envelope(40501, None)
    api["amazon"] = _envelope(40501, [])
    out = _call(merchant.cmd_compare, _args())
    assert out["status"] == "error"
    assert sorted(out["failed_sources"]) == ["amazon", "google"]


def test_comparison_with_one_failed_source_is_partial(api):
    api["google"] = _envelope(20000, _products(10, 30), "Ok.")
    api["amazon"] = _envelope(40501, None)
    out = _call(merchant.cmd_compare, _args())
    assert out["status"] == "partial"
    assert out["failed_sources"] == ["amazon"]
    assert out["comparison"]["google"]["price_median"] == 20


@pytest.mark.parametrize(
    "prices, expected",
    [((), None), ((10,), 10), ((10, 30), 20), ((40, 10, 30, 20), 25)],
)
def test_price_median_in_search_and_compare(api, prices, expected):
    api["google"] = _envelope(20000, _products(*prices), "Ok.")
    api["amazon"] = _envelope(20000, _products(*prices), "Ok.")

    out = _call(merchant.cmd_search, _args())
    assert out["summary"]["price_median"] == expected

    out = _call(merchant.cmd_compare, _args())
    assert out["status"] == "success"
    for marketplace in ("google", "amazon"):
        assert out["comparison"][marketplace]["price_median"] == expected
