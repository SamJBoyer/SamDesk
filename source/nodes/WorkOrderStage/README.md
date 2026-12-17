# Work Stage

A WORK_ORDER output. The catalog name is `WorkOrderStage`. The title is WORK STAGE.

REPO, TARGET, and COMMAND arrive on cables. A WHEN input is the only trigger. A changed input, a typed command, and the logic tick never send anything; they only change the face. When WHEN fires and all three are non-empty, the node posts one WORK hash for each cabled task stage. If the three values equal the order already delivered, nothing new goes out and the face says `already sent`. A WHEN after an input changed sends one new order (a new `order_id`). A WHEN also retries an order that was not delivered (a task stage was not listening) or that Redis refused. When only some task stages missed the order, the retry posts to those alone; a stage that already took it is never sent it twice, and the order counts as sent once every cabled stage has it. COMMAND outputs commit their text, so a keystroke does not reach this node.

Wire WHEN from the selector that supplies TARGET (Branch Selector or Issue Selector), so a press sends the order; or from a Pulse.

The hash uses the Issue Selector contract. `what` and `repo_url` are the REPO (a GitHub URL is stored as `https://github.com/owner/repo`). A branch TARGET is `ref`. A TARGET that is `#N` or an issue URL is the issue to act on: `issue` is the number, and the instructions start with `Act on #N` before the command. `title` is the command's first line. `instructions` are the command.

The face shows each input in short form and the time of the last publish. An input pin with no cable reads `unplugged`. A pin with a cable whose value is empty reads `empty`. A seated cable never reads `missing`. The status names one gap (`unplugged: repo`, `empty: target`); several gaps say the bare word, and each row says which. With every input filled the status reads `ready` until a WHEN sends: then `sent HH:MM`, or `already sent` for a WHEN over the same inputs. An unplugged WHEN reads `unplugged: when`.

There is no public call. The cables are the interface.

Saved graphs that say `WorkStage` still load as TaskStage. This node does not use that name.
