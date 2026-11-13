---
name: test
description: >-
  Creates a root-level file named `test`, commits it, and pushes to GitHub. Use
  when the user invokes test, /test, or asks to create the test file.
---

# test file

Single outcome: file `test` exists at the repository root on the current
branch, and that branch is pushed to `origin` on GitHub.

## Rules

- Touch only the `test` file unless the user asks for more.
- Path is `{repo_root}/test` — not `test.txt`, not a subdirectory.
- If `test` already exists, report its path and do not overwrite unless the user
  asks to replace it.
- Stage and commit only `test`. Do not add unrelated changes.
- Do not force-push `main` or `master`.
- Do not update git config.

## Workflow

1. Confirm repository root (`git rev-parse --show-toplevel` when git is available).
2. If `test` is missing, create it. Default contents: a single newline (empty
   file is also fine).
3. **Repo state** (parallel): `git status`, current branch, `git remote -v`.
   Confirm `origin` points at GitHub; if there is no `origin`, stop and tell
   the user to add a GitHub remote.
4. **Commit** when `test` is new or modified:
   - `git add test`
   - `git commit -m "$(cat <<'EOF'
   Add test file.

   EOF
   )"`
   On PowerShell without bash: `git commit -m "Add test file."`
   If `test` is already committed and unchanged, skip this step.
5. **Push**: `git push -u origin HEAD` (drop `-u` when upstream is already set).
6. **Report**: absolute path to `test`, branch name, whether a new commit was
   made, and the GitHub repo URL (`gh repo view --json url -q .url` or
   `origin` URL).

## If push fails

- Not authenticated: tell the user to run `gh auth login` or fix Git HTTPS/SSH
  credentials, then retry the push.
- Rejected non-fast-forward: explain the branch is behind remote; do not
  force-push unless the user explicitly asks.
