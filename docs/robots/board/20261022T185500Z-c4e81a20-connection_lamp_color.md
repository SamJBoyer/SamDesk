# connection_lamp_color

- module: samdesk_contracts.chrome
- signature: connection_lamp_color(state: str, now: float | None = None) -> tuple[int, int, int, int]
- when: Color of a lamp that reports a pingable remote. `error` (`CONN_ERROR`) is `STATUS_FAILURE` (red). `connected` (`CONN_CONNECTED`) is `STATUS_SUCCESS` (green). `connecting` (`CONN_CONNECTING`) breathes between `STATUS_OFF` and `STATUS_PENDING` (blue) over `CONN_PULSE_SEC` (1.1 s); pass `now` to sample the pulse. Any other state, including `idle` (`CONN_IDLE`), is `STATUS_OFF`. `CONN_LAMP_TIP` is the shared hover line for that lamp.
- replaces: nothing. Nodes used to pick their own red, green, static blue, blink, or orange for the same idea.
