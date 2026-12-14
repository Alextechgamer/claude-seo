"""
Tests for scripts/dataforseo_costs.py: spend-ledger integrity.

Regression cover for the lost-update race: the ledger used to take its file
lock twice, once to read and once to write, and drop it in between, so two
concurrent `log` calls both read the same ledger and the second overwrote the
first. A budget ledger that quietly under-reports spend is the one thing it
must not do.

Every test runs against an isolated CLAUDE_SEO_CONFIG_DIR, never the real
~/.config/claude-seo/ ledger.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]
_SCRIPT = _REPO / "scripts" / "dataforseo_costs.py"


def _run(config_dir: Path, *argv: str) -> subprocess.CompletedProcess:
    """Invoke the CLI in a subprocess with an isolated ledger."""
    env = dict(os.environ)
    env["CLAUDE_SEO_CONFIG_DIR"] = str(config_dir)
    return subprocess.run(
        [sys.executable, str(_SCRIPT), *argv],
        capture_output=True,
        text=True,
        env=env,
    )


def _entries(config_dir: Path) -> list[dict]:
    return json.loads((config_dir / "dataforseo-ledger.json").read_text())["entries"]


# ---------------------------------------------------------------------------
# concurrency: the reported bug
# ---------------------------------------------------------------------------


def test_concurrent_logs_do_not_lose_entries(tmp_path) -> None:
    """20 concurrent `log` calls must produce exactly 20 entries.

    Fails on the pre-fix code, which loses entries whenever two processes
    interleave their read-modify-write.
    """
    calls = 20
    unit_cost = 0.01

    with ThreadPoolExecutor(max_workers=calls) as pool:
        results = list(
            pool.map(
                lambda i: _run(
                    tmp_path, "log", "serp_organic_live_advanced", str(unit_cost),
                    "--note", f"call-{i}",
                ),
                range(calls),
            )
        )

    failed = [r for r in results if r.returncode != 0]
    assert not failed, f"{len(failed)} log calls failed: {failed[0].stderr}"

    entries = _entries(tmp_path)
    assert len(entries) == calls, (
        f"lost {calls - len(entries)} of {calls} concurrent writes"
    )

    notes = sorted(e["note"] for e in entries)
    assert notes == sorted(f"call-{i}" for i in range(calls)), "entries were clobbered"

    total = sum(e["cost"] for e in entries)
    assert total == pytest.approx(calls * unit_cost), "recorded spend under-reports"


def test_concurrent_log_and_reset_keep_the_ledger_parseable(tmp_path) -> None:
    """Interleaved writers must never leave a torn/unparseable ledger."""
    _run(tmp_path, "log", "serp_organic_live_advanced", "0.01")

    def job(i: int) -> subprocess.CompletedProcess:
        if i % 5 == 4:
            return _run(tmp_path, "reset", "--confirm")
        return _run(tmp_path, "log", "serp_organic_live_advanced", "0.01")

    with ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(job, range(10)))

    # The ledger must still be valid JSON with an entries list. Which entries
    # survive depends on reset ordering; that the file parses is the invariant.
    entries = _entries(tmp_path)
    assert isinstance(entries, list)

    result = json.loads(_run(tmp_path, "today").stdout)
    assert result["status"] == "today"


# ---------------------------------------------------------------------------
# durability
# ---------------------------------------------------------------------------


def test_corrupt_ledger_is_not_silently_zeroed(tmp_path) -> None:
    """A truncated ledger must fail closed, not restart the budget at zero.

    The old code caught JSONDecodeError and returned {"entries": []}, so the
    next write persisted an empty ledger and the entire spend history vanished.
    """
    tmp_path.mkdir(parents=True, exist_ok=True)
    ledger = tmp_path / "dataforseo-ledger.json"
    ledger.write_text('{"entries": [{"timestamp": "2026-01-01T00:00:00", "cos')

    result = _run(tmp_path, "log", "serp_organic_live_advanced", "0.01")
    assert result.returncode != 0, "corrupt ledger must not be silently accepted"
    payload = json.loads(result.stdout)
    assert payload["status"] == "error"
    assert "not valid JSON" in payload["message"]

    # The damaged file is left in place for inspection, not overwritten.
    assert ledger.read_text().endswith('"cos')


def test_today_totals_survive_a_write(tmp_path) -> None:
    """Basic round trip: logged spend is reflected in `today`."""
    _run(tmp_path, "log", "on_page_lighthouse", "0.02")
    _run(tmp_path, "log", "on_page_lighthouse", "0.03")

    payload = json.loads(_run(tmp_path, "today").stdout)
    assert payload["total_usd"] == pytest.approx(0.05)
    assert payload["calls"] == 2


def test_ledger_write_is_atomic_no_temp_files_left(tmp_path) -> None:
    """The tempfile used for the atomic replace must not accumulate."""
    for _ in range(5):
        _run(tmp_path, "log", "on_page_lighthouse", "0.02")

    leftovers = list(tmp_path.glob(".dataforseo-ledger.*.tmp"))
    assert leftovers == [], f"temp files left behind: {leftovers}"


# ---------------------------------------------------------------------------
# portability guard
# ---------------------------------------------------------------------------


def test_locking_is_never_disabled_unconditionally() -> None:
    """Guard against the `fcntl = None` regression.

    The module previously ran with no locking at all on Windows. It must now
    fall back to msvcrt and, failing that, refuse to touch the ledger.
    """
    source = _SCRIPT.read_text()
    assert "import msvcrt" in source, "no Windows locking fallback"
    assert "Refusing to touch the spend ledger unlocked" in source, (
        "module must fail closed when no locking primitive is available"
    )


def test_isolated_config_dir_is_honoured(tmp_path) -> None:
    """Tests must never write to the operator's real ledger."""
    _run(tmp_path, "log", "on_page_lighthouse", "0.02")
    assert (tmp_path / "dataforseo-ledger.json").exists()


# ---------------------------------------------------------------------------
# R112: atomic check-and-reserve
# ---------------------------------------------------------------------------


def _set_limit(config_dir: Path, limit: str) -> None:
    result = _run(config_dir, "config", "--mode", "threshold", "--daily-limit", limit)
    assert result.returncode == 0, result.stdout


def test_concurrent_checks_cannot_overcommit_the_daily_limit(tmp_path) -> None:
    """Each request fits alone; together they exceed the limit.

    Before the fix, `check` read a snapshot and released the lock without
    recording anything, so every concurrent caller was approved against the
    same remaining balance.
    """
    _set_limit(tmp_path, "0.08")  # one 0.05 call fits, two do not
    endpoint = "kw_data_google_ads_search_volume"  # 0.05, below threshold

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: _run(tmp_path, "check", endpoint), range(8)))

    payloads = [json.loads(r.stdout) for r in results]
    allowed = [p for p in payloads if p["status"] != "blocked"]
    blocked = [p for p in payloads if p["status"] == "blocked"]
    assert len(allowed) == 1, payloads
    assert len(blocked) == 7
    assert allowed[0]["reservation_id"]


def test_log_settles_reservation_and_release_frees_budget(tmp_path) -> None:
    _set_limit(tmp_path, "0.08")
    endpoint = "kw_data_google_ads_search_volume"

    first = json.loads(_run(tmp_path, "check", endpoint).stdout)
    assert first["status"] == "approved"
    assert json.loads(_run(tmp_path, "check", endpoint).stdout)["status"] == "blocked"

    released = json.loads(_run(tmp_path, "release", first["reservation_id"]).stdout)
    assert released["status"] == "released"

    second = json.loads(_run(tmp_path, "check", endpoint).stdout)
    assert second["status"] == "approved"
    logged = json.loads(
        _run(tmp_path, "log", endpoint, "0.05", "--reservation", second["reservation_id"]).stdout
    )
    assert logged["settled_reservation"] == second["reservation_id"]

    ledger = json.loads((tmp_path / "dataforseo-ledger.json").read_text())
    assert ledger["reservations"] == []
    today = json.loads(_run(tmp_path, "today").stdout)
    assert today["total_usd"] == pytest.approx(0.05)
    assert today["reserved_usd"] == 0


def test_abandoned_reservation_expires(tmp_path) -> None:
    _set_limit(tmp_path, "0.08")
    endpoint = "kw_data_google_ads_search_volume"
    assert json.loads(_run(tmp_path, "check", endpoint).stdout)["status"] == "approved"

    ledger_path = tmp_path / "dataforseo-ledger.json"
    ledger = json.loads(ledger_path.read_text())
    ledger["reservations"][0]["expires_at_epoch"] = 1.0  # long past
    ledger_path.write_text(json.dumps(ledger))

    assert json.loads(_run(tmp_path, "check", endpoint).stdout)["status"] == "approved"


# ---------------------------------------------------------------------------
# R113: invalid numeric input never reaches the ledger
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ("check", "on_page_lighthouse", "--count", "0"),
        ("check", "on_page_lighthouse", "--count", "-3"),
        ("estimate", "on_page_lighthouse", "--count", "0"),
        ("log", "on_page_lighthouse", "-0.5"),
        ("log", "on_page_lighthouse", "nan"),
        ("log", "on_page_lighthouse", "inf"),
        ("config", "--daily-limit", "nan"),
        ("config", "--daily-limit", "-1"),
        ("config", "--threshold", "inf"),
        ("summary", "--days", "0"),
    ],
)
def test_invalid_numbers_are_rejected_without_changing_state(tmp_path, argv) -> None:
    _run(tmp_path, "log", "on_page_lighthouse", "0.02")
    ledger_before = (tmp_path / "dataforseo-ledger.json").read_text()
    config_path = tmp_path / "dataforseo-costs.json"
    config_before = config_path.read_text() if config_path.exists() else None

    result = _run(tmp_path, *argv)
    assert result.returncode == 1
    payload = json.loads(result.stdout)  # strict, parseable output
    assert payload["status"] == "error"
    assert (tmp_path / "dataforseo-ledger.json").read_text() == ledger_before
    assert (config_path.read_text() if config_path.exists() else None) == config_before


@pytest.mark.parametrize("bad_cost", ["NaN", "Infinity", "-1"])
def test_nonfinite_or_negative_ledger_balance_fails_closed(tmp_path, bad_cost) -> None:
    ledger_path = tmp_path / "dataforseo-ledger.json"
    original = (
        '{"entries": [{"timestamp": "2026-01-01T00:00:00", '
        f'"endpoint": "x", "cost": {bad_cost}}}]}}'
    )
    ledger_path.write_text(original)

    for argv in (("check", "on_page_lighthouse"), ("log", "on_page_lighthouse", "0.01"), ("today",)):
        result = _run(tmp_path, *argv)
        assert result.returncode == 1, argv
        payload = json.loads(result.stdout)
        assert payload["status"] == "error"
    assert ledger_path.read_text() == original
