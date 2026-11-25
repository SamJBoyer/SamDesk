# Work Stage

A WORK_ORDER output. The catalog name is `WorkOrderStage`. The title is WORK STAGE.

REPO, TARGET, and COMMAND arrive as flat string dicts. The face reads them every frame. A WHEN merges them and, when that merge is new, posts one WORK hash for each cabled task stage. The same merge again posts nothing. Typing on a producer does not post. A repeated key is refused, and the status names it (`blocked — ref`).

`repo_url` is the REPO (a GitHub URL is stored as `https://github.com/owner/repo`). A branch TARGET is `ref`. An issue TARGET is `issue`, the number without a `#`. `title` is the command's first line when the command did not set one. `instructions` are the command. `auto_pr` is `"true"` when nobody set it. `Act on #N` is added later, by Task Stage, when the order carries `issue`.

The face says `unplugged` when a required pin has no cable, and `empty` when the seated dict is `{}` or lacks its key. One gap names that input (`unplugged command`). Several say `waiting`. A publish shows `sent HH:MM`.

There is no public call. The cables are the interface.

Saved graphs that say `WorkStage` still load as TaskStage. This node does not use that name.
