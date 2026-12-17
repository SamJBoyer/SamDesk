Fixture node packages for graph-runner tests (`tests/test_graph_runner.py`).
They are found only when `SAMDESK_NODES_ROOT` points here (or at a copy), so
they never show up in the canvas catalog. Not real nodes; not in `source/nodes`.

- `RunnerTestCounter`: a model with WHEN in/out, a signal output, a signal
  input, a parameter, a public action and a view input, and a 10 Hz tick.
- `RunnerTestWorker`: back-end only. Its model declares the `RunnerTestWorker`
  back-end and has no logic; the back-end writes its launch parameters to
  `RUNNERTEST:BACKEND:<MEMBER_ID>` and sleeps.
- `RunnerTestNoModel`: a node with no `get_model_spec` (`no_model`).
