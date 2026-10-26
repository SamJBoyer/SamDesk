# abstractions run record

Task note, not a function card. Do not merge it into `ROBOTS.md`.

**Issue.** `docs/humans/ABSTRACTIONS.md` still said the factories' only record was `WORK` from WorkDispatcher (`issue`, `repo_url`), `CLOUDRUN` / `REMOTERUN`, `CLOUDFINISHED`, and `CLOUDQUEUE`. A handoff was described as the live run still holding the ticket. The 5is section above that list is the current interpretation: who is the model, what is the repo, where is the computer editing the files, when is when the agent starts, why is the request and its pictures.

**Change.** The run-record list now matches the wire. WorkDispatcher and MergeManager publish a whatwhy contract. The work stage writes `who`, `what`, `when`, `where`, and `why` on that same `WORK:<order_id>` and a publish on `WORK:<sink_id>` starts the factory. `CLOUDSETTLED:<order_id>` is the durable outcome (`finished` plus the pull URL, and failures and cancels). `CLOUDFINISHED` stays the trimmed stream of `startup_error`, `error`, and `cancelled`. A claim after handoff is read from `CLOUDSETTLED`. A pull request closed without merging stays hidden because that row is not cleared from GitHub.

Product code was not changed. `HUMANS.md` and the ontology were not edited.
