from lte_pro_access import at_watchdog
from lte_pro_access.at_watchdog import RelayChild


def stat(pid: int, comm: str, ppid: int, starttime: int) -> str:
    return " ".join([str(pid), f"({comm})", "S", str(ppid)] + ["0"] * 17 + [str(starttime)] + ["0"] * 30)


def snapshot(*stats: str, uptime: str = "1000.00 50.00") -> str:
    return "\n".join([*(f"stat {s}" for s in stats), f"uptime {uptime}"]) + "\n"


def test_returns_children_of_the_listener_over_the_threshold():
    out = snapshot(stat(10, "socat", 1, 1000), stat(11, "socat", 10, 70000), stat(12, "socat", 10, 99000))
    assert at_watchdog.stuck_children(out, 180) == [RelayChild(pid=11, ppid=10, starttime=70000, age_seconds=300.0)]


def test_a_child_exactly_at_the_threshold_is_kept():
    assert at_watchdog.stuck_children(snapshot(stat(10, "socat", 1, 0), stat(11, "socat", 10, 82000)), 180) == []


def test_ignores_non_socat_processes_and_processes_of_other_parents():
    out = snapshot(
        stat(10, "socat", 1, 0),
        stat(20, "sh", 10, 0),
        stat(21, "socat", 999, 0),
        stat(22, "socat", 20, 0),
    )
    assert at_watchdog.stuck_children(out, 180) == []


def test_never_returns_a_listener_even_when_two_listeners_exist():
    out = snapshot(stat(10, "socat", 1, 0), stat(30, "socat", 1, 0), stat(31, "socat", 30, 0))
    assert [c.pid for c in at_watchdog.stuck_children(out, 180)] == [31]


def test_parses_a_comm_with_spaces_and_parentheses():
    out = snapshot(stat(10, "socat", 1, 0), stat(11, "so cat)", 10, 0), stat(12, "socat", 10, 0))
    assert [c.pid for c in at_watchdog.stuck_children(out, 180)] == [12]


def test_returns_nothing_without_a_readable_uptime():
    out = snapshot(stat(10, "socat", 1, 0), stat(11, "socat", 10, 0), uptime="")
    assert at_watchdog.stuck_children(out, 180) == []


def test_skips_malformed_stat_lines():
    out = "stat garbage\nstat 11 (socat) S\n" + snapshot(stat(10, "socat", 1, 0), stat(12, "socat", 10, 0))
    assert [c.pid for c in at_watchdog.stuck_children(out, 180)] == [12]


def test_parse_inspect():
    assert at_watchdog.parse_inspect("matched\nsyscall 4003 0x5 0x1\n") == (True, "4003 0x5 0x1")
    assert at_watchdog.parse_inspect("matched\nsyscall \n") == (True, "unavailable")
    assert at_watchdog.parse_inspect("") == (False, "")


def test_inspect_and_kill_commands_recheck_parent_and_start_time():
    child = RelayChild(pid=11, ppid=10, starttime=70000, age_seconds=300.0)
    for cmd in (at_watchdog.inspect_cmd(child), at_watchdog.kill_cmd(child)):
        assert cmd.startswith('set -- $(cat /proc/11/stat 2>/dev/null); [ "$4" = "10" ] && [ "${22}" = "70000" ] && ')
    assert at_watchdog.kill_cmd(child).endswith("kill 11 && echo killed")
    assert at_watchdog.was_killed("killed\n")
    assert not at_watchdog.was_killed("")
