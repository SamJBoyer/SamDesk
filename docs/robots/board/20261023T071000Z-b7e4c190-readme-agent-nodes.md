# readme-agent-nodes

Task note, not a function card.

**Issue.** After the house-cleaning change (PR #323, board `20261022T190000Z-7b85c1e0-house-cleaning-nodes.md`), the README agent section below `</human>` still named `source/Nodes/`, `source/samdesk_engine/`, removed catalog entries (Agent / Squad, Demo, PRManager), and AutoIntegrate. The house-cleaning card said README was not updated.

**Change.** Markdown only. The agent-facing README list now matches the tree on `dev`:

- Engine path is `source/SamDesk-Engine/samdesk_engine/` (`run_canvas.py` `_ENGINE_DIR`, `discovery.import_path_entries`).
- Discovery glob is `source/nodes/**/pyproject.toml` (`nodes_root()` returns `<source>/nodes`).
- Catalog folders that exist: Git, Folder, Pulse, CloudFactory, CloudRemote, GitIssueBuilder, WorkDispatcher, MergeManager.
- AutoIntegrate is MergeManager (`source/nodes/MergeManager`, catalog id `merge_manager`, title `MERGEMANAGER` in `chrome._COSTUMES`). CloudFactory orders come from WorkDispatcher or MergeManager.
- Folder stays FE-only: `folder_node.get_be_spec` returns `None`. `folder_app.py` is the FE UI (`build_ui`), same pattern as `git_app.py`.

Removed from the agent list: Agent / Squad, Demo (`aether-demo` / oscillator / chroma / stage), PRManager, AutoIntegrate.

The `<human>` block, `AGENTS.md`, `docs/humans/HUMANS.md`, `docs/robots/ROBOTS.md`, `docs/humans/ABSTRACTIONS.md`, and `docs/ontology/` were not edited.
