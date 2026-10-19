# secret_store_cli

- module: scripts/secret_store.py
- signature: python scripts/secret_store.py [status | check [NAME ...] | set-token [--stdin] | clear-token | grant NAME PATH [--writable] | revoke NAME]
- when: `status` shows op, sign-in source, vault and references without reading a secret; `check` reads each secret once and prints ok or the reason, never a value. `grant`/`revoke` are unchanged.
- replaces: init, import-env, set, unset, key, add-computer, remove-computer, use-store
