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
        "AgileBits.1Password.CLI",
        "Docker.DockerDesktop",
    ):
        assert f"Id = '{package}'" in text


def test_ngrok_lives_in_the_server_container_not_on_the_host():
    text = SCRIPT.read_text(encoding="ascii")
    assert "Ngrok.Ngrok" not in text
    assert "ngrok" not in text.lower()


def test_installer_never_asks_for_a_secret():
    # Tokens go in through secret_store.py set-token, not through this script.
    text = SCRIPT.read_text(encoding="ascii")
    for forbidden in ("Read-Host", "AsSecureString", "NGROK_AUTHTOKEN="):
        assert forbidden not in text


def test_docker_install_is_stage_one_and_stops():
    # The run that installs Docker Desktop must stop before Git, Python, the
    # checkout, and the shortcut. The person finishes Docker's own setup and
    # restarts, then runs the script again for stage 2.
    text = SCRIPT.read_text(encoding="ascii")
    assert "Stage 1: Docker Desktop" in text
    assert "Stage 2: SamDesk" in text
    assert "Finish setting it up, then run this installer again." in text
    main = text.split("function Invoke-Main", 1)[1]
    pause = main.index("Write-DockerSetupPause")
    stage2 = main.index("Stage 2: SamDesk")
    assert pause < stage2
    assert "return 0" in main[pause:stage2]


def test_workflow_runs_the_script_without_docker():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "installer/install.ps1" in text or r".\installer\install.ps1" in text
    assert "-VerifyPackages" in text
    assert "-SkipDocker" in text
    assert "schedule:" in text


def test_invoke_native_returns_only_the_exit_code():
    # `& $Exe @Arguments; return $LASTEXITCODE` puts the program's stdout in
    # the function output, so a caller's `$code -ne 0` sees an array and reads
    # a clean exit as a failure. Output goes to the host; only an int returns.
    text = SCRIPT.read_text(encoding="ascii")
    body = text.split("function Invoke-Native", 1)[1].split("\n}\n", 1)[0]
    assert "| Out-Host" in body
    assert "return [int]$LASTEXITCODE" in body
    assert "return $LASTEXITCODE" not in body
