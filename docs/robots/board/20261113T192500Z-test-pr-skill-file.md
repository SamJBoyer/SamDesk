# test_pr skill → test file

## What changed

`.cursor/skills/test_pr/SKILL.md` no longer pushes branches or uses `gh` to open
pull requests. Invoking `test_pr` tells the agent to ensure a root-level file
named `test` exists and report its path.

## Why

Product intent shifted from a GitHub PR smoke test to a minimal local file
artifact.
