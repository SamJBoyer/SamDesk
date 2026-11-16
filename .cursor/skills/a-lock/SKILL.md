---
name: a-lock
description: >-
  Takes a reference GitHub issue, examines it against the code in the repo,
  and posts one comment with the necessary open questions and unanswered
  blockers. Leaves the issue title and body unchanged. Use when the user
  says A-LOCK, asks to refine a reference git issue, or wants an issue
  locked against the code.
disable-model-invocation: true
---

# A-LOCK

The agent takes the reference git issue, examines the issue in context to the code in the repo, and adds necessary open questions and un-answered blockers. The agent should refine the reference git issue.

The refinement is one new comment on that issue. Do not edit the title or the body.

## Reference issue

The user names the issue: a GitHub URL, `owner/repo#n`, or a number. A bare number is an issue on the repo that contains this workspace. If they did not name an issue, ask for it. Do not choose one.

## Examine

1. Read the issue and its comments (`gh issue view <ref> --comments`).
2. List the claims the issue makes: the change, the files, the current behavior, and how to tell it is done.
3. Read the code and tests those claims point at. Follow a claim until the code confirms it or fails to. Do not survey the repo.

A question a later comment already answered is answered. A question the code answers is answered. Do not ask it again.

## What to add

**Open question.** A decision or fact the issue needs, which the code does not settle. Answering it changes the work.

**Blocker.** The issue cannot be implemented correctly until this is answered. The issue and the code disagree, a required behavior is not in the repo, or two readings would produce different code.

Add only what is still necessary. If the code settles it, leave it out. Do not add refactors, extra scope, or questions the issue does not depend on.

If a prior A-LOCK comment already lists the same items and nothing has changed, do not post again. Tell the user the issue is unchanged.

## Comment

Post with `gh issue comment`. One comment. Write the body to a UTF-8 file and pass it with `--body-file`. Use this shape:

```markdown
A-LOCK

## Open questions
- <what is unresolved>. Checked: `<path>` (`<symbol>`).

## Blockers
- <what stops a correct implementation>. Checked: `<path>` (`<symbol>`).
```

An empty section is the single line `None.`

Do not add labels. Do not close or reopen the issue. Do not file a new issue. Do not change product code.

## Example

The issue says `parse_github_repo` accepts only `https://` URLs. The function also accepts `git@github.com:...`.

```markdown
A-LOCK

## Open questions
None.

## Blockers
- The issue says only `https://` repo URLs are valid. `parse_github_repo` also accepts `git@github.com:...`. Rejecting SSH URLs would contradict the code. Checked: `source/contracts/` (`parse_github_repo`).
```
