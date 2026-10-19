"""Folder grants on this computer and the ``.env`` reader launchers fall back to."""

from __future__ import annotations

import json

import pytest

from samdesk_contracts.folders import FolderGrant
from samdesk_contracts.secret_store import (
    ENV_CONFIG_DIR,
    container_folders,
    grant_folder,
    read_env_file,
    read_host_folders,
    revoke_folder,
)


def test_env_file_reader_handles_quotes_comments_and_export(tmp_path) -> None:
    path = tmp_path / ".env"
    path.write_text(
        "# comment\n"
        "GH_TOKEN='quoted value'\n"
        "export CURSOR_API_KEY=plain # trailing\n"
        "EMPTY=\n"
        "not a line\n",
        encoding="utf-8",
    )
    assert read_env_file(path) == {
        "GH_TOKEN": "quoted value",
        "CURSOR_API_KEY": "plain",
        "EMPTY": "",
    }
    assert read_env_file(tmp_path / "missing") == {}


def test_folder_grants_live_in_the_config_folder(tmp_path) -> None:
    env = {ENV_CONFIG_DIR: str(tmp_path / "config")}
    notes = tmp_path / "Notes"
    notes.mkdir()
    grant = grant_folder("notes", notes, env=env)
    assert grant == FolderGrant("notes", notes.resolve(), False)
    assert read_host_folders(env) == {"notes": grant}
    with pytest.raises(ValueError):
        grant_folder("Notes", notes, env=env)
    with pytest.raises(ValueError):
        grant_folder("missing", tmp_path / "missing", env=env)
    assert revoke_folder("notes", env=env)
    assert not revoke_folder("notes", env=env)
    assert read_host_folders(env) == {}


def test_container_mounts_each_grant_under_resources(tmp_path) -> None:
    grants = {
        "notes": FolderGrant("notes", tmp_path / "Notes", writable=True),
        "inbox": FolderGrant("inbox", tmp_path / "Inbox"),
    }
    volumes, folders_json = container_folders(grants)
    assert volumes == [
        {
            "type": "bind",
            "source": (tmp_path / "Inbox").as_posix(),
            "target": "/resources/inbox",
            "read_only": True,
        },
        {
            "type": "bind",
            "source": (tmp_path / "Notes").as_posix(),
            "target": "/resources/notes",
            "read_only": False,
        },
    ]
    assert json.loads(folders_json) == {
        "inbox": {"path": "/resources/inbox", "writable": False},
        "notes": {"path": "/resources/notes", "writable": True},
    }
    assert container_folders({}) == ([], "")
