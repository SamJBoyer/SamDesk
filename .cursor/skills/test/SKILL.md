---
name: test
description: >-
  Creates a file named `test` at the repository root. Use when the user invokes
  test, /test, or asks to create the test file.
---

# test file

Single outcome: a regular file named `test` exists at the repository root (same
directory as `.git` when this checkout is a git repo).

## Rules

- Touch only the `test` file unless the user asks for more.
- Path is `{repo_root}/test` — not `test.txt`, not a subdirectory.
- If `test` already exists, report its path and do not overwrite unless the user
  asks to replace it.

## Workflow

1. Confirm repository root from the workspace path (or `git rev-parse --show-toplevel`
   when git is available).
2. If `test` is missing, create it. Default contents: a single newline (empty
   file is also fine).
3. **Report**: absolute path to `test` and whether the file was created or already
   present.
