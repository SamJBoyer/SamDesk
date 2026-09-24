# Testing policy

Agent-facing rules for running MegaDesk's pytest suite. Scenario catalogs and
harness details live in
[`Docs/integration_testing.md`](Docs/integration_testing.md) — keep them there.

## Environment

Run from the **repo root** with the repo `.venv` (Python 3.13). Canvas modules
import Dear PyGui at import time, even for `pytest -m "not canvas"`, so the
interpreter has to be the one that installed `requirements.txt`.

```bash
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt -r requirements-dev.txt
.venv\Scripts\python -m pytest
```

On Linux or macOS the interpreter is `.venv/bin/python`. `.vscode/settings.json`
points Cursor at that venv. Do not use a conda env for this.

`requirements-dev.txt` includes `pytest` and `pillow` (needed by
`tests/test_preview.py`).

## pytest.ini

- `testpaths = tests`
- `addopts` includes `--strict-markers`
- Markers that exist today: **`canvas`**, **`redis`**. There is **no** `git`
  marker.
- Do **not** add `pytest-xdist`. One Dear PyGui context per process means
  canvas tests stay serial.

## Canvas vs Redis

- **Canvas** tests (`@pytest.mark.canvas`) need a display and must run
  serially.
- **Redis** tests opt in through the `redis_client` fixture. Ordinary runs
  should use the intended fence default
  `REDIS_URL=redis://127.0.0.1:6390/0`. Do **not** point `REDIS_URL` at the
  live compose Redis (`127.0.0.1:6379`) while `megadesk-canvas` is up — the
  fixture `flushdb`s the opted-in server. `redis_client` opts back into the
  operator URL when a test needs Redis.

## Preview

`tests/test_preview.py` needs Pillow (`PIL`). Install via
`requirements-dev.txt` before running it.

## Where scenarios live

Do not duplicate scenario tables here. See
[`Docs/integration_testing.md`](Docs/integration_testing.md) for the seam
catalog (nodeflow, humangate, git, harness APIs).
