"""User-level Klipper stop: scan/stop module, plan-time detection helpers,
and the stop-command classifier that routes the new command shape through
the wizard's stopping_klipper row and the pre-stop print recheck.

The /proc-dependent legs are Linux-only (the stop mechanism is Linux-native,
matching the repo's warn-and-degrade off-host posture).
"""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import services.stop_klipper_port_holder as port_stop  # noqa: E402
import services.native_services as native_services  # noqa: E402
import services.klipper_rpc as klipper_rpc  # noqa: E402
import services.flash_targets as flash_targets  # noqa: E402
from services.flash_targets import _wizard_step_for_command  # noqa: E402
# LF-B4: _is_klipper_stop_command moved to services.device_scan
from services.device_scan import _is_klipper_stop_command  # noqa: E402

BACKEND = Path(__file__).resolve().parents[1] / 'backend'
SCRIPT_PATH = BACKEND / 'services' / 'stop_klipper_port_holder.py'

_LINUX_ONLY = pytest.mark.skipif(not sys.platform.startswith('linux'), reason='/proc scan is Linux-only')

# A stand-in klippy: opens the device file (holds the fd) and idles, like a
# klippy.py holding a serial port between connections.
_KLIPPY_HOLDER_SOURCE = "import sys, time\nfh = open(sys.argv[1], 'rb')\ntime.sleep(120)\n"


def _fake_proc(tmp_path, holders):
    """Build a /proc stand-in. holders: [(pid, argv_tokens, holds_device)].

    Returns (proc_root, device_path); holders that "hold" the device get an
    fd symlink pointing at the device file.
    """
    proc = tmp_path / 'proc'
    device = tmp_path / 'ttyACM0'
    device.write_bytes(b'')
    for pid, argv, holds in holders:
        pid_dir = proc / str(pid)
        (pid_dir / 'fd').mkdir(parents=True)
        (pid_dir / 'cmdline').write_bytes(b'\0'.join(token.encode() for token in argv) + b'\0')
        if holds:
            (pid_dir / 'fd' / '3').symlink_to(device)
    return proc, device


def _spawn_holder(tmp_path, source=None, argv_source=None):
    """Spawn a REAL same-user process holding tmp_path's device file; returns Popen."""
    device = tmp_path / 'ttyACM0'
    device.write_bytes(b'')
    script = tmp_path / (argv_source or 'klippy.py')
    script.write_text(source or _KLIPPY_HOLDER_SOURCE, encoding='utf-8')
    process = subprocess.Popen([sys.executable, str(script), str(device)])
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if port_stop.scan_port_holders(str(device)):
            return process, device
        time.sleep(0.05)
    process.kill()
    raise AssertionError('spawned holder never appeared in the /proc scan')


# ── scan_port_holders ────────────────────────────────────────────

@_LINUX_ONLY
def test_scan_finds_klipper_holder_with_pid_and_cmdline(tmp_path):
    proc, device = _fake_proc(tmp_path, [
        (4001, ['/home/u/klippy-env/bin/python', '/home/u/klipper/klippy/klippy.py', 'printer.cfg'], True),
        (4002, ['/usr/bin/python3', '/home/u/other.py'], False),
    ])

    holders = port_stop.scan_port_holders(str(device), proc_root=str(proc))

    assert [row['pid'] for row in holders] == [4001]
    assert holders[0]['is_klipper'] is True
    assert 'klippy.py' in holders[0]['cmdline']


@_LINUX_ONLY
def test_scan_flags_non_klipper_holder(tmp_path):
    proc, device = _fake_proc(tmp_path, [
        (4101, ['/usr/bin/picocom', '/dev/ttyACM0'], True),
    ])

    holders = port_stop.scan_port_holders(str(device), proc_root=str(proc))

    assert len(holders) == 1
    assert holders[0]['is_klipper'] is False
    assert 'picocom' in holders[0]['cmdline']


@_LINUX_ONLY
def test_scan_survives_unreadable_pid_directories(tmp_path):
    proc, device = _fake_proc(tmp_path, [(4201, ['/usr/bin/whatever'], False)])
    # A pid dir with no readable fd dir (exited race / other user) is skipped.
    (proc / '4202').mkdir()
    (proc / '4202' / 'cmdline').write_bytes(b'\0')

    assert port_stop.scan_port_holders(str(device), proc_root=str(proc)) == []


@_LINUX_ONLY
def test_scan_missing_proc_root_is_empty():
    assert port_stop.scan_port_holders('/dev/null', proc_root='/nonexistent-proc') == []


@_LINUX_ONLY
def test_is_serial_device_path_gate(tmp_path):
    assert port_stop.is_serial_device_path('can0:cafe00000000') is False
    assert port_stop.is_serial_device_path('2e8a:0003') is False
    assert port_stop.is_serial_device_path('/dev/serial/by-id/usb-Klipper_absent-if00') is False
    tty = tmp_path / 'ttyACM0'
    tty.write_bytes(b'')
    assert port_stop.is_serial_device_path(str(tty)) is False  # a tmp file is not a /dev/tty path


@_LINUX_ONLY
def test_is_serial_device_path_accepts_real_tty_paths():
    assert port_stop.is_serial_device_path('/dev/ttyACM0') is True
    assert port_stop.is_serial_device_path('/dev/ttyUSB1') is True


# ── stop_klipper_port_holder (decision + real kill) ──────────────

@_LINUX_ONLY
def test_stop_without_holder_succeeds_noisily(tmp_path):
    proc, device = _fake_proc(tmp_path, [])

    ok, lines = port_stop.stop_klipper_port_holder(str(device), proc_root=str(proc))

    assert ok is True
    assert 'nothing to stop' in ' '.join(lines).lower()


@_LINUX_ONLY
def test_stop_refuses_non_klipper_holder_and_names_it(tmp_path):
    proc, device = _fake_proc(tmp_path, [(4301, ['/usr/bin/picocom', '/dev/ttyACM0'], True)])

    ok, lines = port_stop.stop_klipper_port_holder(str(device), proc_root=str(proc))

    assert ok is False
    assert '4301' in ' '.join(lines) and 'picocom' in ' '.join(lines)


@_LINUX_ONLY
def test_stop_terminates_real_klipper_holder_and_waits_for_free(tmp_path):
    process, device = _spawn_holder(tmp_path)
    try:
        ok, lines = port_stop.stop_klipper_port_holder(str(device), wait_seconds=10.0)
        assert ok is True, lines
        assert process.wait(timeout=5) is not None  # reaped (rc -15 = the SIGTERM we sent)
        assert port_stop.scan_port_holders(str(device)) == []
    finally:
        if process.poll() is None:
            process.kill()


@_LINUX_ONLY
def test_stop_script_cli_end_to_end(tmp_path):
    script = tmp_path / 'klippy.py'
    script.write_text(_KLIPPY_HOLDER_SOURCE, encoding='utf-8')
    device = tmp_path / 'ttyACM0'
    device.write_bytes(b'')
    holder = subprocess.Popen([sys.executable, str(script), str(device)])
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not port_stop.scan_port_holders(str(device)):
            time.sleep(0.05)
        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), str(device), '--wait-seconds', '10'],
            capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert 'free' in result.stdout.lower()
        assert holder.wait(timeout=5) is not None  # reaped (rc -15 = the SIGTERM we sent)
    finally:
        if holder.poll() is None:
            holder.kill()


# ── native_services plan-time helpers ────────────────────────────

@_LINUX_ONLY
def test_holder_report_shape(monkeypatch, tmp_path):
    monkeypatch.setattr(port_stop, 'is_serial_device_path', lambda device: True)
    monkeypatch.setattr(port_stop, 'scan_port_holders', lambda device, proc_root='/proc': [
        {'pid': 1, 'cmdline': 'python klippy.py', 'is_klipper': True},
        {'pid': 2, 'cmdline': 'picocom', 'is_klipper': False},
    ])

    report = klipper_rpc.klipper_port_holder_report('/dev/ttyACM0')

    assert [row['pid'] for row in report['klipper']] == [1]
    assert [row['pid'] for row in report['other']] == [2]


@_LINUX_ONLY
def test_holder_report_none_for_non_serial_device(monkeypatch):
    monkeypatch.setattr(port_stop, 'is_serial_device_path', lambda device: False)

    assert klipper_rpc.klipper_port_holder_report('can0:cafe00000000') is None


@_LINUX_ONLY
def test_port_stop_command_shape_and_script_exists():
    command = klipper_rpc.klipper_port_stop_command('/dev/serial/by-id/usb-Klipper_x-if00')

    assert command == ['python3', str(SCRIPT_PATH), '/dev/serial/by-id/usb-Klipper_x-if00']
    assert SCRIPT_PATH.exists()
    assert Path(klipper_rpc._STOP_PORT_HOLDER_SCRIPT).name == flash_targets._STOP_PORT_HOLDER_SCRIPT_NAME


# ── classifier + wizard routing ──────────────────────────────────

@_LINUX_ONLY
def test_script_command_is_a_klipper_stop_command():
    command = ['python3', '/opt/kwc/backend/services/stop_klipper_port_holder.py', '/dev/ttyACM0']

    assert _is_klipper_stop_command(command) is True
    assert _wizard_step_for_command(command) == 'stopping_klipper'


def test_systemctl_stop_still_classified_and_make_flash_is_not():
    assert _is_klipper_stop_command(['sudo', '-n', 'systemctl', 'stop', 'klipper']) is True
    assert _is_klipper_stop_command(['systemctl', 'stop', 'klipper.service']) is True
    assert _is_klipper_stop_command(['make', 'flash', 'NOSUDO=1']) is False
    assert _is_klipper_stop_command(['python3', '/x/flashtool.py', '-f', 'out/klipper.bin']) is False

# ── main() CLI in-process (pytest-cov does not measure subprocesses) ──

def test_main_missing_wait_seconds_value_exits_2(capsys):
    assert port_stop.main(['--wait-seconds']) == 2
    assert 'missing value for --wait-seconds' in capsys.readouterr().err


def test_main_invalid_wait_seconds_exits_2(capsys):
    assert port_stop.main(['/dev/ttyACM0', '--wait-seconds', 'nope']) == 2
    assert 'invalid --wait-seconds value: nope' in capsys.readouterr().err


def test_main_missing_proc_root_value_exits_2(capsys):
    assert port_stop.main(['--proc-root']) == 2
    assert 'missing value for --proc-root' in capsys.readouterr().err


def test_main_unexpected_argument_exits_2(capsys):
    assert port_stop.main(['/dev/ttyACM0', '/dev/ttyUSB0']) == 2
    assert 'unexpected argument: /dev/ttyUSB0' in capsys.readouterr().err


def test_main_without_device_prints_usage_exits_2(capsys):
    assert port_stop.main([]) == 2
    assert 'usage: stop_klipper_port_holder.py' in capsys.readouterr().err


def test_main_forwards_options_and_returns_stop_status(monkeypatch, capsys):
    calls = []
    def fake_stop(device, proc_root='/proc', wait_seconds=15.0):
        calls.append((device, proc_root, wait_seconds))
        return False, ['/dev/ttyACM0 is still held.']

    monkeypatch.setattr(port_stop, 'stop_klipper_port_holder', fake_stop)
    rc = port_stop.main(['/dev/ttyACM0', '--wait-seconds', '2', '--proc-root', '/fake/proc'])
    assert rc == 1
    assert calls == [('/dev/ttyACM0', '/fake/proc', 2.0)]
    assert '/dev/ttyACM0 is still held.' in capsys.readouterr().out

    monkeypatch.setattr(port_stop, 'stop_klipper_port_holder', lambda *a, **k: (True, ['free']))
    assert port_stop.main(['/dev/ttyACM0']) == 0
    assert 'free' in capsys.readouterr().out


# ── stop_klipper_port_holder branches ────────────────────────────

@_LINUX_ONLY
def test_stop_handles_process_already_exited_and_frees(monkeypatch, tmp_path):
    proc, device = _fake_proc(tmp_path, [])
    holder = {'pid': 9001, 'cmdline': 'python klippy.py', 'is_klipper': True}
    scans = iter([[holder], []])

    monkeypatch.setattr(port_stop, 'scan_port_holders', lambda device, proc_root='/proc': next(scans))
    def gone(pid, sig):
        raise ProcessLookupError
    monkeypatch.setattr(port_stop.os, 'kill', gone)
    ticks = iter([0.0, 0.5])
    monkeypatch.setattr(port_stop.time, 'monotonic', lambda: next(ticks))

    ok, lines = port_stop.stop_klipper_port_holder(str(device), proc_root=str(proc), wait_seconds=1.0)

    assert ok is True
    assert any('had already exited' in line for line in lines)
    assert any('is free.' in line for line in lines)


@_LINUX_ONLY
def test_stop_times_out_when_holder_persists(monkeypatch, tmp_path):
    proc, device = _fake_proc(tmp_path, [])
    holder = {'pid': 9002, 'cmdline': 'python klippy.py', 'is_klipper': True}
    killed = []

    monkeypatch.setattr(port_stop, 'scan_port_holders', lambda device, proc_root='/proc': [holder])
    monkeypatch.setattr(port_stop.os, 'kill', lambda pid, sig: killed.append((pid, sig)))
    ticks = iter([0.0, 0.5, 1.0])
    monkeypatch.setattr(port_stop.time, 'monotonic', lambda: next(ticks))
    sleeps = []
    monkeypatch.setattr(port_stop.time, 'sleep', lambda seconds: sleeps.append(seconds))

    ok, lines = port_stop.stop_klipper_port_holder(str(device), proc_root=str(proc), wait_seconds=1.0)

    assert ok is False
    assert killed == [(9002, port_stop.signal.SIGTERM)]
    assert sleeps == [port_stop._POLL_INTERVAL_SECONDS]
    joined = '\n'.join(lines)
    assert 'Sent SIGTERM to Klipper process PID 9002' in joined
    assert 'still held after 1s by PID 9002' in joined
    assert 'supervised' in joined


# ── _read_cmdline / _holds_device edge cases ─────────────────────

def test_read_cmdline_missing_file_is_empty(tmp_path):
    assert port_stop._read_cmdline(str(tmp_path / 'nope')) == []


def test_holds_device_handles_deleted_suffix_and_unreadable_fds(tmp_path):
    device = tmp_path / 'ttyACM0'
    device.write_bytes(b'')
    pid_dir = tmp_path / 'proc' / '5000'
    fd_dir = pid_dir / 'fd'
    fd_dir.mkdir(parents=True)
    # A plain file in fd/ (readlink raises OSError) is skipped.
    (fd_dir / '1').write_text('not a symlink')
    # A symlink to something else is ignored.
    other = tmp_path / 'other'
    other.write_bytes(b'')
    (fd_dir / '2').symlink_to(other)
    # A symlink carrying the kernel's " (deleted)" suffix matches once stripped.
    (fd_dir / '3').symlink_to(f'{device} (deleted)')

    assert port_stop._holds_device(str(pid_dir), os.path.realpath(str(device))) is True
    assert port_stop._holds_device(str(tmp_path / 'proc' / '5001'), os.path.realpath(str(device))) is False


def test_scan_skips_own_pid_and_non_numeric_entries_and_falls_back_to_pid_cmdline(tmp_path):
    proc, device = _fake_proc(tmp_path, [
        (6001, [], True),
        (6002, ['/usr/bin/python3', '/x/klippy.py'], True),
    ])
    # Non-numeric entry is ignored.
    (proc / 'self').mkdir()
    # Our own pid appears to hold the device but must be excluded.
    own = proc / str(os.getpid())
    (own / 'fd').mkdir(parents=True)
    (own / 'cmdline').write_bytes(b'\0python\0')
    (own / 'fd' / '3').symlink_to(device)

    holders = port_stop.scan_port_holders(str(device), proc_root=str(proc))

    assert [row['pid'] for row in holders] == [6001, 6002]
    assert holders[0]['cmdline'] == 'PID 6001'
    assert holders[0]['is_klipper'] is False
    assert holders[1]['is_klipper'] is True

