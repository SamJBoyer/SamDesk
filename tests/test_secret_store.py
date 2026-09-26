"""The host secret store, folder grants on this computer, and what launchers resolve."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from megadesk_contracts.folders import ENV_FOLDERS, FolderGrant, folder_grants
from megadesk_contracts.secret_store import (
    ENV_CONFIG_DIR,
    SecretStore,
    StoreError,
    StoreLocked,
    container_folders,
    grant_folder,
    load_desktop_environment,
    read_env_file,
    read_host_folders,
    resolve_launch_secrets,
    revoke_folder,
    set_store_path,
    store_path,
)
from megadesk_contracts.secrets import ENV_SECRETS_DIR

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "ghp_exampleexampleexample01"
KEY = "crsr_exampleexampleexample02"


class MemoryKeychain:
    def __init__(self) -> None:
        self.value: str | None = None

    def get(self) -> str | None:
        return self.value

    def set(self, value: str) -> None:
        self.value = value


@pytest.fixture
def age():
    return pytest.importorskip("pyrage")


def _store(tmp_path: Path, keychain: MemoryKeychain | None = None) -> SecretStore:
    return SecretStore(tmp_path / "secrets.age", keychain=keychain or MemoryKeychain())


def test_init_creates_a_store_only_this_computer_opens(age, tmp_path) -> None:
    store = _store(tmp_path)
    key = store.init("desk")
    store.set("GH_TOKEN", f"  {TOKEN}\n")

    assert store.read() == {"GH_TOKEN": TOKEN}
    assert [(c.name, c.key) for c in store.computers()] == [("desk", key)]
    text = store.path.read_text(encoding="utf-8")
    assert text.startswith("-----BEGIN AGE ENCRYPTED FILE-----")
    assert TOKEN not in text
    assert TOKEN not in store.recipients_path.read_text(encoding="utf-8")


def test_another_computer_is_locked_out_until_added(age, tmp_path) -> None:
    desk = _store(tmp_path)
    desk.init("desk")
    desk.set("CURSOR_API_KEY", KEY)
    laptop = _store(tmp_path)
    laptop_key = laptop.create_key()

    with pytest.raises(StoreLocked):
        laptop.read()
    assert not laptop.can_open()

    desk.add_computer("laptop", laptop_key)
    assert laptop.read() == {"CURSOR_API_KEY": KEY}
    assert [c.name for c in laptop.computers()] == ["desk", "laptop"]


def test_a_removed_computer_cannot_open_the_new_file(age, tmp_path) -> None:
    desk = _store(tmp_path)
    desk.init("desk")
    laptop = _store(tmp_path)
    desk.add_computer("laptop", laptop.create_key())
    assert laptop.can_open()

    assert desk.remove_computer("laptop")
    assert not desk.remove_computer("laptop")
    desk.set("GH_TOKEN", TOKEN)
    with pytest.raises(StoreLocked):
        laptop.read()
    assert desk.read() == {"GH_TOKEN": TOKEN}


def test_a_computer_without_a_key_is_told_to_init(age, tmp_path) -> None:
    _store(tmp_path).init("desk")
    with pytest.raises(StoreLocked, match="init"):
        _store(tmp_path).read()


def test_writes_refuse_bad_names_empty_values_and_bad_keys(age, tmp_path) -> None:
    store = _store(tmp_path)
    store.init("desk")
    with pytest.raises(ValueError):
        store.set("gh_token", TOKEN)
    with pytest.raises(ValueError):
        store.set("GH_TOKEN", "   ")
    with pytest.raises(StoreError):
        store.add_computer("laptop", "age1notakey")
    with pytest.raises(StoreError):
        store.write({"GH_TOKEN": TOKEN}, [])


def test_unset_removes_one_secret(age, tmp_path) -> None:
    store = _store(tmp_path)
    store.init("desk")
    store.set("GH_TOKEN", TOKEN)
    store.set("CURSOR_API_KEY", KEY)
    assert store.unset("GH_TOKEN")
    assert not store.unset("GH_TOKEN")
    assert store.read() == {"CURSOR_API_KEY": KEY}


def test_no_store_reads_as_empty_without_a_key(tmp_path) -> None:
    assert _store(tmp_path).read() == {}


def test_store_path_defaults_to_the_worktree_and_can_move(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv(ENV_CONFIG_DIR, str(tmp_path / "config"))
    assert store_path() == ROOT / "secrets.age"
    set_store_path(tmp_path / "sync" / "megadesk.age")
    assert store_path() == (tmp_path / "sync" / "megadesk.age").resolve()
    moved = SecretStore(store_path(), keychain=MemoryKeychain())
    assert moved.recipients_path.name == "megadesk.recipients"
    set_store_path(None)
    assert store_path() == ROOT / "secrets.age"


def test_store_path_is_this_checkout_even_when_discovery_names_another(
    tmp_path, monkeypatch
) -> None:
    import megadesk_contracts.secret_store as secret_store

    monkeypatch.setenv(ENV_CONFIG_DIR, str(tmp_path / "config"))
    monkeypatch.setattr(secret_store, "resolve_worktree_root", lambda: tmp_path / "other")
    assert store_path() == ROOT / "secrets.age"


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


def test_launch_secrets_prefer_environment_then_store_then_dotenv(age, tmp_path) -> None:
    store = _store(tmp_path)
    store.init("desk")
    store.set("GH_TOKEN", "store-gh-token")
    store.set("CURSOR_API_KEY", "store-cursor-key")
    dotenv = tmp_path / ".env"
    dotenv.write_text("CURSOR_API_KEY=dotenv-key\nNOTION_KEY=dotenv-notion\n", encoding="utf-8")

    got = resolve_launch_secrets(
        ["GH_TOKEN", "CURSOR_API_KEY", "NOTION_KEY", "SLACK_TOKEN"],
        env={"GITHUB_TOKEN": "env-alias-token", ENV_SECRETS_DIR: str(tmp_path)},
        store=store,
        dotenv=dotenv,
    )
    assert got.values == {
        "GH_TOKEN": "env-alias-token",
        "CURSOR_API_KEY": "store-cursor-key",
        "NOTION_KEY": "dotenv-notion",
        "SLACK_TOKEN": "",
    }
    assert got.sources == {
        "GH_TOKEN": "environment",
        "CURSOR_API_KEY": "secrets.age",
        "NOTION_KEY": ".env",
        "SLACK_TOKEN": "",
    }
    summary = "\n".join(got.summary())
    assert "SLACK_TOKEN: not set" in summary
    for value in got.values.values():
        if value:
            assert value not in summary


def test_a_locked_store_falls_back_to_dotenv_with_a_note(age, tmp_path) -> None:
    _store(tmp_path).init("desk")
    dotenv = tmp_path / ".env"
    dotenv.write_text(f"GH_TOKEN={TOKEN}\n", encoding="utf-8")
    got = resolve_launch_secrets(["GH_TOKEN"], env={}, store=_store(tmp_path), dotenv=dotenv)
    assert got.values == {"GH_TOKEN": TOKEN}
    assert got.sources == {"GH_TOKEN": ".env"}
    assert "not opened" in got.store_note


def test_desktop_start_loads_the_store_without_overriding(age, tmp_path) -> None:
    store = _store(tmp_path)
    store.init("desk")
    store.set("GH_TOKEN", TOKEN)
    store.set("CURSOR_API_KEY", KEY)
    config = tmp_path / "config"
    notes_dir = tmp_path / "notes"
    notes_dir.mkdir()
    env = {ENV_CONFIG_DIR: str(config), "CURSOR_API_KEY": "already-set"}
    grant_folder("notes", notes_dir, writable=True, env=env)

    notes = load_desktop_environment(env, store=store)

    assert env["GH_TOKEN"] == TOKEN
    assert env["CURSOR_API_KEY"] == "already-set"
    assert folder_grants(env)["notes"].writable
    assert any("GH_TOKEN" in line for line in notes)
    assert not any(TOKEN in line for line in notes)


def test_desktop_start_is_a_no_op_when_a_launcher_delivered_secrets(age, tmp_path) -> None:
    store = _store(tmp_path)
    store.init("desk")
    store.set("GH_TOKEN", TOKEN)
    env = {ENV_SECRETS_DIR: "/run/secrets"}
    assert load_desktop_environment(env, store=store) == []
    assert "GH_TOKEN" not in env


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


def test_cli_imports_credentials_from_dotenv_without_printing_them(
    age, tmp_path, monkeypatch, capsys
) -> None:
    import megadesk_contracts.secret_store as secret_store

    keychain = MemoryKeychain()
    monkeypatch.setattr(secret_store, "OsKeychain", lambda: keychain)
    monkeypatch.setenv(ENV_CONFIG_DIR, str(tmp_path / "config"))
    set_store_path(tmp_path / "secrets.age")
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        f"GH_TOKEN={TOKEN}\nCURSOR_API_KEY={KEY}\nSCREEN_WIDTH=1920\nVNC_PASSWORD=\n",
        encoding="utf-8",
    )
    scripts = str(ROOT / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    import secret_store as cli

    assert cli.main(["init", "--name", "desk"]) == 0
    assert cli.main(["import-env", str(dotenv)]) == 0
    assert cli.main([]) == 0
    out = capsys.readouterr().out

    assert SecretStore(keychain=keychain).read() == {"CURSOR_API_KEY": KEY, "GH_TOKEN": TOKEN}
    assert "imported into secrets.age: CURSOR_API_KEY, GH_TOKEN" in out
    assert "desk (this one)" in out
    assert TOKEN not in out and KEY not in out
    assert "SCREEN_WIDTH" not in out
