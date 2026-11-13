"""Runtime paths follow this checkout's source tree, never cwd or an install."""

from __future__ import annotations

from pathlib import Path

import samdesk_contracts.paths as paths_mod
from samdesk_contracts.paths import (
    CORE_PACKAGE_DIRS,
    ENV_LOGS_DIR,
    ENV_LOGS_ROOT,
    ENV_SOURCE_ROOT,
    core_package_dirs,
    resolve_canvas_logs_root,
    resolve_logs_root,
    resolve_source_root,
    resolve_worktree_root,
)


def test_source_root_prefers_env(monkeypatch, tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    monkeypatch.setenv(ENV_SOURCE_ROOT, str(source))
    assert resolve_source_root() == source.resolve()
    assert resolve_worktree_root() == tmp_path.resolve()


def test_source_root_ignores_the_working_directory(monkeypatch, tmp_path: Path) -> None:
    """A cwd that looks like another checkout does not move the Supervisor."""
    other = tmp_path / "other" / "source" / "canvas" / "samdesk_canvas"
    other.mkdir(parents=True)
    monkeypatch.delenv(ENV_SOURCE_ROOT, raising=False)
    monkeypatch.chdir(other)
    assert resolve_source_root() == Path(paths_mod.__file__).resolve().parents[2]


def test_every_core_package_dir_holds_its_package() -> None:
    for directory, part in zip(core_package_dirs(), CORE_PACKAGE_DIRS):
        assert (directory / f"samdesk_{part}" / "__init__.py").is_file(), directory


def test_logs_root_prefers_env(monkeypatch, tmp_path: Path) -> None:
    custom = tmp_path / "custom-logs"
    monkeypatch.setenv(ENV_LOGS_ROOT, str(custom))
    assert resolve_logs_root() == custom.resolve()


def test_logs_root_defaults_to_worktree_logs(monkeypatch, tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    monkeypatch.setenv(ENV_SOURCE_ROOT, str(source))
    monkeypatch.delenv(ENV_LOGS_ROOT, raising=False)
    monkeypatch.delenv(ENV_LOGS_DIR, raising=False)
    assert resolve_logs_root() == (tmp_path / "output").resolve()
    assert resolve_canvas_logs_root() == (tmp_path / "output" / "logs").resolve()
