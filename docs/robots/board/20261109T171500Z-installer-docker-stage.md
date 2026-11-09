# Installer Docker stage

## Issue

`installer/install.ps1` installed Docker Desktop in the same pass as Git, Python, ngrok, the 1Password CLI, the checkout, `.venv`, and the desktop shortcut. Docker Desktop is a large install and often asks for more than one Windows restart, so that single pass kept getting interrupted.

## Change

- Stage 1 checks for Docker Desktop (`docker` on PATH, or `Program Files\Docker\Docker\resources\bin\docker.exe`). If it is already there, the script continues. If it is not, the script installs `Docker.DockerDesktop` with winget and stops. It tells the person to finish Docker Desktop's own setup (restart when asked, open it, accept the terms) and run the installer again. Exit 0 when that install landed, exit 1 when it did not. Stage 2 does not run on that pass.
- Winget codes treated as "the package landed" for that pause: `0`, `3010` (reboot), `-1978335189` (no newer package), `-1978335135` (already installed). Any other code with no `docker` exe is a failure.
- Stage 2 is the old remainder: Git, Python 3.13, ngrok, 1Password CLI, checkout, `.venv`, shortcut. It runs only when Docker was already installed at the start of this run, or when `-SkipDocker` is set.
- The re-run line is the current script path plus any non-default `-InstallDir`, `-Repo`, `-Branch`, `-SkipClone`, `-SkipShortcut`, or `-Dev`.
- After stage 2, the "start Docker Desktop and accept its terms" step is printed only when the engine is not already running.
- `-Check` still changes nothing and still reports both stages. `-VerifyPackages` is unchanged. CI keeps `-SkipDocker`, which skips stage 1.

## Notes

`docs/robots/ROBOTS.md` was not edited.

A run that installs Docker exits 0 on purpose so the pause does not look like a failed install. SamDesk is not installed yet; the last lines on screen say to finish Docker's setup and run the script again.
