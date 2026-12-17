# Operator docs name the server container

## Issue

`README.md`, `tools/scripts/down.py`, and `output/README.md` still described the stack from before `server` was its own compose service. `README.md` said `up.py` starts the canvas container, and that container starts Redis and publishes Selkies. It linked `docs/humans/specs/container.md`, which is not in the tree. `down.py` said ingress and ngrok were compose services. `output/README.md` listed `ingress/pull-requests.jsonl` and omitted `ingress/state.json` and `ingress/events.jsonl`.

## Change

`README.md` Containers now names `canvas`, `server` (`samdesk-server`: the webhook receiver and the ngrok tunnel), and `output/ingress/`. The missing container-spec link is removed. The `up.py` script line names the same three services. `down.py` says `server` is the one compose service that runs the receiver and spawns ngrok. `output/README.md` lists `state.json` and `events.jsonl` next to `pull-requests.jsonl`.

## Notes

`docs/robots/ROBOTS.md` already described this stack and was not edited. This change does not claim the ingress path has been shown on the canvas. `README.md` still links `docs/humans/specs/integration_testing.md`, which is also missing; that link was left as it was.
