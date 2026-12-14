import sys
from pathlib import Path
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import asyncio  # noqa: E402
import threading  # noqa: E402
import time  # noqa: E402

import api.native_routes as native_routes  # noqa: E402
from main import app  # noqa: E402


client = TestClient(app)


class _FakeJobRunner:
    """Minimal double for FlashJobRunner used by the route tests."""

    def __init__(self):
        self.started: list[dict] = []
        self.statuses: dict[str, dict] = {}
        self.cancelled_ids: list[str] = []

    def start(self, target, kind, commands, checkout_path, flash_device="", flash_method="", cleanup_commands=None, success_markers=None, plan_warnings=None):
        self.started.append({
            'target': target,
            'kind': kind,
            'commands': commands,
            'checkout_path': checkout_path,
            'flash_device': flash_device,
            'flash_method': flash_method,
            'cleanup_commands': cleanup_commands,
            'success_markers': success_markers,
            'plan_warnings': plan_warnings,
        })
        job_id = f'job-{len(self.started)}'
        self.statuses[job_id] = {
            'job_id': job_id,
            'target': target,
            'kind': kind,
            'checkout_path': checkout_path,
            'flash_device': flash_device,
            'flash_method': flash_method,
            'running': True,
            'returncode': None,
            'log_tail': [],
            'raw_result': None,
        }
        return job_id

    def status(self, job_id):
        if job_id not in self.statuses:
            raise KeyError(job_id)
        return self.statuses[job_id]

    def cancel(self, job_id):
        if job_id not in self.statuses or not self.statuses[job_id]['running']:
            return False
        self.statuses[job_id]['running'] = False
        self.cancelled_ids.append(job_id)
        return True


def test_flash_state_route_includes_print_guard(monkeypatch, tmp_path):
    """r2-03 wiring: the dialog-facing GET carries print_guard (opt-in at the
    service layer); config checkout/kconfig stubs keep it HTTP-free."""
    import services.flash_targets as flash_targets_module

    config = tmp_path / '.config'
    config.write_text('CONFIG_MACH_AVR=y\n', encoding='utf-8')
    monkeypatch.setattr(flash_targets_module, 'resolve_flash_target_checkout',
                        lambda target, checkout_path=None, **kw: (tmp_path, None))
    class _ShimKconf:
        syms = {}

        def node_iter(self):
            return iter([])

        def load_config(self, filename):
            pass

        def unset_values(self):
            pass

    monkeypatch.setattr(flash_targets_module, '_load_target_kconfig_state',
                        lambda target, checkout_path: (object(), _ShimKconf(), config))
    monkeypatch.setattr(flash_targets_module, '_serialize_kconfig_fields',
                        lambda kconfiglib, kconf, help_limit=0: [])
    monkeypatch.setattr(flash_targets_module, '_query_moonraker_print_status',
                        lambda *a, **k: {'is_printing': False, 'print_state': 'unknown',
                                         'print_filename': None})

    response = client.get('/api/native/flash/klipper', params={'checkout_path': str(tmp_path)})

    assert response.status_code == 200
    assert response.json()['print_guard'] == 'unreadable'


def test_legacy_firmware_flash_route_forwards_and_maps_keys(monkeypatch, tmp_path):
    # B-G3: the legacy sync /firmware/flash route is still live and shares
    # the plan/execute service layer — pin its wiring (argument forwarding +
    # the checkout_path->klipper_path legacy key mapping) so a refactor of
    # the native routes can't silently drop or reshape it.
    import services.klipper_firmware as klipper_firmware_module

    captured = {}

    def fake_flash_target(target, checkout_path=None, flash_device=None, flash_method=None):
        captured.update(target=target, checkout_path=checkout_path,
                        flash_device=flash_device, flash_method=flash_method)
        return {
            'success': True, 'error': None, 'log': 'ok', 'returncode': 0,
            'checkout_path': str(tmp_path),
            'flash_device': flash_device or '', 'flash_method': flash_method or '',
        }

    monkeypatch.setattr(klipper_firmware_module, 'flash_flash_target', fake_flash_target)

    response = client.post('/api/native/firmware/flash', json={
        'checkout_path': str(tmp_path),
        'flash_device': '/dev/ttyACM0',
        'flash_method': 'make_flash',
    })

    assert response.status_code == 200
    assert captured == {'target': 'klipper', 'checkout_path': str(tmp_path),
                        'flash_device': '/dev/ttyACM0', 'flash_method': 'make_flash'}
    body = response.json()
    assert body['klipper_path'] == str(tmp_path)  # _legacy_result_keys mapping
    assert body['success'] is True


def test_blocking_subprocess_routes_are_sync():
    """Blocking subprocess/socket/file routes must run in the threadpool,
    not on the FastAPI event loop (a frozen loop stalls AI chat, config
    saves, and every other request while a build/flash/scan is running).
    """
    blocking_routes = [
        native_routes.list_devices,
        native_routes.get_canbus_uuids,
        native_routes.read_config_files,
        native_routes.apply_config,
        native_routes.klipper_firmware_restart,
        native_routes.klipper_status,
        native_routes.klipper_log_excerpt,
        native_routes.scan_flash_target_devices_api,
        native_routes.build_flash_target_api,
        native_routes.flash_target_api,
        native_routes.flash_target_state,
        native_routes.preview_flash_target,
        native_routes.save_flash_target,
        native_routes.download_flash_target_artifact,
        native_routes.delete_saved_flash_target_artifact,
        native_routes.klipper_firmware_state,
        native_routes.update_klipper_firmware_config,
        native_routes.preview_klipper_firmware_config,
        native_routes.build_klipper_firmware_api,
        native_routes.flash_klipper_firmware_api,
    ]
    for route in blocking_routes:
        assert asyncio.iscoroutinefunction(route) is False, f"{route.__name__} is still async"


def test_build_route_does_not_block_concurrent_status(monkeypatch):
    """A slow build request must not stall a concurrent /status call: the
    build route runs in the threadpool while /status completes on the event
    loop.

    Uses a real uvicorn server + httpx (TestClient serializes requests at the
    transport level and cannot exercise concurrency).
    """
    import socket as socket_mod

    import httpx
    import uvicorn

    class SlowRunner:
        """Fake FlashJobRunner whose start() blocks like the old sync build."""

        def start(self, target, kind, commands, checkout_path, flash_device="", flash_method="", cleanup_commands=None, success_markers=None, plan_warnings=None):
            time.sleep(1.5)
            return 'job-slow'

        def status(self, job_id):
            raise KeyError(job_id)

        def cancel(self, job_id):
            return False

    def fake_plan(target, checkout_path=None):
        return {
            'immediate': False,
            'result': None,
            'commands': [['make', 'olddefconfig'], ['make', '-j4']],
            'checkout_path': checkout_path or '/home/pi/klipper',
            'flash_device': '',
            'flash_method': '',
        }

    monkeypatch.setattr(native_routes, 'plan_build_flash_job', fake_plan)
    monkeypatch.setattr(native_routes, 'flash_job_runner', SlowRunner())

    with socket_mod.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]

    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, log_level='warning'))
    server_thread = threading.Thread(target=server.run, daemon=True)
    server_thread.start()

    base_url = f'http://127.0.0.1:{port}'
    deadline = time.monotonic() + 10
    try:
        with httpx.Client(base_url=base_url) as probe:
            while True:
                try:
                    if probe.get('/api/native/status').status_code == 200:
                        break
                except Exception:
                    pass
                if time.monotonic() > deadline:
                    raise RuntimeError('test server did not become ready')
                time.sleep(0.05)

            results = {}

            def run_build():
                results['build'] = probe.post(
                    '/api/native/flash/klipper/build',
                    json={'checkout_path': '/home/pi/klipper'},
                )

            def run_status():
                time.sleep(0.2)  # let the build start first
                start = time.monotonic()
                results['status'] = probe.get('/api/native/status')
                results['status_elapsed'] = time.monotonic() - start

            build_thread = threading.Thread(target=run_build)
            status_thread = threading.Thread(target=run_status)
            build_thread.start()
            status_thread.start()
            build_thread.join(timeout=10)
            status_thread.join(timeout=10)

            assert results['build'].status_code == 200
            assert results['status'].status_code == 200
            assert results['status_elapsed'] < 1.0, (
                f"/status took {results['status_elapsed']:.2f}s while a build was running — event loop is blocked"
            )
    finally:
        server.should_exit = True
        server_thread.join(timeout=5)


def test_preview_flash_target_route_forwards_assignments(monkeypatch):
    captured = {}

    def fake_preview(target, assignments, checkout_path=None, help_limit=0):
        captured['target'] = target
        captured['assignments'] = assignments
        captured['checkout_path'] = checkout_path
        captured['help_limit'] = help_limit
        return {'target': target, 'available': True, 'fields': []}

    monkeypatch.setattr(native_routes, 'preview_flash_target_config', fake_preview)

    response = client.post(
        '/api/native/flash/klipper/preview',
        json={
            'checkout_path': '/home/pi/klipper',
            'assignments': [{'symbol': 'LOW_LEVEL_OPTIONS', 'value': 'y'}],
        },
    )

    assert response.status_code == 200
    assert response.json()['target'] == 'klipper'
    assert captured == {
        'target': 'klipper',
        'assignments': [('LOW_LEVEL_OPTIONS', 'y')],
        'checkout_path': '/home/pi/klipper',
        'help_limit': 0,
    }


def test_flash_field_help_route_forwards_field_id(monkeypatch):
    captured = {}

    def fake_help(target, field_id, checkout_path=None):
        captured['target'] = target
        captured['field_id'] = field_id
        captured['checkout_path'] = checkout_path
        return {'field_id': field_id, 'help': 'full help text'}

    monkeypatch.setattr(native_routes, 'get_flash_field_help', fake_help)

    response = client.get(
        '/api/native/flash/klipper/field-help',
        params={'field_id': 'MACH_AVR', 'checkout_path': '/home/pi/klipper'},
    )

    assert response.status_code == 200
    assert response.json() == {'field_id': 'MACH_AVR', 'help': 'full help text'}
    assert captured == {
        'target': 'klipper',
        'field_id': 'MACH_AVR',
        'checkout_path': '/home/pi/klipper',
    }


def test_flash_target_route_starts_job_and_forwards_device(monkeypatch):
    runner = _FakeJobRunner()

    def fake_plan(target, checkout_path=None, flash_device=None, flash_method=None):
        return {
            'immediate': False,
            'result': None,
            'commands': [['make', 'olddefconfig'], ['make', 'flash', 'NOSUDO=1']],
            'checkout_path': checkout_path,
            'flash_device': flash_device or '',
            'flash_method': flash_method or '',
            'plan_warnings': [],
            'success_markers': {'make flash NOSUDO=1': ['Write complete']},
        }

    monkeypatch.setattr(native_routes, 'plan_flash_flash_job', fake_plan)
    monkeypatch.setattr(native_routes, 'flash_job_runner', runner)

    response = client.post(
        '/api/native/flash/katapult/flash',
        json={
            'checkout_path': '/home/pi/katapult',
            'flash_device': '0483:df11',
            'flash_method': 'dfu_util',
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body == {'job_id': 'job-1', 'running': True, 'target': 'katapult', 'kind': 'flash'}
    assert runner.started == [{
        'target': 'katapult',
        'kind': 'flash',
        'commands': [['make', 'olddefconfig'], ['make', 'flash', 'NOSUDO=1']],
        'checkout_path': '/home/pi/katapult',
        'flash_device': '0483:df11',
        'flash_method': 'dfu_util',
        'cleanup_commands': None,
        # F10 lock: the plan's marker map must actually be forwarded — the
        # old fake omitted the key so this asserted None either way.
        'success_markers': {'make flash NOSUDO=1': ['Write complete']},
        'plan_warnings': [],
    }]


def test_flash_target_route_returns_immediate_failure_without_job(monkeypatch):
    def fake_plan(target, checkout_path=None, flash_device=None, flash_method=None):
        return {
            'immediate': True,
            'result': {
                'target': target,
                'display_name': 'Klipper',
                'success': False,
                'error': 'dfu-util requires a USB VID:PID flash device such as 0483:df11.',
                'log': '',
                'checkout_path': checkout_path,
                'out_path': f'{checkout_path}/out',
                'artifacts': [],
                'primary_artifact': None,
                'flash_device': flash_device,
                'flash_method': flash_method,
            },
            'commands': None,
            'checkout_path': None,
            'flash_device': flash_device or '',
            'flash_method': flash_method or '',
        }

    runner = _FakeJobRunner()
    monkeypatch.setattr(native_routes, 'plan_flash_flash_job', fake_plan)
    monkeypatch.setattr(native_routes, 'flash_job_runner', runner)

    response = client.post(
        '/api/native/flash/klipper/flash',
        json={'checkout_path': '/home/pi/klipper', 'flash_device': 'not-a-usb-id', 'flash_method': 'dfu_util'},
    )

    assert response.status_code == 200
    assert response.json()['success'] is False
    assert runner.started == []


def test_flash_job_status_route_returns_tail_and_final_result(monkeypatch):
    runner = _FakeJobRunner()
    job_id = runner.start('klipper', 'build', [['make']], '/home/pi/klipper')
    runner.statuses[job_id].update({
        'running': False,
        'returncode': 0,
        'log_tail': ['$ make', 'output line'],
        'raw_result': {'success': True, 'error': None, 'log': '$ make\noutput line', 'returncode': 0},
    })

    monkeypatch.setattr(native_routes, 'flash_job_runner', runner)

    response = client.get(f'/api/native/flash/klipper/jobs/{job_id}')

    assert response.status_code == 200
    body = response.json()
    assert body['running'] is False
    assert body['kind'] == 'build'
    assert body['log_tail'] == ['$ make', 'output line']
    # A build that produced no artifact is finalized as a failure, matching
    # the synchronous build path's artifact check.
    assert body['result']['success'] is False
    assert 'no artifact' in body['result']['error']
    assert body['result']['log'] == '$ make\noutput line'
    assert body['result']['target'] == 'klipper'


def test_flash_job_status_route_returns_live_tail_while_running(monkeypatch):
    runner = _FakeJobRunner()
    job_id = runner.start('klipper', 'build', [['make']], '/home/pi/klipper')
    runner.statuses[job_id]['log_tail'] = ['$ make', 'compiling...']

    monkeypatch.setattr(native_routes, 'flash_job_runner', runner)

    response = client.get(f'/api/native/flash/klipper/jobs/{job_id}')

    assert response.status_code == 200
    body = response.json()
    assert body['running'] is True
    assert body['log_tail'] == ['$ make', 'compiling...']
    assert body['result'] is None


def test_flash_job_status_route_404_for_unknown_job(monkeypatch):
    runner = _FakeJobRunner()
    monkeypatch.setattr(native_routes, 'flash_job_runner', runner)

    response = client.get('/api/native/flash/klipper/jobs/nope')

    assert response.status_code == 404


def test_flash_job_cancel_route(monkeypatch):
    runner = _FakeJobRunner()
    job_id = runner.start('klipper', 'build', [['make']], '/home/pi/klipper')

    monkeypatch.setattr(native_routes, 'flash_job_runner', runner)

    response = client.post(f'/api/native/flash/klipper/jobs/{job_id}/cancel')
    assert response.status_code == 200
    assert response.json() == {'job_id': job_id, 'cancelled': True}
    assert runner.cancelled_ids == [job_id]

    # Already cancelled/stopped → 409
    again = client.post(f'/api/native/flash/klipper/jobs/{job_id}/cancel')
    assert again.status_code == 409


def test_list_flash_profiles_route_returns_profiles(monkeypatch):
    monkeypatch.setattr(
        native_routes,
        'list_flash_profiles',
        lambda target: [{
            'name': 'AVR Profile',
            'target': target,
            'checkout_path': '/home/pi/klipper',
            'flash_device': '/dev/serial/by-id/usb-avr',
            'flash_method': 'flashtool',
            'assignment_count': 2,
            'created': 1,
            'modified': 2,
        }],
    )

    response = client.get('/api/native/flash/klipper/profiles')

    assert response.status_code == 200
    assert response.json() == {
        'profiles': [{
            'name': 'AVR Profile',
            'target': 'klipper',
            'checkout_path': '/home/pi/klipper',
            'flash_device': '/dev/serial/by-id/usb-avr',
            'flash_method': 'flashtool',
            'assignment_count': 2,
            'created': 1,
            'modified': 2,
        }],
    }


def test_save_flash_profile_route_forwards_payload(monkeypatch):
    captured = {}

    def fake_save(target, name, data, overwrite=False):
        captured['target'] = target
        captured['name'] = name
        captured['data'] = data
        captured['overwrite'] = overwrite
        return {'target': target, 'name': name, **data}

    monkeypatch.setattr(native_routes, 'save_flash_profile', fake_save)

    response = client.post(
        '/api/native/flash/klipper/profiles',
        json={
            'name': 'AVR Profile',
            'checkout_path': '/home/pi/klipper',
            'flash_device': '/dev/serial/by-id/usb-avr',
            'flash_method': 'flashtool',
            'assignments': [{'symbol': 'MACH_AVR', 'value': 'y'}],
        },
    )

    assert response.status_code == 200
    assert captured == {
        'target': 'klipper',
        'name': 'AVR Profile',
        'data': {
            'checkout_path': '/home/pi/klipper',
            'flash_device': '/dev/serial/by-id/usb-avr',
            'flash_method': 'flashtool',
            'assignments': [{'symbol': 'MACH_AVR', 'value': 'y'}],
        },
        'overwrite': False,
    }


def test_save_flash_profile_route_forwards_overwrite_flag(monkeypatch):
    captured = {}

    def fake_save(target, name, data, overwrite=False):
        captured['overwrite'] = overwrite
        return {'target': target, 'name': name, **data}

    monkeypatch.setattr(native_routes, 'save_flash_profile', fake_save)

    response = client.post(
        '/api/native/flash/klipper/profiles',
        json={
            'name': 'AVR Profile',
            'checkout_path': '/home/pi/klipper',
            'flash_device': '/dev/serial/by-id/usb-avr',
            'flash_method': 'flashtool',
            'assignments': [],
            'overwrite': True,
        },
    )

    assert response.status_code == 200
    assert captured == {'overwrite': True}


def test_delete_flash_profile_route_deletes_named_profile(monkeypatch):
    captured = {}

    def fake_delete(target, name):
        captured['target'] = target
        captured['name'] = name
        return True

    monkeypatch.setattr(native_routes, 'delete_flash_profile', fake_delete)

    response = client.delete('/api/native/flash/katapult/profiles/CAN%20Toolhead')

    assert response.status_code == 200
    assert response.json() == {'status': 'deleted', 'name': 'CAN Toolhead'}
    assert captured == {'target': 'katapult', 'name': 'CAN Toolhead'}


def test_delete_flash_target_artifact_route_forwards_filename(monkeypatch):
    captured = {}

    def fake_delete(target, filename, checkout_path=None):
        captured['target'] = target
        captured['filename'] = filename
        captured['checkout_path'] = checkout_path
        return {'status': 'deleted', 'filename': filename, 'artifacts': [], 'primary_artifact': None}

    monkeypatch.setattr(native_routes, 'delete_flash_target_artifact', fake_delete)

    response = client.delete('/api/native/flash/klipper/artifacts/klipper.bin?checkout_path=%2Fhome%2Fpi%2Fklipper')

    assert response.status_code == 200
    assert response.json()['status'] == 'deleted'
    assert captured == {
        'target': 'klipper',
        'filename': 'klipper.bin',
        'checkout_path': '/home/pi/klipper',
    }


# ── Device alias store routes (guided flash wizard, D1b) ──────
#
# These drive the REAL service against a tmp _LAYOUT_DIR (no stubbing):
# the pair is the route↔service↔normalizer integration seam the wizard
# depends on. GET before any PUT also pins ROUTE ORDER: /flash/{target}
# is registered later in native_routes.py, and FastAPI matches in
# declaration order — if 'device-aliases' ever gets shadowed by the
# {target} wildcard, this GET turns into a 404 from _validated_target.


def test_device_alias_routes_round_trip_and_canonicalization(monkeypatch, tmp_path):
    import services.native_services as native_services_module

    monkeypatch.setattr(native_services_module, '_LAYOUT_DIR', tmp_path)

    assert client.get('/api/native/flash/device-aliases').json() == {'aliases': {}}

    # Bare mixed-case CAN UUID keys as can0:<lowercase uuid>.
    put = client.put('/api/native/flash/device-aliases',
                     json={'device': 'AA BB CC DD EE FF'.replace(' ', ''), 'alias': ' Trident toolhead '})
    assert put.status_code == 200
    assert put.json() == {
        'aliases': {'can0:aabbccddeeff': 'Trident toolhead'},
        'device': 'can0:aabbccddeeff',
    }

    # The OTHER CAN spelling is the SAME device — one entry, last-write-wins.
    put2 = client.put('/api/native/flash/device-aliases',
                      json={'device': 'can0:AABBCCDDEEFF', 'alias': 'Renamed trident'})
    assert put2.json() == {
        'aliases': {'can0:aabbccddeeff': 'Renamed trident'},
        'device': 'can0:aabbccddeeff',
    }

    # A different interface is a different device (not folded into can0).
    client.put('/api/native/flash/device-aliases',
               json={'device': 'can1:aabbccddeeff', 'alias': 'Other bus'})

    # Serial paths pass through untouched (no case folding).
    client.put('/api/native/flash/device-aliases',
               json={'device': ' /dev/serial/by-id/usb-Klipper_STM32F446_if00 ', 'alias': 'Probe port'})

    body = client.get('/api/native/flash/device-aliases').json()
    assert body == {'aliases': {
        'can0:aabbccddeeff': 'Renamed trident',
        'can1:aabbccddeeff': 'Other bus',
        '/dev/serial/by-id/usb-Klipper_STM32F446_if00': 'Probe port',
    }}


def test_device_alias_routes_reject_empty_alias_with_422(monkeypatch, tmp_path):
    import services.native_services as native_services_module

    monkeypatch.setattr(native_services_module, '_LAYOUT_DIR', tmp_path)

    response = client.put('/api/native/flash/device-aliases',
                          json={'device': '/dev/ttyUSB0', 'alias': ''})
    assert response.status_code == 422
    assert client.get('/api/native/flash/device-aliases').json() == {'aliases': {}}


def test_device_alias_routes_reject_blank_device_with_400(monkeypatch, tmp_path):
    import services.native_services as native_services_module

    monkeypatch.setattr(native_services_module, '_LAYOUT_DIR', tmp_path)

    response = client.put('/api/native/flash/device-aliases',
                          json={'device': '   ', 'alias': 'Ghost'})
    assert response.status_code == 400
    assert client.get('/api/native/flash/device-aliases').json() == {'aliases': {}}


# ── Wizard job plumbing (guided flash wizard, Phase 2) ────────


def test_job_status_route_forwards_steps(monkeypatch):
    """REV-2 BLOCKER PIN: the route hand-picks its response keys, so a
    runner-only 'steps' key would be INVISIBLE over HTTP and the wizard
    checklist unreadable. This test is the contract."""
    runner = _FakeJobRunner()
    job_id = runner.start('klipper', 'flash', [['make', 'flash']], '/home/pi/klipper')
    runner.statuses[job_id]['steps'] = [
        {'id': 'flashing_board', 'label': 'Flashing board', 'state': 'running'},
    ]

    monkeypatch.setattr(native_routes, 'flash_job_runner', runner)

    body = client.get(f'/api/native/flash/klipper/jobs/{job_id}').json()

    assert body['steps'] == [{'id': 'flashing_board', 'label': 'Flashing board', 'state': 'running'}]


def test_active_job_route_returns_live_job_then_idle(monkeypatch):
    class _Runner:
        def active_job(self, target):
            if target == 'katapult':
                return None
            return {'job_id': 'abc123', 'kind': 'flash', 'running': True}

    monkeypatch.setattr(native_routes, 'flash_job_runner', _Runner())

    body = client.get('/api/native/flash/klipper/jobs/active').json()
    assert body == {'job_id': 'abc123', 'kind': 'flash', 'running': True}
    assert client.get('/api/native/flash/katapult/jobs/active').json() == {'running': False}


def test_active_job_route_is_not_swallowed_by_the_job_id_wildcard(monkeypatch):
    """ROUTE ORDER PIN: /flash/{target}/jobs/{job_id} is registered AFTER
    jobs/active; a reordered file sends 'active' to status() — KeyError →
    404 — and the wizard's reload-reattach silently dies. This GET is the
    pin: it must return the discovery shape, never a 404."""
    class _Runner:
        def status(self, job_id):
            raise KeyError(job_id)

        def active_job(self, target):
            return {'job_id': 'live-1', 'kind': 'build', 'running': True}

    monkeypatch.setattr(native_routes, 'flash_job_runner', _Runner())

    response = client.get('/api/native/flash/klipper/jobs/active')

    assert response.status_code == 200
    assert response.json() == {'job_id': 'live-1', 'kind': 'build', 'running': True}
