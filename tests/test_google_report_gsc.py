"""
GSC sections of scripts/google_report.py.

- R116: a totals-only (dimensionless) Search Console payload, whose rows
  carry ``keys == []``, must render totals without a query chart, a query
  table or an exception.
- R117: the query count is distinct queries, not rows (query+page returns a
  row per pair), and totals flagged ``totals_complete: False`` are labelled
  as a partial sum everywhere they are summarised.

Charts need matplotlib, which is optional here; the paths under test return
before any chart dependency is touched.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from unittest.mock import patch

_SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import google_report  # noqa: E402

AGGREGATE_GSC = {
    "property": "sc-domain:example.com",
    "date_range": {"start": "2026-11-01", "end": "2026-11-28"},
    "rows": [{"keys": [], "clicks": 7, "impressions": 420, "ctr": 1.67, "position": 12.3}],
    "totals": {"clicks": 7, "impressions": 420, "ctr": 1.67, "position": 12.3},
    "totals_source": "dimensionless_query",
    "totals_complete": True,
    "quick_wins": [],
    "warnings": [],
    "row_count": 1,
    "error": None,
}

PARTIAL_GSC = {
    "property": "sc-domain:example.com",
    "date_range": {"start": "2026-11-01", "end": "2026-11-28"},
    "rows": [
        {"keys": ["blue widgets", "https://example.com/a"], "query": "blue widgets",
         "page": "https://example.com/a", "clicks": 3, "impressions": 100,
         "ctr": 3.0, "position": 4.2},
        {"keys": ["blue widgets", "https://example.com/b"], "query": "blue widgets",
         "page": "https://example.com/b", "clicks": 1, "impressions": 50,
         "ctr": 2.0, "position": 8.0},
    ],
    "totals": {"clicks": 4, "impressions": 150, "ctr": 2.67, "position": 0},
    "totals_source": "partial_row_sum",
    "totals_complete": False,
    "quick_wins": [],
    "warnings": ["The dimensionless totals query failed. Reported totals are an "
                 "incomplete sum of returned rows."],
    "row_count": 2,
    "error": None,
}


_real_chart_top_queries = google_report.chart_top_queries


def _no_chart_for_queries(data, output_dir):
    if google_report._gsc_query_rows(data):
        return ""
    # Aggregate input must short-circuit before any chart dependency.
    return _real_chart_top_queries(data, output_dir)


def _html_report(tmp_path: Path, report_type: str, data: dict) -> tuple[dict, str]:
    # The bar chart itself needs matplotlib (optional here); the labels and
    # sections under test do not, so a query chart is stubbed out.
    with patch.object(google_report, "chart_top_queries", _no_chart_for_queries), \
         patch.object(google_report, "plt", None), \
         patch.object(google_report, "np", None), \
         patch.object(google_report, "HTML", None), \
         patch.object(google_report, "_CHART_IMPORT_ERROR", ImportError("missing")):
        result = google_report.generate_report(
            report_type, data, "example.com", tmp_path, output_format="html",
        )
    assert result["error"] is None, result["error"]
    return result, Path(result["files"][0]).read_text(encoding="utf-8")


def test_aggregate_rows_skip_query_chart_without_chart_dependencies(tmp_path: Path) -> None:
    with patch.object(google_report, "plt", None), \
         patch.object(google_report, "_CHART_IMPORT_ERROR", ImportError("missing")):
        assert google_report.chart_top_queries(AGGREGATE_GSC, tmp_path) == ""


def test_totals_only_report_renders_totals_without_query_sections(tmp_path: Path) -> None:
    _, html = _html_report(tmp_path, "gsc-performance", {"gsc": AGGREGATE_GSC})
    assert "420" in html
    assert "Query Detail Table</h3>" not in html
    assert "Top Queries by Impressions</h3>" not in html
    assert "distinct search queries" not in html


def test_full_report_with_aggregate_gsc_does_not_crash(tmp_path: Path) -> None:
    _, html = _html_report(tmp_path, "full", {"gsc": AGGREGATE_GSC})
    assert "Search Console Performance" in html


def test_distinct_queries_and_partial_totals_are_labelled(tmp_path: Path) -> None:
    _, html = _html_report(tmp_path, "gsc-performance", {"gsc": PARTIAL_GSC})
    assert "<strong>1</strong> distinct search queries" in html
    assert "Query Detail Table</h3>" in html
    assert "Partial data:" in html
    assert "Clicks (partial sum)" in html
    assert "Impressions (partial sum)" in html
    assert "Total Impressions" not in html


def test_full_report_summary_cards_flag_partial_totals(tmp_path: Path) -> None:
    _, html = _html_report(tmp_path, "full", {"gsc": PARTIAL_GSC})
    assert "Clicks (partial sum)" in html
    assert "Total Clicks" not in html


def test_page_only_rows_are_not_shown_as_queries() -> None:
    row = {"keys": ["https://example.com/a"], "page": "https://example.com/a"}
    assert google_report._gsc_query_label(row) is None
    assert google_report._gsc_query_label({"keys": ["legacy query"]}) == "legacy query"
    assert google_report._gsc_query_label({"keys": []}) is None
