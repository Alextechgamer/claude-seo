"""
Tests for extensions/banana/scripts/batch.py: CSV batch planner.

Covers two review findings:
- R111: a short row (prompt only) under a header that declares optional
  columns must get defaults, not crash on ``None.strip()``.
- R252: stdout must be exactly one JSON document, even when some rows are
  invalid; human-readable diagnostics go to stderr.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
_SCRIPT = _REPO / "extensions" / "banana" / "scripts" / "batch.py"
MODEL = "test-model"


def _run(csv_path: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(_SCRIPT), "--csv", str(csv_path), "--model", MODEL],
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_prompt_only_row_gets_defaults(tmp_path: Path) -> None:
    csv_path = tmp_path / "req.csv"
    csv_path.write_text(
        "prompt,ratio,resolution,model,preset\n"
        "coffee shop hero\n"
        "team photo,16:9\n",
        encoding="utf-8",
    )
    result = _run(csv_path)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["status"] == "ok"
    assert data["errors"] == []
    first, second = data["rows"]
    assert first == {
        "row": 2,
        "prompt": "coffee shop hero",
        "ratio": "1:1",
        "resolution": "1K",
        "model": MODEL,
        "preset": None,
    }
    assert second["ratio"] == "16:9"
    assert second["resolution"] == "1K"
    assert second["model"] == MODEL


def test_mixed_validity_stdout_is_single_json_document(tmp_path: Path) -> None:
    csv_path = tmp_path / "req.csv"
    csv_path.write_text(
        "prompt,ratio,resolution\n"
        "product shot,4:3,2K\n"
        ",1:1,1K\n",
        encoding="utf-8",
    )
    result = _run(csv_path)
    assert result.returncode == 0, result.stderr
    data = json.loads(result.stdout)  # whole stdout must parse
    assert data["status"] == "partial"
    assert data["total_count"] == 1
    assert data["rows"][0]["prompt"] == "product shot"
    assert data["errors"] == ["Row 3: missing prompt"]
    assert "missing prompt" in result.stderr


def test_absent_prompt_on_short_row_is_reported_cleanly(tmp_path: Path) -> None:
    csv_path = tmp_path / "req.csv"
    # Blank-prompt row with trailing cells omitted, and no valid rows.
    csv_path.write_text("prompt,ratio,resolution\n\"\"\n", encoding="utf-8")
    result = _run(csv_path)
    assert result.returncode == 1
    data = json.loads(result.stdout)
    assert data["error"] is True
    assert data["rows"] == []
    assert data["errors"] == ["Row 2: missing prompt"]
    assert "Traceback" not in result.stderr
