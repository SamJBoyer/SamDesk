"""RunnerTestWorker's back-end: record the launch parameters in Redis, then sleep until killed."""

from __future__ import annotations

import json
import os
import time

import redis

from samdesk_contracts.parameters import parameters_from_env


def main() -> None:
    params = parameters_from_env()
    client = redis.Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
    member = params.get("MEMBER_ID", "")
    client.rpush(f"RUNNERTEST:BACKEND:{member}", json.dumps({"pid": os.getpid(), "parameters": params}))
    time.sleep(300)


if __name__ == "__main__":
    main()
