"""Stop a user-level Klipper process that holds a serial flash device.

Flash plans run this as the stopping_klipper step on hosts where no Klipper
systemd SERVICE is active but a klippy.py process still holds the target
serial port (manual installs, user-scoped units, dev hosts). Without it,
flashtool fails on "Serial device ... in use" and the plan has no service
left to stop.

Usage: ``python3 stop_klipper_port_holder.py <device> [--wait-seconds N]
[--proc-root PATH]`` — exit 0 when the port is (or already was) free, 1 when
a non-Klipper process holds it or the Klipper holder refuses to release it.

Stdlib-only and import-free by contract: the plan launches it by absolute
path through the job runner's hermetic env, so it must work standalone with
the backend NOT on sys.path.

Trust model: the /proc fd scan only sees same-user processes — a Klipper
running under a systemd service (different user) is invisible here and is
the systemctl stop path's job. Non-Klipper holders are never touched.
"""
from __future__ import annotations

import os
import signal
import sys
import time
from pathlib import Path

_KLIPPY_BASENAME = "klippy.py"
_DEFAULT_WAIT_SECONDS = 15.0
_POLL_INTERVAL_SECONDS = 0.25
_DELETED_SUFFIX = " (deleted)"


def resolve_device_path(device: str) -> str:
    return os.path.realpath(device)


def is_serial_device_path(device: str) -> bool:
    """True when the device resolves to a /dev/tty* port.

    CAN ids (can0:uuid), USB VID:PID strings, and device paths that do not
    exist on this host all resolve away from /dev/tty and stay out of the
    fd-scan path."""
    return resolve_device_path(device).startswith("/dev/tty")


def _read_cmdline(pid_dir: str) -> list[str]:
    try:
        with open(os.path.join(pid_dir, "cmdline"), "rb") as handle:
            raw = handle.read()
    except OSError:
        return []
    return [token.decode("utf-8", "replace") for token in raw.split(b"\0") if token]


def _holds_device(pid_dir: str, resolved_device: str) -> bool:
    fd_dir = os.path.join(pid_dir, "fd")
    try:
        fds = os.listdir(fd_dir)
    except OSError:
        # Exited between listdir(/proc) and here, or another user's process:
        # invisible by design — permission errors are not an error state.
        return False
    for fd in fds:
        try:
            target = os.readlink(os.path.join(fd_dir, fd))
        except OSError:
            continue
        if target.endswith(_DELETED_SUFFIX):
            target = target[: -len(_DELETED_SUFFIX)]
        try:
            if os.path.realpath(target) == resolved_device:
                return True
        except OSError:
            continue
    return False


def scan_port_holders(device: str, proc_root: str = "/proc") -> list[dict]:
    """Processes holding `device`: [{pid, cmdline, is_klipper}], pid-sorted.

    Same-user processes only (fd links of other users are unreadable). The
    scanning process itself is excluded so an incidental fd can never
    self-target."""
    resolved = resolve_device_path(device)
    holders: list[dict] = []
    own_pid = os.getpid()
    try:
        entries = os.listdir(proc_root)
    except OSError:
        return []
    for entry in entries:
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == own_pid:
            continue
        pid_dir = os.path.join(proc_root, entry)
        if not _holds_device(pid_dir, resolved):
            continue
        argv = _read_cmdline(pid_dir)
        holders.append({
            "pid": pid,
            "cmdline": " ".join(argv) or f"PID {pid}",
            "is_klipper": any(Path(token).name == _KLIPPY_BASENAME for token in argv),
        })
    holders.sort(key=lambda row: row["pid"])
    return holders


def stop_klipper_port_holder(
    device: str,
    proc_root: str = "/proc",
    wait_seconds: float = _DEFAULT_WAIT_SECONDS,
) -> tuple[bool, list[str]]:
    """SIGTERM every Klipper process holding `device`; wait for the port.

    Returns (ok, log_lines). Fresh discovery at run time (not a planned
    PID) keeps the step idempotent and immune to PID reuse; a supervisor
    that restarts Klipper immediately shows up as "still held" instead of a
    silent re-grab by the next command."""
    holders = scan_port_holders(device, proc_root=proc_root)
    if not holders:
        return True, [f"No process holds {device} — nothing to stop."]
    others = [row for row in holders if not row["is_klipper"]]
    if others:
        names = ", ".join(f"PID {row['pid']} ({row['cmdline']})" for row in others)
        return False, [
            f"{device} is held by {names}, which is not Klipper — stop that process before flashing."
        ]
    log: list[str] = []
    for row in holders:
        try:
            os.kill(row["pid"], signal.SIGTERM)
            log.append(f"Sent SIGTERM to Klipper process PID {row['pid']} ({row['cmdline']}).")
        except ProcessLookupError:
            log.append(f"Klipper process PID {row['pid']} had already exited.")
    deadline = time.monotonic() + max(0.0, wait_seconds)
    remaining = holders
    while time.monotonic() < deadline:
        remaining = scan_port_holders(device, proc_root=proc_root)
        if not remaining:
            log.append(f"{device} is free.")
            return True, log
        time.sleep(_POLL_INTERVAL_SECONDS)
    names = ", ".join(f"PID {row['pid']}" for row in remaining)
    log.append(
        f"{device} is still held after {wait_seconds:.0f}s by {names} — Klipper may be "
        "supervised (Restart= policy); stop its supervisor before flashing."
    )
    return False, log


def main(argv: list[str]) -> int:
    device: str | None = None
    wait_seconds = _DEFAULT_WAIT_SECONDS
    proc_root = "/proc"
    index = 0
    while index < len(argv):
        token = argv[index]
        if token == "--wait-seconds":
            index += 1
            if index >= len(argv):
                print("missing value for --wait-seconds", file=sys.stderr)
                return 2
            try:
                wait_seconds = float(argv[index])
            except ValueError:
                print(f"invalid --wait-seconds value: {argv[index]}", file=sys.stderr)
                return 2
        elif token == "--proc-root":
            index += 1
            if index >= len(argv):
                print("missing value for --proc-root", file=sys.stderr)
                return 2
            proc_root = argv[index]
        elif device is None:
            device = token
        else:
            print(f"unexpected argument: {token}", file=sys.stderr)
            return 2
        index += 1
    if device is None:
        print("usage: stop_klipper_port_holder.py <serial-device> [--wait-seconds N] [--proc-root PATH]",
              file=sys.stderr)
        return 2
    ok, lines = stop_klipper_port_holder(device, proc_root=proc_root, wait_seconds=wait_seconds)
    for line in lines:
        print(line)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
