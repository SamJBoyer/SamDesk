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


def install_egress_filter() -> str:
    """Install the rules for IPv4 and (when the kernel has it) IPv6. ``""`` is success."""
    error = _install("iptables", DENY_V4)
    if error:
        return error
    # Docker networks are IPv4-only unless enabled; a missing ip6tables is fine.
    probe = _run(["ip6tables", "-S"])
    if probe.returncode == 0:
        return _install("ip6tables", DENY_V6)
    return ""


def rules_present() -> bool:
    done = _run(["iptables", "-S", CHAIN])
    return done.returncode == 0 and "REJECT" in done.stdout
