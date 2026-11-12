#!/usr/bin/env python3
"""Check this computer's 1Password wiring and manage its folder grants.

    python tools/scripts/secret_store.py                      # setup and references; no secret is read
    python tools/scripts/secret_store.py check [NAME ...]     # read each secret once; says ok or why not
    python tools/scripts/secret_store.py set-token            # keep the service account token in the OS keychain
    python tools/scripts/secret_store.py clear-token
    python tools/scripts/secret_store.py grant notes C:/Users/me/Notes [--writable]
    python tools/scripts/secret_store.py revoke notes

With no names, the status list and ``check`` cover every desktop secret plus
the server secrets ``GITHUB_WEBHOOK_SECRET`` and ``NGROK_AUTHTOKEN``. A name
passed to ``check`` is read by itself.

Secret values live in 1Password, in the ``SamDesk`` vault: the secret
``GH_TOKEN`` is the item ``GH_TOKEN`` with a ``credential`` (or ``password``)
field. ``secrets.op.env`` can point a name at any other ``op://`` reference.
``set-token`` is the only way a secret reaches SamDesk: no shell variable,
``.env`` or desktop-app sign-in stands in for it. Values are never printed.
Policy: docs/robots/ROBOTS.md (Host secrets).
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "source" / "SamDesk-Contracts"))

from samdesk_contracts.onepassword import (  # noqa: E402
    ENV_VAULT,
    OnePassword,
    OnePasswordError,
    clear_token,
    store_token,
    template_path,
)
from samdesk_contracts.secret_store import (  # noqa: E402
    desktop_secret_names,
    grant_folder,
    read_host_folders,
    revoke_folder,
)
from samdesk_contracts.secrets import is_secret_name  # noqa: E402
from stack_env import SERVER_SECRETS  # noqa: E402


def default_secret_names() -> list[str]:
    """Desktop secrets plus the server tunnel secrets (``SERVER_SECRETS``).

    A bare check has to read ``GITHUB_WEBHOOK_SECRET`` and ``NGROK_AUTHTOKEN``.
    Launchers already resolve that pair, and ``up.py`` still starts the canvas
    when the tunnel secret is missing.
    """
    return sorted(set(desktop_secret_names()) | set(SERVER_SECRETS))


def _status(client: OnePassword) -> int:
    version = client.version()
    if client.binary:
        print(f"1Password CLI: {client.binary}" + (f" ({version})" if version else ""))
    else:
        print("1Password CLI: not found; install it and put `op` on PATH")
    if client.token_problem:
        print(f"sign-in: NOT USABLE. The token in the {client.token_source} is wrong: {client.token_problem}.")
        print("  store it again: python tools/scripts/secret_store.py set-token")
    elif client.token_source:
        print(f"sign-in: service account token from the {client.token_source}")
    else:
        print("sign-in: NO TOKEN. Nothing can be read until you run: python tools/scripts/secret_store.py set-token")
    print(f"vault: {client.vault}" + (f" (from {ENV_VAULT})" if os.environ.get(ENV_VAULT) else ""))
    print(f"template: {template_path().name} ({len(client.template)} explicit reference(s))")
    for name in default_secret_names():
        print(f"  {name}: {client.refs(name)[0]}" + (" (or /password)" if name not in client.template else ""))
    grants = read_host_folders()
    for name, grant in sorted(grants.items()):
        mode = "writable" if grant.writable else "read-only"
        print(f"folder {name}: {grant.path} ({mode})")
    print("run `check` to read each secret once")
    return 0


def _check(client: OnePassword, names: list[str]) -> int:
    chosen = names or default_secret_names()
    bad = [name for name in chosen if not is_secret_name(name)]
    if bad:
        print(f"error: not a secret name: {', '.join(bad)}", file=sys.stderr)
        return 2
    reading = client.read_many(chosen)
    if reading.problem:
        print(f"1Password unavailable: {reading.problem}", file=sys.stderr)
        return 1
    failed = 0
    for name in chosen:
        if name in reading.values:
            print(f"{name}: ok")
        else:
            failed += 1
            print(f"{name}: missing ({reading.missing.get(name, 'not read')})")
    return 1 if failed else 0


def _set_token(from_stdin: bool) -> int:
    if from_stdin:
        value = sys.stdin.readline()
    else:
        print("Paste the token (nothing is echoed). If a paste is cut or altered, pipe it instead:")
        print("  Get-Clipboard | python tools/scripts/secret_store.py set-token --stdin")
        value = getpass.getpass("service account token: ")
    store_token(value)
    print("service account token saved to the OS keychain")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("status", help="show setup and references; reads no secret")
    check = sub.add_parser("check", help="read each secret once and report ok or why not")
    check.add_argument("names", nargs="*")
    token = sub.add_parser("set-token", help="keep the service account token in the OS keychain")
    token.add_argument("--stdin", action="store_true", help="read the token from stdin")
    sub.add_parser("clear-token", help="remove the keychain token")
    grant = sub.add_parser("grant", help="grant a local folder under a short name")
    grant.add_argument("name")
    grant.add_argument("path")
    grant.add_argument("--writable", action="store_true")
    revoke = sub.add_parser("revoke", help="remove a folder grant")
    revoke.add_argument("name")
    args = parser.parse_args(argv)

    try:
        if args.command in (None, "status"):
            return _status(OnePassword())
        if args.command == "check":
            return _check(OnePassword(), args.names)
        if args.command == "set-token":
            return _set_token(args.stdin)
        if args.command == "clear-token":
            print("keychain token removed" if clear_token() else "there was no keychain token")
            return 0
        if args.command == "grant":
            made = grant_folder(args.name, Path(args.path), writable=args.writable)
            mode = "writable" if made.writable else "read-only"
            print(f"folder {made.name}: {made.path} ({mode})")
            return 0
        if args.command == "revoke":
            removed = revoke_folder(args.name)
            print(f"folder {args.name} {'revoked' if removed else 'was not granted'}")
            return 0
    except (OnePasswordError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
