"""Folder grants: names resolve per computer, paths stay inside the grant."""

from __future__ import annotations

import json
import os

import pytest

from megadesk_contracts.folders import (
    ENV_FOLDERS,
    FolderEscape,
    FolderNotGranted,
    folder_grants,
    resolve_folder,
)


def _env(grants: object) -> dict[str, str]:
    return {ENV_FOLDERS: json.dumps(grants)}


def test_a_bare_path_is_a_read_only_grant(tmp_path) -> None:
    grant = resolve_folder("notes", _env({"notes": str(tmp_path)}))
    assert grant.path == tmp_path
    assert grant.writable is False


def test_writable_must_be_true_not_truthy(tmp_path) -> None:
    grants = folder_grants(
        _env(
            {
                "rw": {"path": str(tmp_path), "writable": True},
                "ro": {"path": str(tmp_path), "writable": "yes"},
            }
        )
    )
    assert grants["rw"].writable is True
    assert grants["ro"].writable is False


def test_bad_names_relative_paths_and_junk_are_skipped(tmp_path) -> None:
    grants = folder_grants(
        _env(
            {
                "Notes": str(tmp_path),
                "../up": str(tmp_path),
                "relative": "some/dir",
                "number": 7,
                "empty": {"path": ""},
                "ok": str(tmp_path),
            }
        )
    )
    assert list(grants) == ["ok"]


@pytest.mark.parametrize("raw", ["", "not json", "[1, 2]", "\"a string\""])
def test_a_malformed_variable_is_no_grants(raw) -> None:
    assert folder_grants({ENV_FOLDERS: raw}) == {}


def test_an_unknown_name_is_not_granted(tmp_path) -> None:
    with pytest.raises(FolderNotGranted, match="inbox"):
        resolve_folder("inbox", _env({"notes": str(tmp_path)}))


def test_within_joins_inside_the_folder(tmp_path) -> None:
    grant = resolve_folder("notes", _env({"notes": str(tmp_path)}))
    assert grant.within("a", "b.md") == (tmp_path / "a" / "b.md").resolve()
    assert grant.within() == tmp_path.resolve()


@pytest.mark.parametrize("parts", [("..",), ("a", "..", "..", "x"), ("../sibling",)])
def test_within_refuses_to_climb_out(tmp_path, parts) -> None:
    grant = resolve_folder("notes", _env({"notes": str(tmp_path / "notes")}))
    with pytest.raises(FolderEscape):
        grant.within(*parts)


def test_within_refuses_an_absolute_part(tmp_path) -> None:
    grant = resolve_folder("notes", _env({"notes": str(tmp_path / "notes")}))
    with pytest.raises(FolderEscape):
        grant.within(str(tmp_path / "elsewhere"))


def test_within_refuses_a_symlink_that_points_out(tmp_path) -> None:
    root = tmp_path / "notes"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        os.symlink(outside, root / "link", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks need extra privileges here")
    grant = resolve_folder("notes", _env({"notes": str(root)}))
    with pytest.raises(FolderEscape):
        grant.within("link", "file.txt")


def test_writing_needs_a_writable_grant(tmp_path) -> None:
    grants = folder_grants(
        _env({"ro": str(tmp_path), "rw": {"path": str(tmp_path), "writable": True}})
    )
    with pytest.raises(PermissionError):
        grants["ro"].within("x.txt", write=True)
    assert grants["rw"].within("x.txt", write=True) == (tmp_path / "x.txt").resolve()
