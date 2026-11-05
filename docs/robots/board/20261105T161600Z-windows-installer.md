# Windows installer

## Issue

Installing SamDesk on a new Windows computer meant installing Git, Python 3.13, ngrok, the 1Password CLI, and Docker Desktop by hand, making `.venv`, and making the desktop shortcut. Nothing checked that those steps kept working.

## Change

- Added `installer/install.ps1`. It is idempotent and installs only what is missing: Git (`Git.Git`), Python 3.13 (`Python.Python.3.13`), ngrok (`Ngrok.Ngrok`), 1Password CLI (`AgileBits.1Password.CLI`), and Docker Desktop (`Docker.DockerDesktop`) through winget. Then it clones the repo, creates `.venv` with `source/requirements-host.txt`, and runs `tools/scripts/install_desktop_icon.py` with the venv's Python so the shortcut points at an interpreter that has `keyring`.
- Switches: `-Check` (report only, exit 1 if anything is missing), `-VerifyPackages` (only ask winget whether each id resolves), `-SkipDocker`, `-SkipClone`, `-SkipShortcut`, `-Dev` (also install `requirements.txt` and `requirements-dev.txt`), `-InstallDir`, `-Repo`, `-Branch`.
- Used in place when the script sits inside a checkout (`installer/` next to `source/`); otherwise it clones into `-InstallDir` (default `%USERPROFILE%\SamDesk`).
- It never takes a secret. It prints the steps left for a person: Docker Desktop's first run, `secret_store.py set-token`, and the ngrok authtoken (`NGROK_AUTHTOKEN` in 1Password, or `ngrok config add-authtoken`).
- Added `.github/workflows/installer.yml`. On `windows-latest` it lints the script, verifies every winget id, runs the real install under Windows PowerShell 5.1 with `-SkipDocker`, checks that a second run reports healthy, and runs the host-side tests from the installed `.venv`. It runs on pull requests that touch the installer, weekly, and on demand. A `v*` tag attaches `install.ps1` to the GitHub release.
- Added `tests/test_installer.py`: the script is ASCII (Windows PowerShell 5.1 misreads files without a byte order mark), all five ids are present, no prompt for a secret, and the workflow keeps its guards.

## Notes for a later ROBOTS merge

- Entry point: `powershell -ExecutionPolicy Bypass -File installer\install.ps1`. Root strategy: `installer/` is a root folder of its own, since `tools/` must not hold anything a user needs to run the project.
- Windows PowerShell 5.1 turns a native program's stderr into a terminating error when `$ErrorActionPreference` is `Stop`. Every native call in the script goes through `Invoke-Native` or `Invoke-Probe`. Do not call `& exe` directly.
- Python 3.13 is looked up through the `py` launcher, then PATH, then the standard install folders. The Microsoft Store stub under `WindowsApps` is skipped. A newer Python is not accepted, because `.venv` is 3.13.
- Docker Desktop is not tested in CI. Hosted Windows runners cannot run Linux containers, so the pipeline covers everything except that package's install and first run. The workflow assumes `winget` exists on the runner image; the first run will show whether it does.
- A scheduled workflow only runs from the default branch. `dev` is not the default here, so the workflow has to reach the default branch before the weekly check starts.
- Not done: a pre-built image from GHCR (compose still builds locally on first `up.py`), and an EXE or MSI wrapper.
