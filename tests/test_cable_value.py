"""DATA cables are flat string dicts, and a repeated key does not merge."""

from __future__ import annotations

import pytest

from samdesk_contracts.cable_value import CableCollision, check, decode, encode, merge


def test_a_flat_string_dict_round_trips_through_json_and_a_hash() -> None:
    value = {
        "repo_url": "https://github.com/acme/widgets",
        "ref": "main",
        "instructions": "fix the lamp\nkeep the tests",
        "auto_pr": "true",
        "merged": "false",
    }
    assert decode(encode(value)) == value

    class _Redis:
        def __init__(self) -> None:
            self.hashes: dict[str, dict[str, str]] = {}

        def hset(self, key: str, mapping: dict[str, str]) -> None:
            self.hashes[key] = dict(mapping)

        def hgetall(self, key: str) -> dict[str, str]:
            return dict(self.hashes[key])

    redis = _Redis()
    redis.hset("WORK:1", mapping=check(value))
    assert redis.hgetall("WORK:1") == value


def test_check_refuses_nesting_and_non_strings() -> None:
    assert check({}) == {}
    with pytest.raises(TypeError):
        check(["ref"])
    with pytest.raises(TypeError):
        check("main")
    with pytest.raises(TypeError):
        check({"n": 1})
    with pytest.raises(TypeError):
        check({"on": True})
    with pytest.raises(TypeError):
        check({"body": {"title": "x"}})
    with pytest.raises(TypeError):
        check({1: "x"})
    with pytest.raises(TypeError):
        check(None)


def test_merge_keeps_distinct_keys_and_names_a_collision() -> None:
    assert merge({"repo_url": "https://github.com/acme/widgets"}, {"ref": "main"}) == {
        "repo_url": "https://github.com/acme/widgets",
        "ref": "main",
    }
    with pytest.raises(CableCollision) as caught:
        merge({"ref": "main"}, {"issue": "41"}, {"ref": "dev"})
    assert caught.value.key == "ref"


def test_write_stores_a_dict_and_refuses_a_string() -> None:
    from samdesk_canvas.board.cables import CableGraph

    bus = CableGraph()
    bus.write("node::repo.out", {"repo_url": "https://github.com/acme/widgets"})
    assert bus.values["node::repo.out"] == {"repo_url": "https://github.com/acme/widgets"}
    bus.write("node::repo.out", "https://github.com/acme/widgets")
    assert bus.values["node::repo.out"] == {"repo_url": "https://github.com/acme/widgets"}
    bus.write("node::target.out", {})
    assert bus.values["node::target.out"] == {}


def test_a_worker_reads_the_snapshot_not_the_live_dict() -> None:
    from samdesk_canvas.board.cables import CableGraph, Link

    bus = CableGraph()
    bus._frame_thread = -1
    src = "out::repo.out"
    dst = "in::repo.in"
    bus.links["link"] = Link(
        item="link",
        src=src,
        dst=dst,
        kind="repo",
        theme=0,
        color_item="absent",
        hover_item="absent",
    )
    bus.incoming[dst] = ["link"]
    bus.write(src, {"repo_url": "https://github.com/acme/widgets"})
    assert bus.read(dst, None) == {"repo_url": "https://github.com/acme/widgets"}
    bus.values[src]["repo_url"] = "changed-live"
    assert bus.read(dst, None)["repo_url"] == "https://github.com/acme/widgets"
