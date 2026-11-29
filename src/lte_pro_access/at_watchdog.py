"""Finds and kills AT relay children that have run for too long.

A relay child normally lives for one client session (seconds). One that is still alive after
`AtRelayConfig.max_child_seconds` is assumed stuck (for example blocked in a tty read or write that will never
complete, which socat's -T cannot interrupt), and with max-children=1 it blocks every later client, so it is killed.

Everything here runs on the device through BusyBox `sh`, `cat`, `tr`, `head` and `kill` only.
"""

from dataclasses import dataclass

from lte_pro_access.config import AtRelayConfig

# /proc/<pid>/stat reports starttime in clock ticks of USER_HZ, which the kernel fixes at 100 for user space on MIPS
# (and every other architecture this device family uses), independent of the kernel's internal HZ.
USER_HZ = 100

_STAT_PREFIX = "stat "
_UPTIME_PREFIX = "uptime "
_SYSCALL_PREFIX = "syscall "
_MATCHED = "matched"
_KILLED = "killed"


@dataclass(frozen=True)
class RelayChild:
    pid: int
    ppid: int
    starttime: int
    age_seconds: float


def snapshot_cmd(at_relay: AtRelayConfig) -> str:
    """Prints `stat <...>` for every process whose command line holds the AT relay's listen address, then
    `uptime <...>`. The port is quoted in the pattern so the shell running this command does not match itself."""
    return (
        "for d in /proc/[0-9]*; do "
        f"case \"$(tr '\\000' ' ' < $d/cmdline 2>/dev/null)\" in "
        f'*TCP-LISTEN:"{at_relay.port}",*) echo "{_STAT_PREFIX}$(cat $d/stat 2>/dev/null)";; '
        "esac; done; "
        f'echo "{_UPTIME_PREFIX}$(cat /proc/uptime)"'
    )


def _parse_stat(text: str) -> tuple[int, str, int, int] | None:
    """(pid, comm, ppid, starttime) from a /proc/<pid>/stat line, or None when it is malformed."""
    head, sep, tail = text.rpartition(")")
    pid_text, open_paren, comm = head.partition(" (")
    rest = tail.split()
    if not sep or not open_paren or len(rest) < 20:
        return None
    try:
        return int(pid_text), comm, int(rest[1]), int(rest[19])
    except ValueError:
        return None


def stuck_children(snapshot_output: str, max_child_seconds: int) -> list[RelayChild]:
    """Children of the AT relay listener older than `max_child_seconds`, from `snapshot_cmd` output.

    The listener is the matching socat process whose parent is not itself a matching socat process; its children are
    the matching processes whose parent is the listener. The listener is never returned, and neither is a process of
    any other relay (its command line does not hold this relay's listen address).
    """
    uptime: float | None = None
    procs: dict[int, tuple[int, int]] = {}
    for line in snapshot_output.splitlines():
        if line.startswith(_UPTIME_PREFIX):
            try:
                uptime = float(line[len(_UPTIME_PREFIX) :].split()[0])
            except (IndexError, ValueError):
                uptime = None
        elif line.startswith(_STAT_PREFIX):
            parsed = _parse_stat(line[len(_STAT_PREFIX) :])
            if parsed is not None and parsed[1] == "socat":
                pid, _, ppid, starttime = parsed
                procs[pid] = (ppid, starttime)
    if uptime is None:
        return []
    listeners = {pid for pid, (ppid, _) in procs.items() if ppid not in procs}
    children = []
    for pid, (ppid, starttime) in sorted(procs.items()):
        if ppid in listeners and pid not in listeners:
            age = uptime - starttime / USER_HZ
            if age > max_child_seconds:
                children.append(RelayChild(pid=pid, ppid=ppid, starttime=starttime, age_seconds=age))
    return children


def _same_process(child: RelayChild) -> str:
    """A shell test that holds only while `child.pid` is still the same process (same parent and start time), so a
    reused pid is never touched."""
    return (
        f"set -- $(cat /proc/{child.pid}/stat 2>/dev/null); "
        f'[ "$4" = "{child.ppid}" ] && [ "${{22}}" = "{child.starttime}" ]'
    )


def inspect_cmd(child: RelayChild) -> str:
    """Prints `matched` and `syscall <first line of /proc/<pid>/syscall>` while the child is still the same process."""
    return (
        f"{_same_process(child)} && "
        f'echo {_MATCHED} && echo "{_SYSCALL_PREFIX}$(head -n 1 /proc/{child.pid}/syscall 2>/dev/null)"'
    )


def kill_cmd(child: RelayChild) -> str:
    """Sends SIGTERM to the child and prints `killed`, only while it is still the same process."""
    return f"{_same_process(child)} && kill {child.pid} && echo {_KILLED}"


def parse_inspect(output: str) -> tuple[bool, str]:
    """(still the same process, first line of its /proc/<pid>/syscall or "unavailable") from `inspect_cmd` output."""
    lines = output.splitlines()
    if _MATCHED not in lines:
        return False, ""
    for line in lines:
        if line.startswith(_SYSCALL_PREFIX):
            return True, line[len(_SYSCALL_PREFIX) :].strip() or "unavailable"
    return True, "unavailable"


def was_killed(output: str) -> bool:
    return _KILLED in output.splitlines()
