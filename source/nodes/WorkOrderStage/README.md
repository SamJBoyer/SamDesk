# Work Stage

A WORK_ORDER source. The catalog name is `WorkOrderStage`. The title is WORK STAGE.

REPO, TARGET, and COMMAND arrive on cables. When all three are non-empty, and that trio is not the one already published, the node posts one WORK hash for each cabled task stage. The same three values again publish nothing. COMMAND sources commit their text, so a keystroke does not publish.

The hash uses the Ticket Dispatcher contract. `what` and `repo_url` are the REPO (a GitHub URL is stored as `https://github.com/owner/repo`). A branch TARGET is `ref`. A TARGET that is `#N` or an issue URL is the issue to act on: `issue` is the number, and the instructions start with `Act on #N` before the command. `title` is the command's first line. `instructions` are the command.

The face shows each input in short form, or `missing`, and the time of the last publish. One empty input names itself on the status (`needs command`). Several empty inputs say `waiting`; each row still says which one is missing.

There is no public call. The cables are the interface.

Saved graphs that say `WorkStage` still load as TaskStage. This node does not use that name.
