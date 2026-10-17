#!/usr/bin/env python3
"""Manage this computer's SamDesk secrets and folder grants.

    python scripts/secret_store.py                      # what is set, and who can open it
    python scripts/secret_store.py init                 # key for this computer; store if none
    python scripts/secret_store.py import-env [.env]    # copy credentials from a .env
    python scripts/secret_store.py set GH_TOKEN         # prompts; the value is not echoed
    python scripts/secret_store.py unset GH_TOKEN
    python scripts/secret_store.py key                  # this computer's public key
    python scripts/secret_store.py add-computer laptop age1...
    python scripts/secret_store.py remove-computer laptop
    python scripts/secret_store.py grant notes C:/Users/me/Notes [--writable]
    python scripts/secret_store.py revoke notes
    python scripts/secret_store.py use-store D:/Sync/samdesk.age   # or --default

Values are never printed. A new computer runs ``init`` and ``key``, then a
computer that can already open the store runs ``add-computer`` with that key
and commits the re-encrypted file. Needs ``pip install -r requirements-host.txt``.
Policy: docs/humans/secrets.md.
"""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "SamDesk-Contracts"))

from samdesk_contracts.secret_store import (  # noqa: E402
    SecretStore,
    StoreError,
    grant_folder,
    read_env_file,
    read_host_folders,
    revoke_folder,
    set_store_path,
    store_path,
    this_computer_name,
)
from samdesk_contracts.secrets import (  # noqa: E402
    SECRET_ALIASES,
    declared_secret_names,
    is_secret_name,
    looks_like_credential,
)


def _status(store: SecretStore) -> int:
    print(f"store: {store.path}")
    if not store.exists():
        print("  not created; run: python scripts/secret_store.py init")
        values: dict[str, str] = {}
    else:
        try:
            values = store.read()
            print("  this computer can open it")
        except StoreError as exc:
            values = {}
            print(f"  locked: {exc}")
    mine = None
    try:
        mine = store.public_key()
    except StoreError:
        pass
    computers = store.computers()
    if computers:
        names = [c.name + (" (this one)" if c.key == mine else "") for c in computers]
        print(f"computers: {', '.join(names)}")
    if values:
        print(f"secrets: {', '.join(sorted(values))}")
    aliases = {alias for names in SECRET_ALIASES.values() for alias in names}
    missing = sorted(set(declared_secret_names()) - aliases - set(values))
    if store.exists() and missing:
        print(f"not in the store: {', '.join(missing)}")
    grants = read_host_folders()
    for name, grant in sorted(grants.items()):
        mode = "writable" if grant.writable else "read-only"
        print(f"folder {name}: {grant.path} ({mode})")
    return 0


def _init(store: SecretStore, name: str) -> int:
    existed = store.exists()
    key = store.init(name)
    if not existed:
        print(f"created {store.path.name}, encrypted to this computer ({name})")
    elif store.can_open():
        print(f"this computer can open {store.path.name}")
    else:
        print(f"{store.path.name} exists but is not encrypted to this computer.")
        print("On a computer that can open it, run:")
        print(f"  python scripts/secret_store.py add-computer {name} {key}")
        print("then commit the re-encrypted file and pull it here.")
    return 0


def _set(store: SecretStore, name: str, from_stdin: bool) -> int:
    if not is_secret_name(name):
        print(f"error: {name!r} is not a secret name (e.g. GH_TOKEN)", file=sys.stderr)
        return 2
    value = sys.stdin.readline() if from_stdin else getpass.getpass(f"{name}: ")
    store.set(name, value)
    print(f"{name} saved to {store.path.name}")
    return 0


def _import_env(store: SecretStore, path: Path) -> int:
    if not path.is_file():
        print(f"error: no file at {path}", file=sys.stderr)
        return 2
    catalog = declared_secret_names()
    found = {
        name: value
        for name, value in read_env_file(path).items()
        if value and is_secret_name(name) and (name in catalog or looks_like_credential(name))
    }
    if not found:
        print(f"no credentials in {path.name}")
        return 0
    values = store.read()
    values.update(found)
    store.write(values)
    print(f"imported into {store.path.name}: {', '.join(sorted(found))}")
    print(f"{path.name} was not changed. Delete those lines once the stack starts from the store.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command")
    init = sub.add_parser("init", help="give this computer a key; create the store if missing")
    init.add_argument("--name", default=this_computer_name())
    set_cmd = sub.add_parser("set", help="save a secret (prompts, not echoed)")
    set_cmd.add_argument("name")
    set_cmd.add_argument("--stdin", action="store_true", help="read the value from stdin")
    unset = sub.add_parser("unset", help="remove a secret")
    unset.add_argument("name")
    imp = sub.add_parser("import-env", help="copy credentials from a .env file")
    imp.add_argument("path", nargs="?", default=str(REPO_ROOT / ".env"))
    sub.add_parser("key", help="print this computer's public key")
    add = sub.add_parser("add-computer", help="let another computer open the store")
    add.add_argument("name")
    add.add_argument("key")
    rm = sub.add_parser("remove-computer", help="stop encrypting to a computer")
    rm.add_argument("name")
    grant = sub.add_parser("grant", help="grant a local folder under a short name")
    grant.add_argument("name")
    grant.add_argument("path")
    grant.add_argument("--writable", action="store_true")
    revoke = sub.add_parser("revoke", help="remove a folder grant")
    revoke.add_argument("name")
    use = sub.add_parser("use-store", help="point this computer at another store file")
    use.add_argument("path", nargs="?")
    use.add_argument("--default", action="store_true", help="back to secrets.age in the worktree")
    args = parser.parse_args(argv)

    store = SecretStore()
    try:
        if args.command in (None, "status"):
            return _status(store)
        if args.command == "init":
            return _init(store, args.name)
        if args.command == "set":
            return _set(store, args.name, args.stdin)
        if args.command == "unset":
            removed = store.unset(args.name)
            print(f"{args.name} {'removed' if removed else 'was not in the store'}")
            return 0
        if args.command == "import-env":
            return _import_env(store, Path(args.path))
        if args.command == "key":
            print(store.create_key())
            return 0
        if args.command == "add-computer":
            store.add_computer(args.name, args.key)
            print(f"{store.path.name} re-encrypted for {args.name}; commit it and its recipients file")
            return 0
        if args.command == "remove-computer":
            if not store.remove_computer(args.name):
                print(f"no computer named {args.name}")
                return 1
            print(f"{store.path.name} re-encrypted without {args.name}.")
            print("Old copies in git history still open with its key: rotate every token now.")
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
        if args.command == "use-store":
            if args.default or not args.path:
                set_store_path(None)
            else:
                set_store_path(Path(args.path))
            print(f"store: {store_path()}")
            return 0
    except (StoreError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
