# load_desktop_environment

- module: samdesk_contracts.secret_store
- signature: load_desktop_environment(environ=None, *, onepassword=None) -> list[str]
- when: The desktop canvas reads 1Password itself for every name nodes declare plus CURSOR_API_KEY and GH_TOKEN (`desktop_secret_names()`), skipping names already set. Does nothing when SAMDESK_SECRETS_DIR is set. The service account token goes to op only, not into environ. Returns log notes, names only.
- replaces: load_desktop_environment(environ=None, *, store=None) which opened secrets.age
