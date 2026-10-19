# resolve_launch_secrets

- module: samdesk_contracts.secret_store
- signature: resolve_launch_secrets(names, *, env=None, onepassword=None, dotenv=None) -> LaunchSecrets(values, sources, notes)
- when: A launcher resolves each name: launching shell, then 1Password (asked only for names the shell left empty), then the legacy .env. Sources are `environment`, `1Password`, `.env` or empty. 1Password trouble goes into `notes`, never raised.
- replaces: resolve_launch_secrets(names, *, env=None, store=None, dotenv=None) with LaunchSecrets.store_note
