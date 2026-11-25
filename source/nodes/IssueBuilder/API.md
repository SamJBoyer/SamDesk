<API>

FILE_ISSUE
Read the chat text, ask the selected model to define it as a GitHub issue, and open that issue on the cabled repo (`repo_url`). The model does not reply in the chat. Enter inserts a line. Ctrl+Enter calls this. A pasted photo is uploaded onto the issue. The status light blinks while the issue is filing and stays lit when it is open. Ctrl+Enter again on an unchanged failure retries the same request. Capturing the graph keeps that retry, and an unchanged filed issue does not open a second one.

</API>
<connections>

REPO input

</connections>
