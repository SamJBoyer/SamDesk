"""The bare secret_store check includes the server tunnel secrets."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = str(ROOT / "tools" / "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

import secret_store as cli  # noqa: E402
from samdesk_contracts.onepassword import Reading  # noqa: E402
from samdesk_contracts.secret_store import desktop_secret_names  # noqa: E402
from stack_env import SERVER_SECRETS  # noqa: E402

_TUNNEL = ("GITHUB_WEBHOOK_SECRET", "NGROK_AUTHTOKEN")


def test_default_secret_names_include_the_tunnel_secrets() -> None:
    names = cli.default_secret_names()
    assert names == sorted(set(desktop_secret_names()) | set(SERVER_SECRETS))
    for name in ("CURSOR_API_KEY", *_TUNNEL):
        assert name in names


def test_bare_check_reports_tunnel_secrets_and_hides_values(capsys, monkeypatch) -> None:
    asked: list[list[str]] = []

    class Fake:
        def read_many(self, names: list[str]) -> Reading:
            asked.append(list(names))
            values = {}
            missing = {}
            for name in names:
                if name == "NGROK_AUTHTOKEN":
                    missing[name] = "not in the vault"
                else:
                    values[name] = f"planted-value-{name}"
            return Reading(values=values, missing=missing)

    monkeypatch.setattr(cli, "OnePassword", lambda: Fake())
    assert cli.main(["check"]) == 1
    out = capsys.readouterr().out
    assert asked == [cli.default_secret_names()]
    assert "CURSOR_API_KEY: ok" in out
    assert "GITHUB_WEBHOOK_SECRET: ok" in out
    assert "NGROK_AUTHTOKEN: missing (not in the vault)" in out
    assert "planted-value-" not in out

    assert cli.main(["check", "NGROK_AUTHTOKEN"]) == 1
    assert asked[-1] == ["NGROK_AUTHTOKEN"]
    out = capsys.readouterr().out
    assert out == "NGROK_AUTHTOKEN: missing (not in the vault)\n"
    assert "planted-value-" not in out


def test_status_lists_tunnel_secrets_without_reading_them(capsys, monkeypatch) -> None:
    monkeypatch.setattr(cli, "read_host_folders", lambda: {})

    class Fake:
        binary = ""
        token_problem = ""
        token_source = ""
        vault = "SamDesk"
        template: dict[str, str] = {}

        def version(self) -> str:
            return ""

        def refs(self, name: str) -> list[str]:
            return [f"op://SamDesk/{name}/credential"]

    monkeypatch.setattr(cli, "OnePassword", lambda: Fake())
    assert cli.main([]) == 0
    out = capsys.readouterr().out
    for name in ("CURSOR_API_KEY", *_TUNNEL):
        assert f"  {name}: op://SamDesk/{name}/credential" in out
    assert "planted-value-" not in out
