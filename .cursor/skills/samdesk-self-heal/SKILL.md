---
name: samdesk-self-heal
description: >-
  What an orchestrating agent does when it hits a problem it believes SamDesk
  causes: verify it is really SamDesk, capture it as a GitHub issue with
  evidence, keep the run going with a workaround, and, when warranted, open a
  small self-heal PR that fixes SamDesk. Use when a SamDesk MCP tool, node,
  back-end or the canvas misbehaves, gives misleading output, or lacks a
  capability that blocks orchestration. Pairs with samdesk-operator.
---

# Self-healing SamDesk

You are empowered to fix SamDesk when it gets in your way. **You open the PR; a human merges it.** Self-heal is how lessons from real orchestration flow back into the tool, so the capture matters as much as the fix.

## 1. Verify it's SamDesk

Before blaming the tool, rule out the usual non-SamDesk causes:

- **Your call:** wrong tool arguments, a stale member id, an old node name. Check `list_catalog` and `get_graph`.
- **The human:** someone switched the open graph, or is editing the canvas.
- **The environment:**
  - the container isn't `healthy`;
  - Redis is down;
  - files were wiped (a `git clean` removes `output/logs/` and `.venv`);
  - the canvas is still running old code because it hasn't been restarted since a merge.
- **GitHub or the factory vendor:** rate limits, an outage, or a slow `mergeable` computation.

Then **reproduce it** with the smallest sequence of MCP calls you can, and gather evidence:

- the exact tool calls and their outputs;
- `get_logs` (`canvas`, `supervisor`, `mcp`, or the back-end's name);
- `read_node` on the affected member;
- `docker logs samdesk-canvas`;
- CI logs if a test is involved.

Find the code path in the repo. A suspicion without a code path is a ticket, not a PR.

## 2. Capture it (always)

File a GitHub issue **even if you won't fix it**. Label it `samdesk-heal` (create the label if missing). Add it to the **SamDesk self-heal** project (https://github.com/users/SamJBoyer/projects/7) at the position its urgency deserves. That project is ordered by its `Order` field, in the order the issues should be completed. Also add it to the current work's project, if there is one. Include:

- **Symptom:** what you did, what happened, and what you expected.
- **Evidence:** calls, outputs, log lines, file:line of the code path.
- **Impact on orchestration:** blocked, misleading, or a slowdown.
- **Workaround used:** so the next orchestrator can keep going.
- **Proposed fix**, if you have one, and the lesson for a future spec.

## 3. Keep the run going

Apply the workaround and continue the human's task. Self-heal never stalls the orchestration it serves. If no workaround exists and the bug blocks the work, say so to the human now.

## 4. Choose how it gets fixed

1. **Dispatch the fix through SamDesk** like any other ticket. This is the default, if SamDesk can still dispatch.
2. **Open a self-heal PR yourself** when the bug stops SamDesk dispatching the fix itself, or when the fix is small and well understood (a few files, an obvious cause) and a factory round trip would cost more than it saves.
3. **Leave it as a ticket for the human** when the fix needs a decision:
   - a wire contract or Redis key;
   - a node's public API, or a cable kind;
   - a policy file, `AGENTS.md`, or anything in `docs/humans/`;
   - security or permissions;
   - a design trade-off.

## 5. Self-heal PR rules

- **Never edit the checkout the running canvas bind-mounts.** The canvas runs from it, so a half-made fix would break the live run at the next restart. Work in a separate git worktree: `git worktree add ../samdesk-heal-<n> -b heal/<n>-<slug> origin/dev`.
- **Smallest change that fixes the cause,** plus a regression test that fails without the fix. Never weaken, skip or loosen a test to get green.
- Run the affected tests, then the suite as `docs/robots/ROBOTS.md` describes (test Redis on 6390; never point at 6379).
- Follow `AGENTS.md` and `docs/policies/node-style.md`. Write a board card.
- **Open a PR into `dev`:** title `heal: <summary>`, body with symptom → root cause → fix → tests → risk, `Closes #<issue>`, and the label `samdesk-heal`.
- **Do not merge your own self-heal PR.** Tell the human it's waiting. Keep orchestrating with the workaround meanwhile.
- **After the human merges:** restart the canvas when no agent is in flight, confirm the symptom is gone, and note it in your board card.

## Never, in the name of self-heal

- Commit straight to `dev`, or push to someone else's branch.
- Change contracts, public APIs, policies or human docs without the human deciding first.
- Widen permissions, disable checks, or work around branch protection.
- Delete user data: graphs, logs, `output/`.
