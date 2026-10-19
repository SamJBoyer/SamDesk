# Board

Capture for new and revised functions. `Docs/ROBOTS.md` is the manual agents trust. Cards in this directory are an inbox of unreviewed claims. They are not canon. `Docs/board/promoted/` is the archive of cards already folded into that manual. Agents do not write there, and they do not treat it as a second manual.

Add a card when you add a function or revise one. Do not edit `Docs/ROBOTS.md` unless the issue you are working says to synthesize named board cards into it. Do not edit a card that is already in the tree. Two cards for the same symbol are both kept until a person picks one.

## Filename

`Docs/board/YYYYMMDDTHHMMSSZ-<8 lowercase hex chars>-<symbol>.md`

- The timestamp is UTC.
- The eight hex characters are random. If that path already exists, pick a new suffix.
- `<symbol>` is the function name as one path segment: letters, digits, `_`, and `-`.
- One function per file.

## Card

```markdown
# <symbol>

- module: <import path or node package>
- signature: <call as an agent would write it>
- when: <one sentence>
- replaces: <one line, or "nothing">
```

`replaces` names the previous signature this card retires, or `nothing` when the function is new.

## Promotion

Promotion is a human gate. A person names the card filenames worth keeping. One follow-up change does all of the following:

- Updates only the matching parts of `Docs/ROBOTS.md`.
- Moves each named card from `Docs/board/` into `Docs/board/promoted/`.
- Leaves every card that was not named in the inbox.

A synthesis issue is the only time an agent edits `Docs/ROBOTS.md`.
