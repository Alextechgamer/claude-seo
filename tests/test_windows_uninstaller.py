"""Static contracts for the Windows manual uninstaller."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_uninstaller_counts_removed_items_in_main_scope() -> None:
    """Pipeline child scopes must not lose counts before the summary is printed."""
    text = (ROOT / "uninstall.ps1").read_text(encoding="utf-8")

    assert "foreach ($subSkill in @(Get-ChildItem" in text
    assert "foreach ($agentFile in @(Get-ChildItem" in text
    assert "$removedSkills++" in text
    assert "$removedAgents++" in text
    assert "$script:removedSkills++" not in text
    assert "$script:removedAgents++" not in text


def test_windows_smoke_checks_full_partial_and_empty_uninstalls() -> None:
    text = (ROOT / ".github/workflows/windows-smoke.yml").read_text(encoding="utf-8")

    assert "$expectedSummary" in text
    assert "-Filter \"seo\" -ErrorAction SilentlyContinue) +" not in text
    assert "Partial-install summary was incorrect" in text
    assert "Nothing to remove" in text


def test_windows_smoke_pull_requests_install_their_own_checkout() -> None:
    """R110: PR runs must install the checked-out revision, not a branch of
    the same name fetched from the upstream repository."""
    text = (ROOT / ".github/workflows/windows-smoke.yml").read_text(encoding="utf-8")

    assert "github.head_ref" not in text
    # The upstream lookup stays for manual release runs, but the PR path
    # exits with source=local before it.
    assert text.index("source=local") < text.index("git ls-remote")

    # Both PowerShell jobs (pwsh and Windows PowerShell 5.1) install from a
    # local Git source and prove the installed files came from the checkout.
    for marker in (
        "INSTALL_SOURCE: ${{ needs.validate-ref.outputs.source }}",
        '$env:CLAUDE_SEO_REPO_URL = "file:///"',
        "$expectedSha = (git rev-parse HEAD).Trim()",
        "is not the PR revision",
        "does not match the PR checkout",
    ):
        assert text.count(marker) == 2, marker
    assert "CLAUDE_SEO_TAG: ${{ needs.validate-ref.outputs.ref }}" not in text


def test_installer_honours_repo_url_override() -> None:
    text = (ROOT / "install.ps1").read_text(encoding="utf-8")
    assert "if ($env:CLAUDE_SEO_REPO_URL) { $RepoUrl = $env:CLAUDE_SEO_REPO_URL }" in text
    # The override must come after the default it replaces.
    assert text.index('$RepoUrl = "https://github.com/AgriciDaniel/claude-seo"') < text.index(
        "$env:CLAUDE_SEO_REPO_URL"
    )
