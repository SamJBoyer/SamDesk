<API>

CHECK_PROMPT
Read the prompt and the cabled repo. The selected model looks at the codebase
and lists gaps — underspecified scope, missing acceptance criteria, ambiguous
targets, or references to code that is not there. Findings land in the
findings well. The model does not file the issue. Enter inserts a line.
Ctrl+Enter calls this unless a clean check is already sitting on this prompt.

FILE_ISSUE
Read the prompt, ask the selected model to define it as a GitHub issue, and
open that issue on the cabled repo. The model does not reply in the prompt.
The file button always files. Ctrl+Enter files only after a clean check of
the current prompt. A pasted photo is uploaded onto the issue. The status
light blinks while that runs and stays lit when the issue is open. An
unchanged failure retries the same request. Capturing the graph keeps that
retry, and an unchanged filed issue does not open a second one.

</API>
<connections>

GIT sink

</connections>
