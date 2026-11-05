"""installer/install.ps1 and the workflow that keeps it working."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "installer" / "install.ps1"
WORKFLOW = ROOT / ".github" / "workflows" / "installer.yml"


def test_script_is_ascii():
    # Windows PowerShell 5.1 reads a file with no byte order mark as the
    # system code page, so one curly quote or dash can break the parse.
    data = SCRIPT.read_bytes()
    assert not data.startswith(b"\xef\xbb\xbf")
    data.decode("ascii")


def test_every_dependency_has_a_winget_id():
    text = SCRIPT.read_text(encoding="ascii")
    for package in (
        "Git.Git",
        "Python.Python.3.13",
        "Ngrok.Ngrok",
        "AgileBits.1Password.CLI",
        "Docker.DockerDesktop",
    ):
        assert f"Id = '{package}'" in text


def test_installer_never_asks_for_a_secret():
    # Tokens go in through secret_store.py set-token, not through this script.
    text = SCRIPT.read_text(encoding="ascii")
    for forbidden in ("Read-Host", "AsSecureString", "NGROK_AUTHTOKEN="):
        assert forbidden not in text


def test_workflow_runs_the_script_without_docker():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "installer/install.ps1" in text or r".\installer\install.ps1" in text
    assert "-VerifyPackages" in text
    assert "-SkipDocker" in text
    assert "schedule:" in text
