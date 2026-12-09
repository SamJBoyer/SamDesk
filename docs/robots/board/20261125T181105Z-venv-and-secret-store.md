# Missing venv and a failed set-token

## Issue

The checkout has no `.venv`. `python` on this machine is Miniconda 3.14.7 (`C:\Users\CLAM1\miniconda3\python.exe`). The `py` launcher is not installed, and Python 3.13 is not in the locations `installer/install.ps1` searches. `.vscode/settings.json` still points at `.venv\Scripts\python.exe`. `.venv/` is gitignored, so `git reset --hard` does not create or remove it.

`python secret_store.py set-token`, run from `tools/scripts` on that conda interpreter, printed `the OS keychain is unavailable: error`. That word is `type(exc).__name__` for `pywintypes.error`. `store_token` drops the Windows message.

## What is actually true

`keyring` 25.6.0 is installed in the conda env. The backend is `WinVaultKeyring`. A short credential writes and deletes. Windows Credential Manager accepts at most 1280 characters: keyring stores the blob as UTF-16, and `CredWrite` then returns 1783 `The stub received bad data`. The script reports that as `error`.

A token is already saved (service `SamDesk`, account `op-service-account-token`, 852 characters, shape ok). `op` 2.41.1 is on PATH. `python tools/scripts/secret_store.py check` reported ok for `CURSOR_API_KEY`, `GH_TOKEN`, `GITHUB_WEBHOOK_SECRET`, and `NGROK_AUTHTOKEN`. The failed command was a replacement write, not a read.

Keyring's `set_password` copies an existing `SamDesk` credential to `op-service-account-token@SamDesk` before the new write. That copy is present and is the same 852-character blob. The replacement never landed.

## Change

None. Diagnosis only.
