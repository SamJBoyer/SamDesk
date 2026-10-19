# load_desktop_environment

- module: samdesk_contracts.secret_store
- signature: load_desktop_environment(environ=None, *, onepassword=None) -> list[str]
- when: The desktop canvas first removes every ambient copy of the desktop secrets, their aliases (GITHUB_TOKEN) and OP_SERVICE_ACCOUNT_TOKEN from `environ`, then sets what 1Password supplies. A name 1Password lacks is left unset, never taken from the shell. Does nothing when SAMDESK_SECRETS_DIR is set. Returns log notes, names only.
- replaces: load_desktop_environment, where an already-set variable won (card 20261017T232004Z-da3a7b54-load_desktop_environment)
