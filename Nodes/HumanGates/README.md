# Human gates

A human gate is a node where a person approves a step in the graph. Everything
around it is automatic; the gate is the place where a human still says *this
one, now*.

Two of them live here. They are separate nodes because what pressing a row means
is genuinely different, not because the panel is:

| Node | Tracks | Pressing a row |
|------|--------|----------------|
| WorkDispatcher | `agent-ready` issues (or whichever label the operator picks) | orders CloudFactory to do that ticket |
| AutoIntegrate | open PRs whose merge-check `mergeable` status failed | orders CloudFactory to fix that pull request, on the PR's own branch |

## What they share

A list of tickets. The repo URL comes from a GIT sink
cabled to a Git node; the gates do not have a URL field. WorkDispatcher also
has a **target label** dropdown filled from the labels that actually exist on
the connected repo, saved into the graph as `ISSUE_LABEL`, and a POLL sink that
fetches that remote when a POLL or WILDCARD cable fires. It does not poll
on a timer. AutoIntegrate has a connection lamp
and a **depth** field that sizes the node to fit that many tickets, and no
label: merge-check's fail signal *is* its queue. Clicking a WorkDispatcher
ticket dispatches it and moves the GitHub issue from `agent-ready` to
`in-progress`. Each poll is a snapshot, so an issue that lost the target
label leaves the board. Clicking an AutoIntegrate ticket dispatches a fix and
stales that PR on the bar so the next poll cannot send a second agent at the
same conflict; the stale mark drops if the PR leaves the fail list.

The GitHub reading half is shared code — `megadesk_contracts.human_gate` —
because "which labels does this repo have", "which issues carry this one", and
"which PRs did merge-check mark mergeable / conflicting" should each have one
answer. Those reads use GitHub's REST API (`GH_TOKEN` / `GITHUB_TOKEN`) so a
poll can pull a page of issue bodies in one HTTP call instead of shelling out
to `gh`. The deciding half is not shared, and there is no base class: these are
the same idea wearing two different backends, and forcing them through one
would only move the difference somewhere less visible.

```text
Nodes/HumanGates/
  WorkDispatcher/   agent-ready issue  → CLOUDORDER (ref: default)
  AutoIntegrate/    mergeable=failure  → CLOUDORDER (ref: the PR branch)
```

Each is its own installable node with its own `MegaDesk.nodes` entry point
(`work_dispatcher`, `auto_integrate`); the nesting groups them, it does not merge
them.

## Why AutoIntegrate needs a branch

A merge conflict lives on the pull request's branch, so an agent sent to fix one
has to stand on that branch. CloudFactory therefore takes an optional `ref` on
the order and falls back to `dev` when it is absent — see
`megadesk_contracts.wire.factory.DEFAULT_STARTING_REF`. WorkDispatcher never
sets it; AutoIntegrate always does.

AutoIntegrate learns the branch from the PR itself.
`.github/workflows/merge-check.yml` posts a check named
`mergeable` onto each PR head (and re-posts when `dev` moves).
`list_merge_prs` in `megadesk_contracts.human_gate` is how AutoIntegrate and
PRManager both read that signal. If the check is missing, they fall back to
the pull's native `mergeable` field so a new cloud PR still appears.
