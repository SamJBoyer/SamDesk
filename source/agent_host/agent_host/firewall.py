"""The egress filter: the agent may reach the internet and nothing of ours.

A compose network of its own is not enough. On Docker Desktop a container
reaches the host's loopback-published ports (the canvas's Redis on 6379, the MCP
server on 8765) through ``host.docker.internal`` / the VM gateway, and on Linux
through the bridge gateway. So the runner, root with ``NET_ADMIN``, rejects every
private, link-local and multicast range before it takes a job, in the one
network namespace the agent shares. Loopback stays open (the CLI talks to
itself, and Docker's DNS is ``127.0.0.11``).

Slot users hold no capabilities and cannot change these rules. The runner fails
closed: no firewall, no jobs.
"""

from __future__ import annotations

import subprocess
from typing import Sequence

CHAIN = "AGENT_EGRESS"
DENY_V4 = (
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "169.254.0.0/16",
    "100.64.0.0/10",
    "198.18.0.0/15",
    "224.0.0.0/4",
    "240.0.0.0/4",
)
DENY_V6 = ("fc00::/7", "fe80::/10", "ff00::/8")


def _run(argv: Sequence[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(list(argv), capture_output=True, text=True, check=False, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(list(argv), 127, "", f"{argv[0]}: {exc}")


def _install(binary: str, deny: Sequence[str]) -> str:
    """Rebuild the chain and hook it into OUTPUT. Returns an error text, or ``""``."""
    # Idempotent: remove an earlier hook and chain first.
    while _run([binary, "-D", "OUTPUT", "-j", CHAIN]).returncode == 0:
        pass
    _run([binary, "-F", CHAIN])
    _run([binary, "-X", CHAIN])
    steps = [[binary, "-N", CHAIN]]
    steps.append([binary, "-A", CHAIN, "-o", "lo", "-j", "ACCEPT"])
    steps.append([binary, "-A", CHAIN, "-m", "conntrack", "--ctstate", "ESTABLISHED,RELATED", "-j", "ACCEPT"])
    for cidr in deny:
        steps.append([binary, "-A", CHAIN, "-d", cidr, "-j", "REJECT"])
    steps.append([binary, "-I", "OUTPUT", "1", "-j", CHAIN])
    for step in steps:
        done = _run(step)
        if done.returncode != 0:
            return (done.stderr or done.stdout or f"{binary} failed").strip()
    return ""


def global_ipv6_addresses(proc_file: str = "/proc/net/if_inet6") -> list[str]:
    """IPv6 addresses of this container that are not loopback or link-local.

    ``/proc/net/if_inet6`` lines: address (32 hex), ifindex, prefix length, scope,
    flags, device. Scope ``0x20`` is link-local, ``0x10`` host (loopback).
    """
    found = []
    try:
        lines = open(proc_file, encoding="utf-8").read().splitlines()
    except OSError:
        return found
    for line in lines:
        parts = line.split()
        if len(parts) >= 6 and parts[3] not in ("20", "10"):
            raw = parts[0]
            found.append(":".join(raw[i : i + 4] for i in range(0, 32, 4)))
    return found


def install_egress_filter(proc_file: str = "/proc/net/if_inet6") -> str:
    """Install the rules for IPv4 and IPv6. ``""`` is success; anything else is a reason to refuse jobs.

    IPv6 fails closed: if the container has a routable IPv6 address and the rules
    for it cannot be installed, the filter is not installed.
    """
    error = _install("iptables", DENY_V4)
    if error:
        return error
    probe = _run(["ip6tables", "-S"])
    if probe.returncode == 0:
        return _install("ip6tables", DENY_V6)
    addresses = global_ipv6_addresses(proc_file)
    if addresses:
        return (
            "this container has a routable IPv6 address "
            f"({addresses[0]}) and ip6tables is not usable ({(probe.stderr or probe.stdout).strip()[:80]}); "
            "refusing to take jobs (set enable_ipv6: false on the network)"
        )
    return ""


def remove_egress_filter() -> None:
    """Take the chain out again (tests; never called by the runner)."""
    for binary in ("iptables", "ip6tables"):
        while _run([binary, "-D", "OUTPUT", "-j", CHAIN]).returncode == 0:
            pass
        _run([binary, "-F", CHAIN])
        _run([binary, "-X", CHAIN])


def rules_present() -> bool:
    done = _run(["iptables", "-S", CHAIN])
    return done.returncode == 0 and "REJECT" in done.stdout
