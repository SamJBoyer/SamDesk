"""The Supervisor: back-end process lifecycle, run inside the Engine process.

``Supervisor`` (``service.py``) is what the Engine starts and stops. It
consumes ``SUPERVISOR:LAUNCHREQUEST`` / ``SUPERVISOR:KILLREQUEST``, launches
each back-end as an OS child process (``process_registry.py``), keeps
``RUNNINGNODES`` (``executor.py``), and holds ``SUPERVISOR:SINGLETON`` /
``SUPERVISOR:ALIVE`` so only one Engine per Redis supervises
(``redis_bus.py``). ``cleanup.py`` clears what a previous Engine that died
uncleanly left behind.

Its threads never touch Dear PyGui, and this package never imports it or the
canvas (``tests/test_package_boundaries.py``).
"""

from samdesk_engine.supervisor.executor import (
    ExecutionEngine,
    NodeKillError,
    NodeLaunchError,
)
from samdesk_engine.supervisor.service import Supervisor

__all__ = ["ExecutionEngine", "NodeKillError", "NodeLaunchError", "Supervisor"]
