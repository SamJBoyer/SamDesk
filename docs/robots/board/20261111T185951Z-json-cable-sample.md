# JSON cable sample lives with the tests

## Issue

`tests/test_json_cable.py::test_recorded_sample_faces_as_an_opened_pull` read `metrics/ingress/pull-requests.jsonl`. `.gitignore` retires `metrics/` (`New runtime files go to output/`). That file was not in the worktree and has no git history. `output/ingress/pull-requests.jsonl` is the live server log and is not a fixture.

## Change

The test reads `tests/fixtures/json_cable/pull-requests.jsonl`. That file is one `{event, delivery, body}` line: action `opened`, number `356`, a title containing `JSON cable`, and `body.pull_request.merged` false. The delivery id is not part of the title.

`CableGraph` and `Link` are imported inside the tests that seat a cable. The recorded-sample test only needs `json_cable`, so the host venv can run it without Dear PyGui.

## Notes

Do not point this test at `metrics/` or at `output/ingress/`.
