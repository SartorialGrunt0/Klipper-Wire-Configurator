"""Producer-leg pins for services/native_services.py.

L-1 (PR #55 round 3): every consumer test of the CAN scan stubs
query_canbus_uuids wholesale, so the regex capture and the applications-map
build — the OBSERVATION half of the A-L1 mode honesty — had no pin of their
own. These tests drive the real parse loop with canned canbus_query.py
output.
"""
import json
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import services.native_services as native_services  # noqa: E402
import services.klipper_rpc as klipper_rpc  # noqa: E402
import services.moonraker_status as moonraker_status  # noqa: E402


def test_query_canbus_uuids_captures_observed_applications(monkeypatch):
    output = (
        'Found canbus_uuid=f3cc6f667348, Application: Klipper\n'
        'Found canbus_uuid=a1b2c3d4e5f6, Application: CanBoot\n'
        # Older klipper trees omit the Application field entirely — the
        # capture must record None for it, never a default claim.
        'Found canbus_uuid=111111111111\n'
    )

    def fake_run(command, **kwargs):
        if command and command[0] == 'ip':
            return subprocess.CompletedProcess(command, 0, '', '')
        return subprocess.CompletedProcess(command, 0, output, '')

    monkeypatch.setattr(native_services.subprocess, 'run', fake_run)

    # The script-location probe looks at fixed /home paths; make the
    # canbus_query.py candidate "present" without touching the real FS.
    real_is_file = pathlib.Path.is_file
    monkeypatch.setattr(
        pathlib.Path, 'is_file',
        lambda self: True if 'canbus_query.py' in str(self) else real_is_file(self),
    )

    result = native_services.query_canbus_uuids('can0')

    assert result['error'] is None
    assert result['uuids'] == ['f3cc6f667348', 'a1b2c3d4e5f6', '111111111111']
    assert result['applications'] == {
        'f3cc6f667348': 'Klipper',
        'a1b2c3d4e5f6': 'CanBoot',
        '111111111111': None,  # absent field -> None, never a default claim
    }

# ── _klipper_socket_candidates ─────────────────────────────────────

def test_klipper_socket_candidates_env_dedupe_and_dedupe_pi_user(monkeypatch):
    monkeypatch.delenv('KWC_KLIPPER_SOCKET', raising=False)
    monkeypatch.setattr(klipper_rpc.getpass, 'getuser', lambda: 'pi')
    paths = [str(p) for p in klipper_rpc._klipper_socket_candidates()]
    assert paths == [
        '/tmp/klippy_uds',
        '/home/pi/printer_data/comms/klippy.sock',
    ]

    monkeypatch.setenv('KWC_KLIPPER_SOCKET', '/tmp/klippy_uds')
    monkeypatch.setattr(klipper_rpc.getpass, 'getuser', lambda: 'alice')
    paths = [str(p) for p in klipper_rpc._klipper_socket_candidates()]
    assert paths[0] == '/tmp/klippy_uds'
    assert paths.count('/tmp/klippy_uds') == 1
    assert '/home/alice/printer_data/comms/klippy.sock' in paths


# ── _send_klipper_request over a real AF_UNIX socket ───────────────

@pytest.fixture
def sock_dir():
    """Short AF_UNIX path root (tmp_path exceeds the 108-byte socket limit)."""
    root = tempfile.mkdtemp(dir='/tmp', prefix='kwc-sock-')
    yield Path(root)
    shutil.rmtree(root, ignore_errors=True)


def _start_unix_server(sock_path, responses):
    """Serve canned raw byte payloads per connection; return (server, stop, thread)."""
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(str(sock_path))
    server.listen(4)
    stop = threading.Event()
    queue = list(responses) if isinstance(responses, list) else None

    def serve():
        server.settimeout(0.05)
        while not stop.is_set():
            try:
                conn, _ = server.accept()
            except (socket.timeout, TimeoutError, OSError):
                continue
            with conn:
                conn.settimeout(2.0)
                data = b''
                while b'\x03' not in data:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                payload = (queue.pop(0) if queue else b'') if queue is not None else responses
                if isinstance(payload, (int, float)):
                    time.sleep(payload)
                    payload = b''
                if payload:
                    conn.sendall(payload)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return server, stop, thread


def _frame(obj, split=False):
    raw = json.dumps(obj, separators=(',', ':')).encode('utf-8') + b'\x03'
    if split:
        half = len(raw) // 2
        return [raw[:half], raw[half:]]
    return raw


def test_send_klipper_request_missing_socket_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(
        klipper_rpc, '_klipper_socket_candidates',
        lambda: [tmp_path / 'nope.sock'],
    )
    with pytest.raises(FileNotFoundError, match='Klipper API socket not found'):
        klipper_rpc._send_klipper_request('info')


def test_send_klipper_request_success_with_split_frames_and_ignored_ids(monkeypatch, sock_dir):
    sock_path = sock_dir / 'klippy.sock'
    chunks = _frame({'id': 1, 'result': {'ok': True}}, split=True)
    payload = (
        b'\x03'  # empty frame is skipped
        + _frame({'id': 99, 'result': {'wrong': True}})
        + chunks[0]
        + chunks[1]
    )
    server, stop, thread = _start_unix_server(sock_path, [payload])
    monkeypatch.setattr(
        klipper_rpc, '_klipper_socket_candidates', lambda: [sock_path],
    )

    try:
        result = klipper_rpc._send_klipper_request('objects/query', {'x': 1}, timeout=2.0)
    finally:
        stop.set()
        server.close()
        thread.join(timeout=2)

    assert result == {'socket_path': str(sock_path), 'result': {'ok': True}}


def test_send_klipper_request_error_dict_and_plain_error(monkeypatch, sock_dir):
    sock_path = sock_dir / 'klippy.sock'
    server, stop, thread = _start_unix_server(
        sock_path, [_frame({'id': 1, 'error': {'message': 'boom'}})],
    )
    monkeypatch.setattr(klipper_rpc, '_klipper_socket_candidates', lambda: [sock_path])
    try:
        with pytest.raises(RuntimeError, match='Klipper API error: boom'):
            klipper_rpc._send_klipper_request('info', timeout=2.0)
    finally:
        stop.set()
        server.close()
        thread.join(timeout=2)

    sock_path.unlink()
    server2, stop2, thread2 = _start_unix_server(
        sock_path, [_frame({'id': 1, 'error': 'plain failure'})],
    )
    try:
        with pytest.raises(RuntimeError, match='Klipper API error: plain failure'):
            klipper_rpc._send_klipper_request('info', timeout=2.0)
    finally:
        stop2.set()
        server2.close()
        thread2.join(timeout=2)


def test_send_klipper_request_falls_back_to_next_candidate(monkeypatch, sock_dir):
    bad_path = sock_dir / 'bad.sock'
    good_path = sock_dir / 'good.sock'
    bad_server, bad_stop, bad_thread = _start_unix_server(bad_path, b'not-json\x03')
    good_server, good_stop, good_thread = _start_unix_server(
        good_path, [_frame({'id': 1, 'result': {'from': 'good'}})],
    )
    monkeypatch.setattr(
        klipper_rpc, '_klipper_socket_candidates', lambda: [bad_path, good_path],
    )
    try:
        result = klipper_rpc._send_klipper_request('info', timeout=2.0)
    finally:
        bad_stop.set()
        bad_server.close()
        bad_thread.join(timeout=2)
        good_stop.set()
        good_server.close()
        good_thread.join(timeout=2)

    assert result == {'socket_path': str(good_path), 'result': {'from': 'good'}}


def test_send_klipper_request_timeout_and_wrong_id_only(monkeypatch, sock_dir):
    slow_path = sock_dir / 'slow.sock'
    server, stop, thread = _start_unix_server(slow_path, 0.4)  # sleeps past client timeout
    monkeypatch.setattr(klipper_rpc, '_klipper_socket_candidates', lambda: [slow_path])
    try:
        with pytest.raises(RuntimeError, match='Unable to communicate with Klipper API'):
            klipper_rpc._send_klipper_request('info', timeout=0.05)
    finally:
        stop.set()
        server.close()
        thread.join(timeout=2)

    wrong_path = sock_dir / 'wrong.sock'
    server2, stop2, thread2 = _start_unix_server(
        wrong_path, [_frame({'id': 7, 'result': {}})],
    )
    monkeypatch.setattr(klipper_rpc, '_klipper_socket_candidates', lambda: [wrong_path])
    try:
        with pytest.raises(RuntimeError, match='Unable to communicate with Klipper API'):
            klipper_rpc._send_klipper_request('info', timeout=1.0)
    finally:
        stop2.set()
        server2.close()
        thread2.join(timeout=2)


# ── query_klipper_status ───────────────────────────────────────────

def test_query_klipper_status_ready_skips_log_and_merges_print_state(monkeypatch):
    monkeypatch.setattr(
        klipper_rpc, '_send_klipper_request',
        lambda method, params=None, timeout=10.0: {
            'socket_path': '/tmp/klippy.sock',
            'result': {'status': {'webhooks': {'state': 'ready', 'state_message': 'ok'}}},
        },
    )
    calls = []
    monkeypatch.setattr(
        native_services, '_get_recent_klippy_errors',
        lambda *a, **k: calls.append('errors') or ([], None),
    )
    monkeypatch.setattr(
        moonraker_status, '_query_moonraker_print_status',
        lambda: {'is_printing': True, 'print_state': 'printing', 'print_filename': 'a.gcode'},
    )

    payload = native_services.query_klipper_status()

    assert calls == []
    assert payload['state'] == 'ready'
    assert payload['recent_errors'] == []
    assert payload['log_path'] is None
    assert payload['is_printing'] is True
    assert payload['print_state'] == 'printing'
    assert payload['print_filename'] == 'a.gcode'


@pytest.mark.parametrize('result,expected_state,expected_message', [
    ({'status': {'webhooks': {'state': 'shutdown', 'state_message': 'ADC out of range'}}},
     'shutdown', 'ADC out of range'),
    ({'status': {}}, 'unknown', ''),
    ({'status': {'webhooks': 'not-a-dict'}}, 'unknown', ''),
    ({'status': 'not-a-dict'}, 'unknown', ''),
    ({}, 'unknown', ''),
])
def test_query_klipper_status_non_ready_variants_fetch_recent_errors(
    monkeypatch, result, expected_state, expected_message,
):
    monkeypatch.setattr(
        klipper_rpc, '_send_klipper_request',
        lambda method, params=None, timeout=10.0: {'socket_path': '/s', 'result': result},
    )
    monkeypatch.setattr(
        native_services, '_get_recent_klippy_errors',
        lambda *a, **k: (['Error loading config'], '/tmp/klippy.log'),
    )
    monkeypatch.setattr(
        moonraker_status, '_query_moonraker_print_status',
        lambda: {'is_printing': False, 'print_state': None, 'print_filename': None},
    )

    payload = native_services.query_klipper_status()

    assert payload['state'] == expected_state
    assert payload['state_message'] == expected_message
    assert payload['recent_errors'] == ['Error loading config']
    assert payload['log_path'] == '/tmp/klippy.log'


# ── _query_moonraker_klippy_state ──────────────────────────────────

class _FakeResponse:
    def __init__(self, json_data=None, raise_exc=None):
        self._json = json_data
        self._raise = raise_exc

    def raise_for_status(self):
        if self._raise:
            raise self._raise

    def json(self):
        if isinstance(self._json, Exception):
            raise self._json
        return self._json


def _patch_moonraker_http(monkeypatch, responses, seen):
    """Install a fake httpx.Client that hands out `responses` in order."""
    queue = list(responses)

    class FakeClient:
        def __init__(self, timeout=None):
            self.timeout = timeout

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def get(self, url, headers=None):
            seen.append((url, headers))
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    monkeypatch.setattr(moonraker_status.httpx, 'Client', FakeClient)


def test_query_moonraker_klippy_state_success_headers_and_fallbacks(monkeypatch):
    seen = []
    monkeypatch.setattr(moonraker_status, '_moonraker_base_urls', lambda: ['http://a', 'http://b'])
    monkeypatch.setattr(moonraker_status, '_moonraker_api_key', lambda: 'secret')
    responses = [
        _FakeResponse(raise_exc=moonraker_status.httpx.ConnectError('refused')),
        _FakeResponse({'result': {'state': ' Ready '}}),
    ]
    _patch_moonraker_http(monkeypatch, responses, seen)

    assert moonraker_status._query_moonraker_klippy_state() == 'ready'
    assert seen == [
        ('http://a/printer/info', {'X-Api-Key': 'secret'}),
        ('http://b/printer/info', {'X-Api-Key': 'secret'}),
    ]

    # No API key -> no auth header
    seen.clear()
    monkeypatch.setattr(moonraker_status, '_moonraker_api_key', lambda: '')
    _patch_moonraker_http(
        monkeypatch, [_FakeResponse({'result': {'state': 'startup'}})], seen,
    )
    assert moonraker_status._query_moonraker_klippy_state() == 'startup'
    assert seen == [('http://a/printer/info', None)]


def test_query_moonraker_klippy_state_unknown_variants(monkeypatch):
    seen = []
    monkeypatch.setattr(moonraker_status, '_moonraker_base_urls', lambda: ['http://a'])
    monkeypatch.setattr(moonraker_status, '_moonraker_api_key', lambda: '')

    # ValueError from json() and AttributeError from {'result': None} -> None
    _patch_moonraker_http(monkeypatch, [
        _FakeResponse(ValueError('bad json')),
        _FakeResponse({'result': None}),
        _FakeResponse({'result': {'state': 123}}),
        _FakeResponse({'result': {'state': '   '}}),
    ], seen)
    monkeypatch.setattr(
        moonraker_status, '_moonraker_base_urls',
        lambda: ['http://1', 'http://2', 'http://3', 'http://4'],
    )
    assert moonraker_status._query_moonraker_klippy_state() is None


# ── _extract_recent_klippy_errors ──────────────────────────────────

def test_extract_recent_klippy_errors_patterns_dedupe_and_limit():
    log = '\n'.join([
        'first line ok',
        'Error loading config: unknown option "rotation_distance"',
        'noise',
        'Error loading config: unknown option "rotation_distance"',  # duplicate
        'Traceback (most recent call last):',
        '   ',
        'MCU shutdown: Timer too close',
        'Unknown command "M999"',
        'unable to open serial port',
        'Config error in section [stepper_x]',
        'Warning: nothing interesting',
    ])
    errors = native_services._extract_recent_klippy_errors(log)
    assert errors == [
        'Error loading config: unknown option "rotation_distance"',
        'Traceback (most recent call last):',
        'MCU shutdown: Timer too close',
        'Unknown command "M999"',
        'unable to open serial port',
        'Config error in section [stepper_x]',
    ]

    newest_two = native_services._extract_recent_klippy_errors(log, max_entries=2)
    assert newest_two == [
        'unable to open serial port',
        'Config error in section [stepper_x]',
    ]
    assert native_services._extract_recent_klippy_errors('all good\n') == []


# ── list_can_interfaces ────────────────────────────────────────────

def test_list_can_interfaces_enumerates_types_states_and_bitrates(monkeypatch, tmp_path):
    net_dir = tmp_path / 'net'

    def make_iface(name, type_text=None, operstate=None):
        d = net_dir / name
        d.mkdir(parents=True)
        if type_text is not None:
            (d / 'type').write_text(type_text + '\n', encoding='utf-8')
        if operstate is not None:
            (d / 'operstate').write_text(operstate + '\n', encoding='utf-8')
        return d

    make_iface('can0', '280', 'up')
    make_iface('can1', '280')  # no operstate file, subprocess times out
    make_iface('can2', '280', 'down')
    make_iface('can3', '280', 'up')
    make_iface('eth0', '1', 'up')
    make_iface('broken')  # missing type file -> OSError skipped

    real_path = pathlib.Path
    monkeypatch.setattr(
        native_services, 'Path',
        lambda value='/', *a, **k: net_dir if str(value) == '/sys/class/net' else real_path(value, *a, **k),
    )

    ip_outputs = {
        'can0': '5: can0: <NOARP,UP,LOWER_UP> mtu 16\n    bitrate 1000000 sample-point 0.875\n',
        'can1': None,  # raises timeout
        'can2': '7: can2: <NOARP> mtu 16\n    bitrate nope\n',
        'can3': '9: can3: <NOARP> mtu 16\n    bitrate\n',
    }

    def fake_run(cmd, **kwargs):
        iface = cmd[-1]
        out = ip_outputs.get(iface)
        if out is None:
            raise subprocess.TimeoutExpired(cmd, 5)
        return subprocess.CompletedProcess(cmd, 0, out, '')

    monkeypatch.setattr(native_services.subprocess, 'run', fake_run)

    assert native_services.list_can_interfaces() == [
        {'name': 'can0', 'state': 'up', 'bitrate': 1000000},
        {'name': 'can1', 'state': 'unknown', 'bitrate': None},
        {'name': 'can2', 'state': 'down', 'bitrate': None},
        {'name': 'can3', 'state': 'up', 'bitrate': None},
    ]


def test_list_can_interfaces_without_sysfs_returns_empty(monkeypatch, tmp_path):
    real_path = pathlib.Path
    monkeypatch.setattr(
        native_services, 'Path',
        lambda value='/', *a, **k: tmp_path / 'missing' if str(value) == '/sys/class/net' else real_path(value, *a, **k),
    )
    assert native_services.list_can_interfaces() == []


# ── list_uart_devices ──────────────────────────────────────────────

def test_list_uart_devices_sorts_dedupes_resolved_symlinks(monkeypatch, tmp_path):
    am_a = tmp_path / 'ttyAMA0'
    am_a.write_text('', encoding='utf-8')
    usb_a = tmp_path / 'ttyUSB0'
    usb_a.write_text('', encoding='utf-8')
    # Second pattern yields a symlink resolving to the same device -> dedupe.
    am_alias = tmp_path / 'ttyS0'
    am_alias.symlink_to(am_a)

    mapping = {
        '/dev/ttyAMA*': [str(am_a)],
        '/dev/ttyS*': [str(am_alias)],
        '/dev/ttyUSB*': [str(usb_a)],
        '/dev/ttyACM*': [],
    }
    monkeypatch.setattr(
        native_services.glob, 'glob', lambda pattern: mapping.get(pattern, []),
    )

    assert native_services.list_uart_devices() == [
        {'path': str(am_a), 'description': 'ttyAMA0', 'by_id': ''},
        {'path': str(usb_a), 'description': 'ttyUSB0', 'by_id': ''},
    ]


# ── query_canbus_uuids branches beyond the A-L1 parse pin ──────────

def _patch_can_query(monkeypatch, *, ip_result=None, query_result=None,
                     script_exists=True, python_exists=True):
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[0] == 'ip':
            if isinstance(ip_result, Exception):
                raise ip_result
            return ip_result
        if isinstance(query_result, Exception):
            raise query_result
        return query_result

    monkeypatch.setattr(native_services.subprocess, 'run', fake_run)
    real_is_file = pathlib.Path.is_file

    def fake_is_file(self):
        if 'canbus_query.py' in str(self):
            return script_exists
        if 'klippy-env' in str(self):
            return python_exists
        return real_is_file(self)

    monkeypatch.setattr(pathlib.Path, 'is_file', fake_is_file)
    return calls


def _completed(cmd, rc=0, stdout='', stderr=''):
    return subprocess.CompletedProcess(cmd, rc, stdout, stderr)


def test_query_canbus_uuids_interface_check_failures(monkeypatch):
    _patch_can_query(monkeypatch, ip_result=_completed(['ip'], 1, '', 'Device "can0" does not exist.'))
    result = native_services.query_canbus_uuids('can0')
    assert result['error'].startswith("CAN interface 'can0' does not exist.")
    assert result['uuids'] == []

    _patch_can_query(monkeypatch, ip_result=_completed(['ip'], 0, '', 'does not exist'))
    assert 'does not exist' in native_services.query_canbus_uuids('can0')['error']

    _patch_can_query(monkeypatch, ip_result=FileNotFoundError('no ip binary'))
    assert native_services.query_canbus_uuids('can0')['error'] == (
        'Failed to check CAN interface: no ip binary'
    )


def test_query_canbus_uuids_script_missing_and_python_fallback(monkeypatch):
    _patch_can_query(monkeypatch, ip_result=_completed(['ip']), script_exists=False)
    result = native_services.query_canbus_uuids('can0')
    assert 'canbus_query.py script not found' in result['error']

    calls = _patch_can_query(
        monkeypatch,
        ip_result=_completed(['ip']),
        query_result=_completed(['py'], 0, 'Found canbus_uuid=001122334455, Application: Klipper\n', ''),
        script_exists=True,
        python_exists=False,
    )
    result = native_services.query_canbus_uuids('can0')
    assert result['error'] is None
    assert result['uuids'] == ['001122334455']
    # Missing klippy-env python falls back to bare python3.
    assert calls[-1][0] == 'python3'
    assert calls[-1][-1] == 'can0'


def test_query_canbus_uuids_query_failure_variants(monkeypatch):
    ip_ok = _completed(['ip'])

    _patch_can_query(monkeypatch, ip_result=ip_ok,
                     query_result=_completed(['py'], 1, '', 'permission denied'))
    assert native_services.query_canbus_uuids('can0')['error'] == (
        'CAN bus query failed: permission denied'
    )

    _patch_can_query(monkeypatch, ip_result=ip_ok, query_result=_completed(['py'], 1, '', ''))
    assert native_services.query_canbus_uuids('can0')['error'] == (
        'CAN bus query returned no devices.'
    )

    # Non-zero rc WITH parsed UUIDs must not surface as an error.
    _patch_can_query(
        monkeypatch, ip_result=ip_ok,
        query_result=_completed(['py'], 1, 'Found canbus_uuid=abcdef123456\n', 'warning'),
    )
    result = native_services.query_canbus_uuids('can0')
    assert result['error'] is None
    assert result['uuids'] == ['abcdef123456']
    assert result['applications'] == {'abcdef123456': None}

    _patch_can_query(
        monkeypatch, ip_result=ip_ok,
        query_result=subprocess.TimeoutExpired(['py'], 10),
    )
    assert 'timed out' in native_services.query_canbus_uuids('can0')['error']

    _patch_can_query(monkeypatch, ip_result=ip_ok, query_result=OSError('exec format error'))
    assert native_services.query_canbus_uuids('can0')['error'] == (
        'Failed to run CAN bus query: exec format error'
    )

