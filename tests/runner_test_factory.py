"""Supervisor-launched factory for the cutover test. Only Cursor and GitHub are fakes."""

from CloudFactoryManager.manager import CloudFactoryManager
from samdesk_canvas.testing.fakes import FakeCloudFactory, FakeGh
from samdesk_contracts import NodeRuntime
from samdesk_contracts.factory import RunStatus
from samdesk_contracts.supervisor_client import redis_connect
from samdesk_contracts.wire import cloud


def main() -> None:
    redis = redis_connect()

    class Cursor(FakeCloudFactory):
        def poll(self, run_key: str) -> RunStatus:
            # Let the test reload the graph during a genuinely unsettled run.
            if not redis.exists("test:cursor:release"):
                return RunStatus(status=cloud.STATUS_RUNNING)
            return super().poll(run_key)

    github = FakeGh()
    github.add_issue(41, "Fix the lamp")
    github.add_pull_request(1, body="Fixed the lamp.")

    def github_request(method, path, **kwargs):
        result = github(method, path, **kwargs)
        if method == "PATCH" and result[0]:
            redis.rpush("test:github:pull-bodies", github.pull_requests[0].body)
        return result

    with NodeRuntime.from_env("CursorCloudFactory"):
        CloudFactoryManager(
            redis=redis,
            runtime=Cursor(polls_before_finish=0),
            github=github_request,
            poll_interval=0.05,
            run_poll_interval=0.05,
        ).run_forever()


if __name__ == "__main__":
    main()
