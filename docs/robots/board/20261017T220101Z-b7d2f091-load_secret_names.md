# load_secret_names

- module: samdesk_contracts.secrets
- signature: load_secret_names(anchor) -> tuple[str, ...]
- when: A node loads the names in secrets.yaml next to its entry point, and passes them as BeSpec.secrets.
- replaces: nothing
