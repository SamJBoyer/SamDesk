"""CursorCloudFactory picks a clone base from the remote, not a hard-coded ``dev``."""

from __future__ import annotations

import base64
import logging
import subprocess
from pathlib import Path

import pytest
from samdesk_contracts import AgentStartupError

from CloudFactoryManager.runtime import (
    BASE_BRANCH_CANDIDATES,
    choose_base_branch,
    cloud_launch_options,
    fetch_remote_head_names,
    resolve_starting_ref,
)


def test_candidates_are_dev_then_agents_then_master_then_main() -> None:
    assert BASE_BRANCH_CANDIDATES == ("dev", "agents", "master", "main")


def test_choose_base_branch_follows_priority_not_listing_order() -> None:
    assert choose_base_branch(["main", "master", "agents", "dev"]) == "dev"
    assert choose_base_branch(["main", "agents"]) == "agents"
    assert choose_base_branch(["main", "master"]) == "master"
    assert choose_base_branch(["feature", "main"]) == "main"


def test_choose_base_branch_fails_when_none_of_the_candidates_exist() -> None:
    with pytest.raises(AgentStartupError, match="dev, agents, master, main"):
        choose_base_branch(["trunk"], repo_url="https://github.com/acme/widgets")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _repo_with(tmp_path: Path, *branches: str) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    first, *rest = branches
    subprocess.run(
        ["git", "init", "-b", first, str(repo)],
        check=True,
        capture_output=True,
        text=True,
    )
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "commit", "--allow-empty", "-m", "init")
    for name in rest:
        _git(repo, "branch", name)
    return repo


def test_a_local_remote_prefers_dev_when_later_candidates_also_exist(
    tmp_path: Path,
) -> None:
    repo = _repo_with(tmp_path, "main", "dev", "agents", "master")
    assert fetch_remote_head_names(str(repo)) >= {"dev", "agents", "master", "main"}
    assert resolve_starting_ref(str(repo)) == "dev"


def test_a_local_remote_uses_agents_before_master_and_main(tmp_path: Path) -> None:
    repo = _repo_with(tmp_path, "main", "agents", "master")
    assert resolve_starting_ref(str(repo)) == "agents"


def test_a_local_remote_uses_master_before_main(tmp_path: Path) -> None:
    repo = _repo_with(tmp_path, "master", "main")
    assert resolve_starting_ref(str(repo)) == "master"


def test_a_local_remote_uses_main_when_it_is_the_only_candidate(
    tmp_path: Path,
) -> None:
    repo = _repo_with(tmp_path, "main")
    assert resolve_starting_ref(str(repo)) == "main"


def test_a_local_remote_with_no_candidate_fails_clearly(tmp_path: Path) -> None:
    repo = _repo_with(tmp_path, "trunk")
    with pytest.raises(AgentStartupError, match="none of those branches exist"):
        resolve_starting_ref(str(repo))


def test_launch_options_log_the_selected_base(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    repo = _repo_with(tmp_path, "main")
    caplog.set_level(logging.INFO, logger="CursorCloudFactory.runtime")
    options = cloud_launch_options(repo_url=str(repo))
    assert options["repos"] == [{"url": str(repo), "startingRef": "main"}]
    assert "Selected base branch main" in caplog.text
    assert "dev → agents → master → main" in caplog.text


def test_an_explicit_ref_is_used_without_listing_the_remote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(repo_url: str) -> set[str]:
        raise AssertionError(f"should not list {repo_url}")

    monkeypatch.setattr("CloudFactoryManager.runtime.fetch_remote_head_names", boom)
    options = cloud_launch_options(
        repo_url="https://github.com/acme/widgets", ref="feature"
    )
    assert options["repos"][0]["startingRef"] == "feature"


def test_ls_remote_failure_is_a_startup_error_and_redacts_a_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GH_TOKEN", "secret-token")
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    def boom(cmd, **_kwargs):
        url = next(part for part in cmd if str(part).startswith("https://"))
        assert "secret-token" not in url
        header = next(
            part for part in cmd if str(part).startswith("http.extraheader=")
        )
        encoded = str(header).split("Authorization: Basic ", 1)[1]
        assert (
            base64.b64decode(encoded).decode() == "x-access-token:secret-token"
        )
        assert "secret-token" not in str(header)

        class Result:
            returncode = 128
            stdout = ""
            stderr = "fatal: authentication failed for secret-token"

        return Result()

    monkeypatch.setattr("CloudFactoryManager.runtime.subprocess.run", boom)
    with pytest.raises(AgentStartupError, match="Could not list branches") as caught:
        fetch_remote_head_names("https://github.com/acme/widgets")
    message = str(caught.value)
    assert "secret-token" not in message
    assert "***" in message
