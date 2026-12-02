# Issue Builder

A chat that defines a request and files it as a GitHub issue on the cabled REPO. Ctrl+Enter sends (`FILE_ISSUE`); Enter adds a line. The selected model writes the issue up; its reply is never shown in the chat. A pasted photo is uploaded onto the issue. The lamp blinks while filing and stays lit when the issue is open. Ctrl+Enter again on an unchanged failure retries the same request; an unchanged filed issue does not open a second one.

## Layout of the package

- `issue_builder_model.py`: the model (`IssueBuilderModel`, no Dear PyGui). The draft, the retry (`PENDING` / `SETTLED`), the model picker, the photos and the filing live here. The filing is one worker job (`ctx.port.submit`); the lamp and its tooltip are state. A graph runner hosts it headless.
- `issue_builder_app.py`: the view (`ModelView`): the chat box, the dropdown, the lamp, word wrap, the clipboard read. It sends `set_draft`, `set_model`, `add_photo` and `FILE_ISSUE`; it holds no state.
- `issue_builder_node.py`: the entry point. `get_model_spec()` is cheap and imports no Dear PyGui; the view loads in `get_fe_spec()`.

The graph parameters are `DRAFT` (the chat text), `MODEL`, and `PENDING` / `SETTLED` (the retry Capture keeps).

Opening an issue acts outside the graph, so while a runner hosts this member's graph the canvas copy is passive: `FILE_ISSUE` there files nothing and the lamp tooltip says `view only · runner <graph> runs this node`. See `source/contracts/redis/runner.md` ("IssueBuilder and VisionBoard").
