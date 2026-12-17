# DOCSTRUCT

This project follows DOCSTRUCT, a convention shared by agents and human operators so they can communicate clearly.

## `docs/robots/ROBOTS.md`

`ROBOTS.md` is an agent-curated list of the notes documenting the repo. ROBOTS.md contains functions, ideas, notes, procedures, protocols, and any other documents agents would find useful working in the codebase. Because humans don't need to read it, this document can be very verbose and specific. 

Never edit `ROBOTS.md` unless specifically asked. Special agents are tasked with consolidating notes into `ROBOTS.md`

## `docs/robots/board/`

When you finish a task, write a Markdown file in `docs/robots/board/`. Explain the issue you worked on, the change you made, and anything else a future agent needs to know. Always write a new board entry before wrapping up. 

## `docs/humans/`

Every file in `docs/humans/` is human-curated documentation for this repo. These files hold high-level notes about the design of the repo: what a human operator would want another human to know. A file is in this set because it lives in this directory. It does not need a particular name, including `HUMANS.md` or `ABSTRACTIONS.md`.

Read every file in `docs/humans/`.

Never modify a file in `docs/humans/` beyond simple spelling and grammar checks. If agents were to freely edit these documents, they would become bloated.

Files here can be structured differently based on the nuances of the repo. Some kinds of notes show up often:

- Abstractions: the most important of these documents. It describes the abstractions implemented in this repo. They keep the user oriented in the repo while changes happen quickly.
- Forbidden: things an agent must never do. 

## `docs/ontology/`

`docs/ontology/` contains an RDF file in OWL. It states the ontology the user wants agents to use.

Never edit the ontology unless specifically asked by a human operator. Treat it as the source of truth. A term the user writes as `UPPERCASE_LOWERCASE` is a defined term in that ontology.
