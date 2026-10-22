# resolve_launch_secrets

- module: samdesk_contracts.secret_store
- signature: resolve_launch_secrets(names, *, onepassword=None) -> LaunchSecrets(values, sources, notes)
- when: Every value comes from 1Password. A same-named variable in the launching shell and any .env are ignored. A name 1Password cannot supply is returned empty with the reason in `notes`; nothing is raised. Sources are `1Password` or empty.
- replaces: resolve_launch_secrets(names, *, env=None, onepassword=None, dotenv=None), which preferred the shell and fell back to .env (card 20261017T232003Z-c92f6a43-resolve_launch_secrets)
