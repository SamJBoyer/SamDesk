# DOCSTRUCT

This project follows DOCSTRUCT, a convention shared by agents and human operators so they can communicate clearly.

## `docs/robots/ROBOTS.md`

`ROBOTS.md` is a curated list of the functions, objects, and notes in this repo. Agents read it to understand the codebase. Because humans don't need to read it, this document can be very verbose and specific. 

Never merge board items into `ROBOTS.md` unless you are specifically asked 

## `docs/robots/board/`

When you finish a task, write a Markdown file in `docs/robots/board/`. Explain the issue you worked on, the change you made, and anything else a future agent needs to know. Always write a new board entry before wrapping up. 

## `docs/humans/HUMANS.md`

`HUMANS.md` is a curated subset of `ROBOTS.md`. It contains the tasks, functions, and other notes a human operator needs in order to understand the repo quickly.

Never modify `HUMANS.md`. This document is for humans only.

## `docs/humans/ABSTRACTIONS.md`

`ABSTRACTIONS.md` is the most important documentation file. It describes the abstractions implemented in this repo.

Keep those abstractions well documented, accurate, and easy to understand. They keep the user oriented in the repo while changes happen quickly. Never edit ABSTRACTIONS.md unless specifically asked by a human. If agents freely contribute to human-centric documents, they inevitably get overwhelmed with uncurated text that leads to documentatin fatigue. 

## `docs/ontology/`

`docs/ontology/` contains an RDF file in OWL. It states the ontology the user wants agents to use.

Never edit the ontology unless specifically asked by a human operator. Treat it as the source of truth. A term the user writes as `UPPERCASE_LOWERCASE` is a defined term in that ontology.

## `docs/policies/`

Project-wide policies agents follow alongside root `AGENTS.md`.

| Policy | Role |
|---|---|
| `root-strategy.md` | Where code, docs, tests, tools, and output live |
| `docstruct.md` | This file — ROBOTS, board, humans docs, ontology |
| `node-style.md` | Implementing nodes: API, GUI, `parameters.yaml` / `secrets.yaml`, layout kit, visual rules |
