"""A fake Managed Agents client and a fake GitHub for ClaudeCloudFactory tests.

No network, no API key. The fake keeps the shapes the real ``anthropic==2.22.0``
SDK returns (``session.status``, ``session.metadata``, ``event.type`` /
``stop_reason.type``), and raises the SDK's own exception classes so the
runtime's error handling is exercised for real. Every call is recorded in
``FakeManagedAgents.calls`` as ``(name, kwargs)`` so a test can assert what was
(and was not) sent.
"""

from __future__ import annotations

import queue
import threading
from types import SimpleNamespace
from typing import Any, Iterable, Optional

import anthropic
import httpx

_REQUEST = httpx.Request("POST", "https://api.anthropic.com/v1/x")


def api_error(status: int, message: str, *, headers: Optional[dict[str, str]] = None) -> Exception:
    """The SDK exception for an HTTP status."""
    response = httpx.Response(status, headers=headers or {}, request=_REQUEST)
    cls = {
        400: anthropic.BadRequestError,
        401: anthropic.AuthenticationError,
        403: anthropic.PermissionDeniedError,
        404: anthropic.NotFoundError,
        409: anthropic.ConflictError,
        429: anthropic.RateLimitError,
        500: anthropic.InternalServerError,
    }.get(status, anthropic.APIStatusError)
    return cls(message, response=response, body=None)


def timeout_error() -> Exception:
    return anthropic.APITimeoutError(request=_REQUEST)


def ns(**fields: Any) -> SimpleNamespace:
    return SimpleNamespace(**fields)


class FakeStream:
    """``events.stream``: a context manager that yields pushed events until closed."""

    _END = object()

    def __init__(self) -> None:
        self.queue: "queue.Queue[Any]" = queue.Queue()
        self.closed = False

    def push(self, event: Any) -> None:
        self.queue.put(event)

    def close(self) -> None:
        self.closed = True
        self.queue.put(self._END)

    def __enter__(self) -> "FakeStream":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def __iter__(self):
        while True:
            item = self.queue.get()
            if item is self._END:
                return
            if isinstance(item, Exception):
                raise item
            yield item


class _Namespace:
    def __init__(self, owner: "FakeManagedAgents") -> None:
        self.owner = owner

    def _call(self, name: str, /, **kwargs: Any) -> Any:
        self.owner.calls.append((name, kwargs))
        failure = self.owner.failures.get(name)
        if failure is not None:
            exc = failure.pop(0) if isinstance(failure, list) else failure
            if isinstance(failure, list) and not failure:
                self.owner.failures.pop(name, None)
            if exc is not None:
                raise exc


class _Agents(_Namespace):
    def create(self, **kwargs: Any) -> Any:
        self._call("agents.create", **kwargs)
        agent = ns(id=f"agent_{len(self.owner.agents) + 1:03d}", version=1, archived_at=None, **kwargs)
        self.owner.agents[agent.id] = agent
        return agent

    def retrieve(self, agent_id: str, **kwargs: Any) -> Any:
        self._call("agents.retrieve", agent_id=agent_id)
        if agent_id not in self.owner.agents:
            raise api_error(404, "agent not found")
        return self.owner.agents[agent_id]

    def list(self, **kwargs: Any) -> Iterable[Any]:
        self._call("agents.list", **kwargs)
        return list(self.owner.agents.values())

    def update(self, agent_id: str, **kwargs: Any) -> Any:
        self._call("agents.update", agent_id=agent_id, **kwargs)
        agent = self.owner.agents[agent_id]
        expected = kwargs.get("version")
        if expected is not None and expected != agent.version:
            raise api_error(409, "version mismatch")
        changes = {k: v for k, v in kwargs.items() if k != "version"}
        if any(getattr(agent, k, None) != v for k, v in changes.items()):
            for key, value in changes.items():
                setattr(agent, key, value)
            agent.version += 1
        return agent


class _Environments(_Namespace):
    def create(self, **kwargs: Any) -> Any:
        self._call("environments.create", **kwargs)
        env = ns(id=f"env_{len(self.owner.environments) + 1:03d}", archived_at=None, **kwargs)
        self.owner.environments[env.id] = env
        return env

    def retrieve(self, environment_id: str, **kwargs: Any) -> Any:
        self._call("environments.retrieve", environment_id=environment_id)
        if environment_id not in self.owner.environments:
            raise api_error(404, "environment not found")
        return self.owner.environments[environment_id]

    def list(self, **kwargs: Any) -> Iterable[Any]:
        self._call("environments.list", **kwargs)
        return list(self.owner.environments.values())

    def update(self, environment_id: str, **kwargs: Any) -> Any:
        self._call("environments.update", environment_id=environment_id, **kwargs)
        env = self.owner.environments[environment_id]
        for key, value in kwargs.items():
            setattr(env, key, value)
        return env


class _Credentials(_Namespace):
    def list(self, vault_id: str, **kwargs: Any) -> Iterable[Any]:
        self._call("vaults.credentials.list", vault_id=vault_id)
        return list(self.owner.credentials.get(vault_id, []))

    def create(self, vault_id: str, **kwargs: Any) -> Any:
        self._call("vaults.credentials.create", vault_id=vault_id, **kwargs)
        auth = dict(kwargs["auth"])
        token = auth.pop("token", "")
        cred = ns(
            id=f"cred_{sum(len(v) for v in self.owner.credentials.values()) + 1:03d}",
            archived_at=None,
            auth=ns(**auth),
            token=token,
        )
        self.owner.credentials.setdefault(vault_id, []).append(cred)
        return cred

    def update(self, credential_id: str, *, vault_id: str, **kwargs: Any) -> Any:
        self._call("vaults.credentials.update", credential_id=credential_id, vault_id=vault_id, **kwargs)
        for cred in self.owner.credentials.get(vault_id, []):
            if cred.id == credential_id:
                cred.token = kwargs["auth"].get("token", cred.token)
                return cred
        raise api_error(404, "credential not found")


class _Vaults(_Namespace):
    def __init__(self, owner: "FakeManagedAgents") -> None:
        super().__init__(owner)
        self.credentials = _Credentials(owner)

    def create(self, **kwargs: Any) -> Any:
        self._call("vaults.create", **kwargs)
        vault = ns(id=f"vlt_{len(self.owner.vaults) + 1:03d}", archived_at=None, **kwargs)
        self.owner.vaults[vault.id] = vault
        return vault

    def retrieve(self, vault_id: str, **kwargs: Any) -> Any:
        self._call("vaults.retrieve", vault_id=vault_id)
        if vault_id not in self.owner.vaults:
            raise api_error(404, "vault not found")
        return self.owner.vaults[vault_id]

    def list(self, **kwargs: Any) -> Iterable[Any]:
        self._call("vaults.list", **kwargs)
        return list(self.owner.vaults.values())


class _Events(_Namespace):
    def send(self, session_id: str, *, events: list[dict[str, Any]], **kwargs: Any) -> Any:
        self._call("sessions.events.send", session_id=session_id, events=events)
        session = self.owner.sessions[session_id]
        for event in events:
            if event.get("type") == "user.interrupt":
                self.owner.interrupts.append(session_id)
                if session.status == "running" and self.owner.interrupt_works:
                    self.owner.go_idle(session_id, "end_turn")
        return ns(data=[])

    def list(self, session_id: str, **kwargs: Any) -> Iterable[Any]:
        self._call("sessions.events.list", session_id=session_id, **kwargs)
        events = list(self.owner.sessions[session_id].events)
        types = kwargs.get("types")
        if types:
            events = [e for e in events if e.type in types]
        if kwargs.get("order") == "desc":
            events.reverse()
        limit = kwargs.get("limit")
        return events[:limit] if limit else events

    def stream(self, session_id: str, **kwargs: Any) -> FakeStream:
        self._call("sessions.events.stream", session_id=session_id, **kwargs)
        stream = FakeStream()
        self.owner.streams.setdefault(session_id, []).append(stream)
        return stream


class _Sessions(_Namespace):
    def __init__(self, owner: "FakeManagedAgents") -> None:
        super().__init__(owner)
        self.events = _Events(owner)

    def create(self, **kwargs: Any) -> Any:
        self._call("sessions.create", **kwargs)
        if self.owner.create_creates_before_failing:
            self.owner.create_creates_before_failing = False
            self._make(kwargs)
            raise timeout_error()
        return self._make(kwargs)

    def _make(self, kwargs: dict[str, Any]) -> Any:
        session = ns(
            id=f"sesn_{len(self.owner.sessions) + 1:03d}",
            status="running",
            metadata=dict(kwargs.get("metadata") or {}),
            events=[],
            create_kwargs=kwargs,
            budget=kwargs.get("budget"),
        )
        self.owner.sessions[session.id] = session
        self.owner.emit(session.id, "user.message", content=kwargs["initial_events"][0]["content"])
        return session

    def retrieve(self, session_id: str, **kwargs: Any) -> Any:
        self._call("sessions.retrieve", session_id=session_id)
        if session_id not in self.owner.sessions:
            raise api_error(404, "session not found")
        return self.owner.sessions[session_id]

    def list(self, **kwargs: Any) -> Iterable[Any]:
        self._call("sessions.list", **kwargs)
        items = list(self.owner.sessions.values())
        items.reverse()
        if self.owner.list_hides > 0:
            # A session the server has accepted but does not list yet.
            self.owner.list_hides -= 1
            return []
        return items


class _Models(_Namespace):
    def list(self, **kwargs: Any) -> Any:
        self._call("models.list", **kwargs)
        return ns(data=[ns(id="claude-sonnet-5-5")])


class FakeManagedAgents:
    """``anthropic.Anthropic`` as far as ClaudeCloudFactory uses it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        # name -> exception, or a list of exceptions / ``None`` consumed in order.
        self.failures: dict[str, Any] = {}
        self.agents: dict[str, Any] = {}
        self.environments: dict[str, Any] = {}
        self.vaults: dict[str, Any] = {}
        self.credentials: dict[str, list[Any]] = {}
        self.sessions: dict[str, Any] = {}
        self.streams: dict[str, list[FakeStream]] = {}
        self.interrupts: list[str] = []
        self.options: list[dict[str, Any]] = []
        self.interrupt_works = True
        self.create_creates_before_failing = False
        self.list_hides = 0
        self._event_seq = 0
        self._lock = threading.Lock()
        self.beta = ns(
            agents=_Agents(self),
            environments=_Environments(self),
            sessions=_Sessions(self),
            vaults=_Vaults(self),
        )
        self.models = _Models(self)

    # --- SDK surface ---

    def with_options(self, **options: Any) -> "FakeManagedAgents":
        self.options.append(options)
        return self

    # --- test controls ---

    def names(self, prefix: str = "") -> list[str]:
        return [name for name, _kw in self.calls if name.startswith(prefix)]

    def count(self, name: str) -> int:
        return sum(1 for call, _kw in self.calls if call == name)

    def emit(self, session_id: str, kind: str, **fields: Any) -> Any:
        with self._lock:
            self._event_seq += 1
            event = ns(id=f"sevt_{self._event_seq:05d}", type=kind, **fields)
            self.sessions[session_id].events.append(event)
            streams = list(self.streams.get(session_id, ()))
        for stream in streams:
            if not stream.closed:
                stream.push(event)
        return event

    def go_idle(self, session_id: str, stop: str = "end_turn") -> None:
        self.sessions[session_id].status = "idle"
        self.emit(session_id, "session.status_idle", stop_reason=ns(type=stop), stop_details=None)

    def go_running(self, session_id: str) -> None:
        self.sessions[session_id].status = "running"
        self.emit(session_id, "session.status_running")

    def terminate(self, session_id: str, message: str = "") -> None:
        if message:
            self.emit(session_id, "session.error", error=ns(type="unknown_error", message=message))
        self.sessions[session_id].status = "terminated"
        self.emit(session_id, "session.status_terminated")


class FakeGitHub:
    """``github_request`` for the two endpoints the runtime reads."""

    def __init__(self) -> None:
        self.pulls: list[dict[str, Any]] = []
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.error = ""
        self.default_branch = "main"
        # ``branch -> sha``; a test moves a branch by assigning a new sha.
        self.shas: dict[str, str] = {}

    def add_pull(self, owner: str, repo: str, branch: str, number: int, *, state: str = "open") -> str:
        url = f"https://github.com/{owner}/{repo}/pull/{number}"
        self.pulls.append(
            {
                "number": number,
                "state": state,
                "html_url": url,
                "head": {"ref": branch, "label": f"{owner}:{branch}"},
                "repo": f"{owner}/{repo}",
            }
        )
        return url

    def __call__(self, method: str, path: str, *, query: Any = None, **kwargs: Any):
        self.calls.append((method, path, dict(query or {})))
        if self.error:
            return (False, None, self.error)
        parts = path.strip("/").split("/")
        if method == "GET" and len(parts) == 3 and parts[0] == "repos":
            return (True, {"default_branch": self.default_branch}, "")
        if method == "GET" and len(parts) >= 5 and parts[0] == "repos" and parts[3] == "branches":
            branch = "/".join(parts[4:])
            return (True, {"commit": {"sha": self.shas.get(branch, "sha0")}}, "")
        if method == "GET" and len(parts) >= 4 and parts[0] == "repos" and parts[3] == "pulls":
            repo = f"{parts[1]}/{parts[2]}"
            mine = [p for p in self.pulls if p["repo"] == repo]
            if len(parts) == 5:
                for pull in mine:
                    if str(pull["number"]) == parts[4]:
                        return (True, pull, "")
                return (False, None, "HTTP 404: Not Found")
            head = str((query or {}).get("head") or "")
            state = str((query or {}).get("state") or "all")
            return (
                True,
                [
                    p
                    for p in mine
                    if (not head or p["head"]["label"] == head) and state in ("all", p["state"])
                ],
                "",
            )
        return (False, None, f"not faked: {method} {path}")
