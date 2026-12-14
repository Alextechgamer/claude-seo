"""
R115: period users must not be the sum of daily distinct-user counts.

google-analytics-data may not be installed, so the GA4 client library and
the credential helper are replaced with small stand-ins. No GA4 call is
ever made.
"""

from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


class _Req(SimpleNamespace):
    """Stand-in for every GA4 request/type class: keeps its kwargs."""

    def __init__(self, *args, **kwargs):
        super().__init__(**kwargs)


class _Filter(_Req):
    class StringFilter(_Req):
        class MatchType:
            EXACT = "EXACT"


class _OrderBy(_Req):
    DimensionOrderBy = _Req
    MetricOrderBy = _Req


def _row(dims, metrics):
    return SimpleNamespace(
        dimension_values=[SimpleNamespace(value=v) for v in dims],
        metric_values=[SimpleNamespace(value=str(v)) for v in metrics],
    )


class _FakeClient:
    """Same visitor on two days: daily users 1 + 1, period users 1."""

    def __init__(self):
        self.requests = []

    def run_report(self, request):
        self.requests.append(request)
        dims = [d.name for d in (getattr(request, "dimensions", None) or [])]
        if dims == ["date"]:
            rows = [
                _row(["20261201"], [1, 1, 3, 0.5, 30.0, 0.5]),
                _row(["20261202"], [1, 1, 2, 0.5, 30.0, 0.5]),
            ]
            return SimpleNamespace(rows=rows, property_quota=None)
        if dims == ["landingPage"]:
            return SimpleNamespace(rows=[], property_quota=None)
        if dims == []:
            return SimpleNamespace(rows=[_row([], [1])], property_quota=None)
        raise AssertionError(f"unexpected request dimensions {dims}")


@pytest.fixture
def ga4(monkeypatch):
    types_mod = types.ModuleType("google.analytics.data_v1beta.types")
    for name in ("DateRange", "Dimension", "FilterExpression", "Metric", "RunReportRequest"):
        setattr(types_mod, name, _Req)
    types_mod.Filter = _Filter
    types_mod.OrderBy = _OrderBy
    data_mod = types.ModuleType("google.analytics.data_v1beta")
    data_mod.BetaAnalyticsDataClient = object
    data_mod.types = types_mod

    for name, mod in {
        "google": sys.modules.get("google") or types.ModuleType("google"),
        "google.analytics": types.ModuleType("google.analytics"),
        "google.analytics.data_v1beta": data_mod,
        "google.analytics.data_v1beta.types": types_mod,
    }.items():
        monkeypatch.setitem(sys.modules, name, mod)

    auth_mod = types.ModuleType("google_auth")
    auth_mod.get_oauth_credentials = lambda scopes: object()
    auth_mod.load_config = lambda: {}
    monkeypatch.setitem(sys.modules, "google_auth", auth_mod)
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    monkeypatch.delitem(sys.modules, "ga4_report", raising=False)

    module = importlib.import_module("ga4_report")
    client = _FakeClient()
    monkeypatch.setattr(module, "_build_ga4_client", lambda: client)
    yield module, client
    sys.modules.pop("ga4_report", None)


def test_returning_visitor_counted_once_for_the_period(ga4):
    module, client = ga4
    report = module.organic_traffic_report("123", days=2)

    assert report["error"] is None
    assert [d["users"] for d in report["daily_data"]] == [1, 1]
    assert report["totals"]["users"] == 1
    assert report["totals"]["sessions"] == 2

    aggregate = [r for r in client.requests if not getattr(r, "dimensions", None)]
    assert len(aggregate) == 1
    assert [m.name for m in aggregate[0].metrics] == ["totalUsers"]
    assert aggregate[0].dimension_filter is not None


def test_failed_period_users_lookup_is_flagged_not_summed(ga4, monkeypatch):
    module, client = ga4
    original = client.run_report

    def flaky(request):
        if not getattr(request, "dimensions", None):
            raise RuntimeError("quota exhausted")
        return original(request)

    monkeypatch.setattr(client, "run_report", flaky)
    report = module.organic_traffic_report("123", days=2)
    assert report["totals"]["users"] is None
    assert "quota exhausted" in report["users_error"]
