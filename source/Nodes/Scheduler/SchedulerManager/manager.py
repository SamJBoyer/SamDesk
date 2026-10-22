"""Hold WORK and release it to a factory when the schedule allows.

Incoming hashes stay addressed to this member. A release mints a new hash
on each cabled factory sink. Serial mode keeps one released job in flight;
parallel mode forwards immediately. An ``after`` token (issue number or
order id) blocks a job until that predecessor has a factory outcome.

The FE writes ``SCHEDULEMODE`` and ``SCHEDULETARGET`` so this process can
keep releasing after the canvas closes. ``SCHEDULEQUEUE`` is arrival order.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Mapping, Optional

from samdesk_contracts import (
    node_should_stop,
    parameters_from_env,
    redis_connect,
    resolve_redis_url,
)
from samdesk_contracts.wire import schedule as sched_wire
from samdesk_contracts.wire import work as work_wire
from samdesk_contracts.wire.signal import FieldInbox

POLL_INTERVAL_SEC = 1.0
RECONNECT_WAIT_SEC = 3.0


def _sink_id_from_env() -> str:
    params = parameters_from_env()
    member = str(params.get("MEMBER_ID") or "").strip()
    if member:
        return member
    return str(os.environ.get("SAMDESK_UNIQUE_ID") or "").strip()


class SchedulerManager:
    """Ingest WORK, hold it, release it onto cabled factory sinks."""

    def __init__(
        self,
        *,
        redis_url: Optional[str] = None,
        redis: Any = None,
        sink_id: Optional[str] = None,
        group: str = "scheduler",
        poll_interval: float = POLL_INTERVAL_SEC,
        retry_delay: float = RECONNECT_WAIT_SEC,
    ) -> None:
        self.redis_url = resolve_redis_url(redis_url)
        self.sink_id = str(sink_id or "").strip() or _sink_id_from_env()
        self.group = group
        self.log = logging.getLogger(f"{self.group}.manager")
        self.poll_interval = float(poll_interval)
        self.retry_delay = float(retry_delay)
        self._redis = redis
        self._inbox: FieldInbox | None = None
        self._pending: list[tuple[str, dict[str, Any]]] = []
        self._force: set[str] = set()

    @property
    def redis(self) -> Any:
        if self._redis is None:
            self._redis = redis_connect(self.redis_url)
        return self._redis

    def set_sink_id(self, sink_id: str) -> None:
        self.sink_id = str(sink_id or "").strip()
        if self._inbox is not None:
            self._inbox.close()
            self._inbox = None

    def ensure_listen(self) -> None:
        if not self.sink_id:
            raise ValueError("Scheduler WORK sink_id is not set")
        if self._inbox is None:
            self._inbox = FieldInbox(self.redis, work_wire.work_channel(self.sink_id))
        self._inbox.listen()

    @property
    def pending_count(self) -> int:
        return len(self._pending)

    def mode(self) -> str:
        if not self.sink_id:
            return sched_wire.MODE_SERIAL
        try:
            raw = self.redis.hget(sched_wire.mode_key(self.sink_id), "mode")
        except Exception:
            self.log.debug("Could not read the schedule mode", exc_info=True)
            return sched_wire.MODE_SERIAL
        return sched_wire.parse_mode(raw)

    def targets(self) -> list[str]:
        if not self.sink_id:
            return []
        try:
            raw = self.redis.hget(sched_wire.target_key(self.sink_id), "sinks")
        except Exception:
            self.log.debug("Could not read the factory sinks", exc_info=True)
            return []
        return sched_wire.parse_targets(raw)

    def set_mode(self, mode: str) -> str:
        chosen = sched_wire.parse_mode(mode)
        if not self.sink_id:
            return chosen
        self.redis.hset(sched_wire.mode_key(self.sink_id), mapping={"mode": chosen})
        return chosen

    def set_targets(self, sinks: list[str]) -> list[str]:
        names = sched_wire.parse_targets(sinks)
        if not self.sink_id:
            return names
        self.redis.hset(
            sched_wire.target_key(self.sink_id),
            mapping={"sinks": sched_wire.targets_json(names)},
        )
        return names

    def force_release(self, order_id: str) -> bool:
        """Release this inbound job on the next poll, ignoring serial/after."""
        order_id = str(order_id or "").strip()
        if not order_id:
            return False
        self._force.add(order_id)
        return True

    def remove_job(self, order_id: str) -> bool:
        """Drop a job that has not been released. A live factory run stays."""
        order_id = str(order_id or "").strip()
        if not order_id:
            return False
        kept: list[tuple[str, dict[str, Any]]] = []
        found = False
        for key, fields in self._pending:
            current = str(fields.get("order_id") or "").strip()
            if current == order_id:
                job = self._job(order_id)
                if job and job.get("outbound_id"):
                    kept.append((key, fields))
                    continue
                found = True
                continue
            kept.append((key, fields))
        self._pending = kept
        self._force.discard(order_id)
        if found:
            try:
                self.redis.delete(sched_wire.job_key(order_id))
            except Exception:
                self.log.debug("Could not drop job %s", order_id, exc_info=True)
            self._persist_queue()
        return found

    def list_jobs(self) -> list[dict[str, str]]:
        out: list[dict[str, str]] = []
        seen: set[str] = set()
        for _key, fields in self._pending:
            order_id = str(fields.get("order_id") or "").strip()
            if not order_id or order_id in seen:
                continue
            seen.add(order_id)
            out.append(self._refresh_job(order_id, fields))
        return out

    def _ingest(self) -> None:
        self.ensure_listen()
        assert self._inbox is not None
        for ref in self._inbox.drain(timeout=0.2):
            try:
                key = work_wire.parse_work_ref(ref)
                fields = work_wire.load_work(self.redis, key)
            except ValueError as exc:
                self.log.error("Unusable WORK reference: %s", exc)
                continue
            self._remember(key, fields)

    def _remember(self, key: str, fields: Mapping[str, Any]) -> None:
        try:
            order_id = work_wire.cloud_order_from_work(fields)["order_id"]
        except ValueError:
            order_id = str(fields.get("order_id") or "").strip()
        if not order_id:
            return
        for _existing, current in self._pending:
            if str(current.get("order_id") or "").strip() == order_id:
                return
        job = self._job(order_id)
        if job and job.get("status") in sched_wire.TERMINAL_JOBS:
            return
        payload = dict(fields)
        self._pending.append((key, payload))
        self._write_job(self._job_from_work(payload, job))
        self._persist_queue()

    def _job_from_work(
        self, fields: Mapping[str, Any], existing: Optional[Mapping[str, str]] = None
    ) -> dict[str, str]:
        prior = dict(existing or {})
        after = sched_wire.normalize_after(fields.get("after")) or sched_wire.parse_after(
            fields.get("instructions"), fields.get("title")
        )
        if not after:
            after = sched_wire.normalize_after(prior.get("after"))
        outbound = str(prior.get("outbound_id") or fields.get("outbound_id") or "")
        status = prior.get("status") or sched_wire.STATUS_WAITING
        if outbound and status not in sched_wire.TERMINAL_JOBS:
            status = sched_wire.STATUS_RUNNING
        if status not in sched_wire.JOB_STATUSES:
            status = sched_wire.STATUS_WAITING
        return sched_wire.job_fields(
            order_id=str(fields.get("order_id") or ""),
            title=str(fields.get("title") or prior.get("title") or ""),
            issue=str(fields.get("issue") or fields.get("ticket") or prior.get("issue") or ""),
            after=after,
            outbound_id=outbound,
            status=status,
            sink_id=self.sink_id,
        )

    def _job(self, order_id: str) -> Optional[dict[str, str]]:
        try:
            raw = self.redis.hgetall(sched_wire.job_key(order_id))
        except Exception:
            return None
        if not raw:
            return None
        try:
            return sched_wire.parse_job(raw)
        except ValueError:
            return None

    def _write_job(self, fields: Mapping[str, str]) -> dict[str, str]:
        parsed = sched_wire.parse_job(fields)
        self.redis.hset(sched_wire.job_key(parsed["order_id"]), mapping=parsed)
        return parsed

    def _queue_ids(self) -> list[str]:
        if not self.sink_id:
            return []
        try:
            raw = self.redis.lrange(sched_wire.queue_key(self.sink_id), 0, -1)
        except Exception:
            self.log.debug("Could not read the held queue", exc_info=True)
            return []
        return sched_wire.parse_queue_ids(raw)

    def _persist_queue(self) -> None:
        if not self.sink_id:
            return
        ids: list[str] = []
        for _key, fields in self._pending:
            order_id = str(fields.get("order_id") or "").strip()
            if order_id and order_id not in ids:
                ids.append(order_id)
        key = sched_wire.queue_key(self.sink_id)
        try:
            pipe = self.redis.pipeline()
            pipe.delete(key)
            if ids:
                pipe.rpush(key, *ids)
            pipe.execute()
        except Exception:
            self.log.debug("Could not remember the held queue", exc_info=True)

    def _leftover_work(self) -> dict[str, dict[str, Any]]:
        """Open inbound hashes, keyed by order id. SCAN order is not arrival order."""
        out: dict[str, dict[str, Any]] = {}
        if not self.sink_id:
            return out
        try:
            rows = work_wire.list_work(self.redis, sink_id=self.sink_id)
        except Exception:
            self.log.debug("Could not reread open WORK", exc_info=True)
            return out
        for fields in rows:
            if str(fields.get("sink_id") or "").strip() != self.sink_id:
                continue
            try:
                order_id = work_wire.cloud_order_from_work(fields)["order_id"]
            except ValueError:
                continue
            if order_id:
                out[order_id] = dict(fields)
        return out

    @staticmethod
    def _leftover_rank(order_id: str, fields: Mapping[str, Any]) -> tuple[int, str, str]:
        issue = str(fields.get("issue") or fields.get("ticket") or "").strip().lstrip("#")
        number = int(issue) if issue.isdigit() else 10**9
        return (number, issue, order_id)

    def _adopt(self, order_id: str, fields: Mapping[str, Any], pending: set[str]) -> None:
        if not order_id or order_id in pending:
            return
        job = self._job(order_id)
        if job and job.get("status") in sched_wire.TERMINAL_JOBS:
            return
        self._pending.append((work_wire.work_key(order_id), dict(fields)))
        pending.add(order_id)
        if job is None:
            self._write_job(self._job_from_work(fields))

    def _requeue_open_orders(self) -> None:
        if not self.sink_id:
            return
        pending: set[str] = set()
        for _key, fields in self._pending:
            pending.add(str(fields.get("order_id") or "").strip())
        leftovers = self._leftover_work()
        for order_id in self._queue_ids():
            fields = leftovers.get(order_id)
            if fields is None:
                try:
                    fields = work_wire.load_work(self.redis, work_wire.work_key(order_id))
                except ValueError:
                    continue
            self._adopt(order_id, fields, pending)
        # Published while this process was down: the hash survived, the PUBLISH
        # did not. Keep a stable order (issue number, then id) instead of SCAN.
        for order_id, fields in sorted(
            leftovers.items(),
            key=lambda item: self._leftover_rank(item[0], item[1]),
        ):
            self._adopt(order_id, fields, pending)

    def _stored_jobs(self) -> dict[str, dict[str, str]]:
        """Inbound jobs without refreshing outcomes (safe for after-checks)."""
        out: dict[str, dict[str, str]] = {}
        for _key, fields in self._pending:
            order_id = str(fields.get("order_id") or "").strip()
            if not order_id:
                continue
            out[order_id] = self._job(order_id) or self._job_from_work(fields)
        return out

    def _predecessor_ready(self, after: str) -> bool:
        token = sched_wire.normalize_after(after)
        if not token:
            return True
        for job in self._stored_jobs().values():
            if job["order_id"] == token or job["issue"] == token:
                if job.get("outbound_id"):
                    outcome = sched_wire.settled_for(
                        self.redis, order_id=job["outbound_id"]
                    )
                    return outcome is not None
                return job["status"] in sched_wire.TERMINAL_JOBS
        issue = token if token.isdigit() else ""
        order_id = "" if issue else token
        return sched_wire.settled_for(self.redis, order_id=order_id, issue=issue) is not None

    def _refresh_job(self, order_id: str, fields: Mapping[str, Any]) -> dict[str, str]:
        job = self._job(order_id) or self._job_from_work(fields)
        outbound = job.get("outbound_id") or ""
        if outbound:
            outcome = sched_wire.settled_for(self.redis, order_id=outbound)
            if outcome is not None:
                failed = outcome.get("status") in sched_wire.FAILED_RUNS
                job["status"] = (
                    sched_wire.STATUS_FAILED if failed else sched_wire.STATUS_DONE
                )
                return self._write_job(job)
            if job["status"] not in sched_wire.TERMINAL_JOBS:
                job["status"] = sched_wire.STATUS_RUNNING
                return self._write_job(job)
        if job["status"] in sched_wire.TERMINAL_JOBS:
            return job
        if job.get("after") and not self._predecessor_ready(job["after"]):
            job["status"] = sched_wire.STATUS_BLOCKED
        elif job["status"] != sched_wire.STATUS_RUNNING:
            job["status"] = sched_wire.STATUS_WAITING
        return self._write_job(job)

    def _in_flight(self) -> bool:
        for job in self._stored_jobs().values():
            if job["status"] == sched_wire.STATUS_RUNNING or (
                job.get("outbound_id") and job["status"] not in sched_wire.TERMINAL_JOBS
            ):
                return True
        return False

    def _release(self, key: str, fields: Mapping[str, Any]) -> bool:
        try:
            order = work_wire.cloud_order_from_work(fields)
        except ValueError as exc:
            self.log.error("Unusable WORK hash %s: %s", key, exc)
            return False
        sinks = self.targets()
        if not sinks:
            self.log.debug("No factory sink cabled; holding %s", order["order_id"])
            return False
        inbound = order["order_id"]
        job = self._job(inbound) or self._job_from_work(fields)
        if job.get("outbound_id"):
            return False
        contract = {
            name: fields.get(name, "")
            for name in fields
            if name not in {"order_id", "sink_id", "source_id"}
        }
        contract["title"] = order["title"]
        contract["instructions"] = order["instructions"]
        contract["repo_url"] = order["repo_url"]
        contract["issue"] = order.get("issue") or ""
        outbound = ""
        for sink in sinks:
            outbound = work_wire.dispatch_work(self.redis, sink, {**contract})
        job["outbound_id"] = outbound
        job["status"] = sched_wire.STATUS_RUNNING
        self._write_job(job)
        try:
            self.redis.hset(key, mapping={"outbound_id": outbound})
        except Exception:
            self.log.debug("Could not stamp outbound on %s", key, exc_info=True)
        fields = dict(fields)
        fields["outbound_id"] = outbound
        for index, (pending_key, pending_fields) in enumerate(self._pending):
            if pending_key == key:
                self._pending[index] = (key, fields)
                break
        self._force.discard(inbound)
        self.log.info("Released %s → %s", inbound, outbound)
        return True

    def _release_ready(self) -> int:
        released = 0
        serial = self.mode() == sched_wire.MODE_SERIAL
        for key, fields in list(self._pending):
            order_id = str(fields.get("order_id") or "").strip()
            if not order_id:
                continue
            job = self._refresh_job(order_id, fields)
            if job["status"] in sched_wire.TERMINAL_JOBS:
                continue
            if job.get("outbound_id"):
                continue
            forced = order_id in self._force
            if not forced:
                if job["status"] == sched_wire.STATUS_BLOCKED:
                    continue
                if serial and self._in_flight():
                    continue
            if self._release(key, fields):
                released += 1
                if serial:
                    break
        return released

    def poll_once(self) -> int:
        self._requeue_open_orders()
        self._ingest()
        launched = self._release_ready()
        self._persist_queue()
        return launched

    def run_forever(self) -> None:
        self.log.info("Scheduler listening on WORK:%s", self.sink_id)
        try:
            while not node_should_stop():
                try:
                    self.poll_once()
                    time.sleep(self.poll_interval)
                except KeyboardInterrupt:
                    self.log.info("Interrupted; shutting down")
                    return
                except Exception:
                    self.log.exception(
                        "Poll failed; retrying in %.1fs", self.retry_delay
                    )
                    if self._inbox is not None:
                        self._inbox.close()
                        self._inbox = None
                    time.sleep(self.retry_delay)
        finally:
            if self._inbox is not None:
                self._inbox.close()
                self._inbox = None


def main() -> None:
    SchedulerManager().run_forever()


if __name__ == "__main__":
    main()
