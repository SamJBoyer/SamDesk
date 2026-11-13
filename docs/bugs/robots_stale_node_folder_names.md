# ROBOTS.md names node folders that no longer exist

Commits `666ca98` ("updated node names") and `a1daa72` renamed the folders under
`source/Nodes/`. `docs/robots/ROBOTS.md` still lists the old paths, so an agent
that follows it opens folders that are not there.

| ROBOTS.md says | Folder on disk |
|----------------|----------------|
| `source/nodes/CloudFactory` | `source/Nodes/CursorCloudFactory` |
| `source/nodes/CloudRemote` | `source/Nodes/CursorRemoteFactory` |
| `source/nodes/WorkDispatcher` | `source/Nodes/TicketDispatcher` |
| `source/nodes/MergeManager` | `source/Nodes/MergeResolver` |
| `source/nodes/GitIssueBuilder` | `source/Nodes/IssueBuilder` |
| `source/nodes/GitWebhook` | `source/Nodes/Webhook` |
| `source/nodes/PullNumber` | `source/Nodes/PRNumber` |
| `source/nodes/Git` | `source/Nodes/GhAccessNode` |

The case changed too: `source/nodes/` is `source/Nodes/` on disk. That does not
matter on Windows, but it does in the Linux container.

The node READMEs have the same drift. For example,
`source/Nodes/CursorCloudFactory/README.md` still says `metrics/` where
ROBOTS.md says `output/`.

Fix: a synthesis pass on ROBOTS.md that uses the folder names above. Catalog ids
(`cloud_factory`, `work_dispatcher`, ...) were not checked here and may differ
from the folder names.
