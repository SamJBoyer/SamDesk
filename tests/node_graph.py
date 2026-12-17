"""A graph on the runner's real model host for tests of node workflows."""
import os

from samdesk_runtime import ModelHost, Scheduler
from samdesk_runtime.runner.catalog import ModelCatalog


class NodeGraph:
    def __init__(self, redis_factory):
        self.scheduler = Scheduler(redis_factory=redis_factory)
        self.host = ModelHost("workflow", self.scheduler, redis_url=os.environ["REDIS_URL"])
        self.catalog = ModelCatalog()

    def add(self, member, node, **parameters):
        entry = self.catalog.lookup(node)
        assert entry.model, entry.problem
        self.host.add_member(member, node, entry.model, parameters=parameters)

    def wire(self, source, pin, target, input_pin=None):
        self.host.connect({
            "src": {"member_id": source, "name": pin, "role": "out"},
            "dst": {"member_id": target, "name": input_pin or pin, "role": "in"},
            "kind": pin,
        })

    def start(self):
        self.host.start()
        for member in self.host.members():
            if member.work_subscription:
                assert member.work_subscription.wait_ready(5), member.member_id

    def wait(self, condition):
        assert self.scheduler.run_until(condition, timeout=7)

    def call(self, member, action, **args):
        return self.host.call(member, action, args)

    def state(self, member):
        return self.host.snapshot(member)["state"]

    def close(self):
        self.host.stop()
        self.scheduler.close()

