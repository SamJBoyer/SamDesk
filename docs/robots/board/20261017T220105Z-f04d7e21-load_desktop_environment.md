# load_desktop_environment

- module: samdesk_contracts.secret_store
- signature: load_desktop_environment(environ=None, *, store=None) -> list[str]
- when: The desktop canvas opens the encrypted store itself. Does nothing when SAMDESK_SECRETS_DIR is already set (the container launcher delivered files). A variable that is already set wins. Returns log notes, names only.
- replaces: nothing
