"""Secret declarations, the reader, and what the Supervisor hands a back-end."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from megadesk_contracts import BeSpec
from megadesk_contracts.secrets import (
    ENV_SECRETS_DIR,
    declared_secret_names,
    get_secret,
    load_secret_names,
    looks_like_credential,
    scoped_env,
)


def test_declaration_reads_names_in_order_and_drops_bad_lines(tmp_path) -> None:
    (tmp_path / "secrets.yaml").write_text(
        "- GH_TOKEN  # comment\n- CURSOR_API_KEY\n- lower_case\n- ../escape\n- GH_TOKEN\n",
        encoding="utf-8",
    )
    assert load_secret_names(tmp_path / "node.py") == ("GH_TOKEN", "CURSOR_API_KEY")


def test_no_declaration_is_no_secrets(tmp_path) -> None:
    assert load_secret_names(tmp_path) == ()


def test_get_secret_reads_the_variable_and_strips_it() -> None:
    assert get_secret("GH_TOKEN", {"GH_TOKEN": "  abc \n"}) == "abc"
    assert get_secret("GH_TOKEN", {}) == ""


def test_get_secret_falls_back_to_an_alias() -> None:
    assert get_secret("GH_TOKEN", {"GITHUB_TOKEN": "from-alias"}) == "from-alias"
    assert get_secret("GH_TOKEN", {"GH_TOKEN": "own", "GITHUB_TOKEN": "alias"}) == "own"


def test_a_file_in_the_secrets_dir_wins_over_the_variable(tmp_path) -> None:
    (tmp_path / "CURSOR_API_KEY").write_text("from-file\n", encoding="utf-8")
    env = {ENV_SECRETS_DIR: str(tmp_path), "CURSOR_API_KEY": "from-env"}
    assert get_secret("CURSOR_API_KEY", env) == "from-file"


def test_an_empty_file_falls_through_to_the_variable(tmp_path) -> None:
    (tmp_path / "GH_TOKEN").write_text("\n", encoding="utf-8")
    env = {ENV_SECRETS_DIR: str(tmp_path), "GH_TOKEN": "from-env"}
    assert get_secret("GH_TOKEN", env) == "from-env"


@pytest.mark.parametrize("name", ["", "gh_token", "../GH_TOKEN", "GH/TOKEN"])
def test_get_secret_refuses_names_that_are_not_env_names(name) -> None:
    with pytest.raises(ValueError):
        get_secret(name, {})


@pytest.mark.parametrize(
    "name",
    ["GH_TOKEN", "OPENAI_API_KEY", "AWS_SECRET_ACCESS_KEY", "DB_PASSWORD", "REDIS_PASSWORD"],
)
def test_credential_shaped_names(name) -> None:
    assert looks_like_credential(name)


@pytest.mark.parametrize("name", ["PATH", "TOKENIZERS_PARALLELISM", "GIT_ASKPASS", "REDIS_URL"])
def test_ordinary_names_are_not_credentials(name) -> None:
    assert not looks_like_credential(name)


def test_scoped_env_keeps_only_declared_secrets() -> None:
    base = {
        "PATH": "/bin",
        "REDIS_URL": "redis://redis:6379/0",
        "GH_TOKEN": "gh",
        "CURSOR_API_KEY": "cursor",
        "OPENAI_API_KEY": "openai",
        "NOTION_KEY": "declared-elsewhere",
    }
    env = scoped_env(base, ("GH_TOKEN",), catalog={"NOTION_KEY"})
    assert env == {"PATH": "/bin", "REDIS_URL": "redis://redis:6379/0", "GH_TOKEN": "gh"}


def test_scoped_env_resolves_aliases_and_files_under_the_declared_name(tmp_path) -> None:
    (tmp_path / "CURSOR_API_KEY").write_text("from-file", encoding="utf-8")
    base = {ENV_SECRETS_DIR: str(tmp_path), "GITHUB_TOKEN": "alias"}
    env = scoped_env(base, ("GH_TOKEN", "CURSOR_API_KEY"))
    assert env == {"GH_TOKEN": "alias", "CURSOR_API_KEY": "from-file"}


def test_scoped_env_omits_a_declared_secret_that_is_not_set() -> None:
    assert scoped_env({"PATH": "/bin"}, ("GH_TOKEN",)) == {"PATH": "/bin"}


def test_catalog_is_every_name_the_tree_declares(tmp_path) -> None:
    node = tmp_path / "Thing"
    node.mkdir()
    (node / "pyproject.toml").write_text(
        '[project]\nname = "thing"\n\n'
        '[project.entry-points."MegaDesk.nodes"]\nthing = "thing_node"\n',
        encoding="utf-8",
    )
    (node / "secrets.yaml").write_text("- NOTION_KEY\n- GH_TOKEN\n", encoding="utf-8")
    assert declared_secret_names(tmp_path) == {"NOTION_KEY", "GH_TOKEN", "GITHUB_TOKEN"}


def test_supervisor_launch_passes_only_declared_secrets(monkeypatch, tmp_path) -> None:
    from supervisor import process_registry

    captured: dict[str, dict[str, str]] = {}

    def fake_popen(command, **kwargs):
        captured["env"] = dict(kwargs["env"])
        return SimpleNamespace(pid=4242)

    monkeypatch.setattr(process_registry.subprocess, "Popen", fake_popen)
    monkeypatch.setenv("PYTHONPATH", "")
    monkeypatch.setenv("GH_TOKEN", "gh")
    monkeypatch.setenv("CURSOR_API_KEY", "cursor")
    monkeypatch.setenv("OPENAI_API_KEY", "openai")
    monkeypatch.setenv(ENV_SECRETS_DIR, str(tmp_path))

    spec = BeSpec(name="probe", argv=["python", "-c", "pass"], secrets=("GH_TOKEN",))
    entry = process_registry.launch_spec(spec, unique_id="u-1", parameters="")
    entry.close_log()

    env = captured["env"]
    assert env["GH_TOKEN"] == "gh"
    assert "CURSOR_API_KEY" not in env
    assert "OPENAI_API_KEY" not in env
    assert ENV_SECRETS_DIR not in env
    assert env["MEGADESK_UNIQUE_ID"] == "u-1"
    assert env["MEGADESK_NODE"] == "probe"
