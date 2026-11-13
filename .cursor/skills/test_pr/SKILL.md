---
name: test_pr
description: >-
  Creates a GitHub pull request titled "test". Use when the user invokes
  test_pr, /test_pr, or asks to create the test pull request.
---

# test PR

Single outcome: open one pull request in the repo’s PR list with title exactly `test`.

## Rules

- Use the `gh` CLI for every GitHub step.
- PR title must be exactly `test` (lowercase).
- Do not change unrelated files. Touch only what this workflow needs for the PR.
- Do not force-push `main` or `master`.

## Workflow

1. **Repo state** (parallel shell calls): `git status`, current branch, and whether `origin` is ahead/behind.
2. **Existing PR**: If a PR titled `test` is already open from the current branch, report its URL and stop.
3. **Branch `test`**:
   - If not on `test`: `git fetch origin` then `git checkout -B test origin/main` when `main` exists locally or on origin; otherwise use the repo default branch from `gh repo view --json defaultBranchRef`.
   - If `test` has no commits ahead of the default branch, add one empty commit: `git commit --allow-empty -m "test pr skill"`.
4. **Push**: `git push -u origin test`
5. **Open PR**:

   ```bash
   gh pr create --title "test" --body "$(cat <<'EOF'
   Test pull request created by the test_pr skill.
   EOF
   )"
   ```

   On PowerShell without bash, use: `gh pr create --title "test" --body "Test pull request created by the test_pr skill."`

6. **Report**: Return the PR URL from `gh pr create` output.

## If `gh` fails

- Not authenticated: tell the user to run `gh auth login` and retry.
- PR already exists for branch `test`: run `gh pr list --head test --json url,title` and return the matching URL.
