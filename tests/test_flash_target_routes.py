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


def test_native_apply_deletes_removed_files(monkeypatch, tmp_path):
    """Deleting a file in the model must remove it from the Pi config dir."""
    monkeypatch.setattr(native_routes, 'load_settings', lambda: {})
    monkeypatch.setattr(native_routes, 'get_default_config_path', lambda: str(tmp_path))
    (tmp_path / 'printer.cfg').write_text('[printer]\nkinematics: cartesian\n', encoding='utf-8')
    (tmp_path / 'toolhead_board.cfg').write_text('[mcu toolhead]\nserial: /dev/serial/by-id/x\n', encoding='utf-8')

    response = client.post('/api/native/apply', json={
        'files': {'printer.cfg': '[printer]\nkinematics: cartesian\n'},
        'deleted': ['toolhead_board.cfg'],
    })

    assert response.status_code == 200
    body = response.json()
    assert body['files'] == ['printer.cfg']
    assert body['removed'] == ['toolhead_board.cfg']
    assert (tmp_path / 'printer.cfg').exists()
    assert not (tmp_path / 'toolhead_board.cfg').exists()

def test_native_apply_rejects_traversal_in_deleted(monkeypatch, tmp_path):
    monkeypatch.setattr(native_routes, 'load_settings', lambda: {})
    monkeypatch.setattr(native_routes, 'get_default_config_path', lambda: str(tmp_path))

    response = client.post('/api/native/apply', json={
        'files': {'printer.cfg': '[printer]\nkinematics: cartesian\n'},
        'deleted': ['../evil.cfg'],
    })

    assert response.status_code == 400
    assert not (tmp_path.parent / 'evil.cfg').exists()

def test_klippy_log_excerpt_route_returns_service_result(monkeypatch):
    payload = {
        'status': 'ok',
        'log_path': '/home/pi/printer_data/logs/klippy.log',
        'excerpt': 'Config error\nTraceback...',
        'matched_on': 'mcu ebbcan',
    }

    monkeypatch.setattr(native_routes, 'get_klippy_log_excerpt', lambda section_name=None, error_text=None, context_lines=40: payload)

    response = client.post(
        '/api/native/klipper/log-excerpt',
        json={
            'section_name': 'mcu ebbcan',
            'error_text': "Option 'baud' is not valid in section 'mcu ebbcan'",
            'context_lines': 20,
        },
    )

    assert response.status_code == 200
    assert response.json() == payload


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
        native_routes.flash_target_firmware_status,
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


def test_device_alias_routes_are_deleted():
    # Sunset law (Cliff, 2026-12-17): the saved profile IS the board's
    # identity — the D1b device-alias routes were DELETED, not left
    # dormant. Tombstone pin: a re-introduced alias route fails here
    # (the old GET would have answered {'aliases': ...}).
    paths = {getattr(route, 'path', '') for route in app.routes}
    assert not [path for path in paths if 'device-aliases' in path]

# ── Task 4.9: native route coverage (devices, apply, klipper, flash) ──


def test_devices_canbus_and_masked_settings_routes(monkeypatch):
    monkeypatch.setattr(native_routes, 'get_all_devices', lambda: {
        'usb_serial': [], 'can': [{'name': 'can0'}], 'uart': [],
    })
    assert client.get('/api/native/devices').json()['can'] == [{'name': 'can0'}]

    seen = {}
    def fake_query(interface):
        seen['iface'] = interface
        return {'uuids': ['abc'], 'applications': {'abc': None}, 'interface': interface, 'error': None}
    monkeypatch.setattr(native_routes, 'query_canbus_uuids', fake_query)
    resp = client.get('/api/native/canbus-uuids', params={'interface': 'can1'})
    assert resp.status_code == 200
    assert seen['iface'] == 'can1'
    assert resp.json()['uuids'] == ['abc']

    monkeypatch.setattr(native_routes, 'load_settings', lambda: {
        'config_path': '/home/u/printer_data/config', 'moonraker_api_key': 'secret-token',
    })
    masked = client.get('/api/native/settings').json()
    assert masked['config_path'] == '/home/u/printer_data/config'
    assert masked['moonraker_key_set'] is True
    assert 'moonraker_api_key' not in masked

    monkeypatch.setattr(native_routes, 'load_settings', lambda: {})
    empty = client.get('/api/native/settings').json()
    assert empty['moonraker_key_set'] is False


def test_read_config_files_validates_and_lists_project_contents(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from parser.config_parser import parse_config

    monkeypatch.setattr(native_routes, 'load_settings', lambda: {'config_path': str(tmp_path)})
    missing_names = client.post('/api/native/config-files/read', json={
        'config_path': str(tmp_path), 'filenames': [],
    })
    assert missing_names.status_code == 400
    assert missing_names.json()['detail'] == 'No filenames provided'

    monkeypatch.setattr(
        native_routes, 'load_native_project',
        lambda base, names: (_ for _ in ()).throw(ValueError('bad project name')),
    )
    bad = client.post('/api/native/config-files/read', json={
        'config_path': str(tmp_path), 'filenames': ['printer.cfg'],
    })
    assert bad.status_code == 400
    assert 'bad project name' in bad.json()['detail']

    main_cfg = parse_config(
        '[mcu]\n'
        'serial: /dev/ttyUSB0\n'
        '#serial: /dev/old\n'
        'canbus_uuid: f3cc6f667348\n'
        '[include extras/extra.cfg]\n'
        '[include missing.cfg]\n',
        'main.cfg',
    )
    extra_cfg = parse_config('[printer]\nkinematics: cartesian\n', 'extra.cfg')
    monkeypatch.setattr(
        native_routes, 'load_native_project',
        lambda base, names: (
            {'main.cfg': main_cfg, 'extra.cfg': extra_cfg},
            {'main.cfg': 'main raw', 'extra.cfg': 'extra raw'},
            [],
        ),
    )
    monkeypatch.setattr(native_routes, 'detect_board_from_config', lambda cfg: {'board': 'generic'})
    monkeypatch.setattr(
        native_routes, 'validate_project_configs',
        lambda configs: {fn: SimpleNamespace(human_to_dict=lambda: {'errors': []}) for fn in configs},
    )

    # No config_path supplied -> falls back to the stored root.
    resp = client.post('/api/native/config-files/read', json={'filenames': ['main.cfg', 'extra.cfg']})
    assert resp.status_code == 200
    body = resp.json()
    assert body['files']['main.cfg']['raw_text'] == 'main raw'
    assert body['files']['main.cfg']['board_info'] == {'board': 'generic'}
    project = body['project']
    assert project['main_file'] == 'main.cfg'
    assert project['file_count'] == 2
    assert project['mcus'] == [{
        'name': '', 'file': 'main.cfg',
        'params': {'serial': '/dev/ttyUSB0', 'canbus_uuid': 'f3cc6f667348'},
    }]
    assert project['includes'] == [
        {'path': 'extras/extra.cfg', 'resolved': True, 'filename': 'extra.cfg'},
        {'path': 'missing.cfg', 'resolved': False, 'filename': None},
    ]


def test_apply_config_path_validation_and_write_delete_results(monkeypatch, tmp_path):
    monkeypatch.setattr(native_routes, 'load_settings', lambda: {'config_path': str(tmp_path)})

    missing_dir = client.post('/api/native/apply', json={
        'config_path': str(tmp_path / 'nope'), 'files': {},
    })
    assert missing_dir.status_code == 400
    assert 'Config directory does not exist' in missing_dir.json()['detail']

    traversal = client.post('/api/native/apply', json={'files': {'../escape.cfg': 'x'}})
    assert traversal.status_code == 400
    assert traversal.json()['detail'] == 'Invalid filename: ../escape.cfg'

    abs_delete = client.post('/api/native/apply', json={'files': {}, 'deleted': ['/etc/passwd']})
    assert abs_delete.status_code == 400
    assert abs_delete.json()['detail'] == 'Invalid filename: /etc/passwd'

    nul = client.post('/api/native/apply', json={'files': {'bad\x00name': 'x'}})
    assert nul.status_code == 400
    assert nul.json()['detail'] == 'Invalid filename: bad\x00name'

    # Successful write + delete, plus a nonexistent delete that is ignored.
    (tmp_path / 'obsolete.cfg').write_text('[old]\n', encoding='utf-8')
    ok = client.post('/api/native/apply', json={
        'files': {'printer.cfg': '[main]\nx: 1\n'},
        'deleted': ['obsolete.cfg', 'never-there.cfg'],
    })
    assert ok.status_code == 200
    body = ok.json()
    assert body['files'] == ['printer.cfg']
    assert body['removed'] == ['obsolete.cfg']
    assert body['skipped'] == []
    assert (tmp_path / 'printer.cfg').read_text(encoding='utf-8') == '[main]\nx: 1\n'
    assert not (tmp_path / 'obsolete.cfg').exists()


def test_apply_config_error_and_skip_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(native_routes, 'load_settings', lambda: {'config_path': str(tmp_path)})

    # All writes and deletes fail -> 500 with combined errors.
    (tmp_path / 'gone.cfg').write_text('x', encoding='utf-8')
    (tmp_path / 'gone2.cfg').write_text('x', encoding='utf-8')

    def failing_write(path, content):
        if path.endswith('a.cfg'):
            raise PermissionError('denied')
        raise OSError('disk full')

    monkeypatch.setattr(native_routes, 'write_config_file', failing_write)
    real_unlink = Path.unlink

    def failing_unlink(self, *a, **k):
        if self.name == 'gone.cfg':
            raise PermissionError('denied')
        if self.name == 'gone2.cfg':
            raise OSError('busy')
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, 'unlink', failing_unlink)
    resp = client.post('/api/native/apply', json={
        'files': {'a.cfg': 'x', 'b.cfg': 'y'},
        'deleted': ['gone.cfg', 'gone2.cfg'],
    })
    assert resp.status_code == 500
    detail = resp.json()['detail']
    assert 'Permission denied: a.cfg' in detail
    assert 'b.cfg: disk full' in detail
    assert 'Permission denied: gone.cfg' in detail
    assert 'gone2.cfg: busy' in detail

    # One write succeeds while a delete fails -> warnings returned, not 500.
    (tmp_path / 'bad-del.cfg').write_text('x', encoding='utf-8')

    def partial_unlink(self, *a, **k):
        if self.name == 'bad-del.cfg':
            raise OSError('cannot remove')
        return real_unlink(self, *a, **k)

    monkeypatch.setattr(Path, 'unlink', partial_unlink)
    monkeypatch.setattr(native_routes, 'write_config_file', lambda p, c: None)
    resp = client.post('/api/native/apply', json={
        'files': {'ok.cfg': 'ok'}, 'deleted': ['bad-del.cfg'],
    })
    assert resp.status_code == 200
    body = resp.json()
    assert body['files'] == ['ok.cfg']
    assert body['warnings'] == ['bad-del.cfg: cannot remove']


def test_apply_config_symlink_escape_skip_and_reject(monkeypatch, tmp_path):
    config_dir = tmp_path / 'config'
    config_dir.mkdir()
    outside = tmp_path / 'outside.cfg'
    outside.write_text('[outside]\nx: 1\n', encoding='utf-8')
    link = config_dir / 'linked.cfg'
    link.symlink_to(outside)
    monkeypatch.setattr(native_routes, 'load_settings', lambda: {'config_path': str(config_dir)})

    # Identical bytes to the outside target -> skipped no-op.
    resp = client.post('/api/native/apply', json={
        'files': {'linked.cfg': '[outside]\nx: 1\n'},
    })
    assert resp.status_code == 200
    assert resp.json()['files'] == []
    assert resp.json()['skipped'] == ['linked.cfg']
    assert outside.read_text(encoding='utf-8') == '[outside]\nx: 1\n'

    # Different bytes -> refused as an escape, nothing written.
    rejected = client.post('/api/native/apply', json={
        'files': {'linked.cfg': '[outside]\nx: 2\n'},
    })
    assert rejected.status_code == 400
    assert "resolves outside the config directory" in rejected.json()['detail']
    assert outside.read_text(encoding='utf-8') == '[outside]\nx: 1\n'

    # Dangling symlink counts as a mutation (unreadable target).
    dangling = config_dir / 'dangling.cfg'
    dangling.symlink_to(tmp_path / 'missing-target.cfg')
    dang = client.post('/api/native/apply', json={'files': {'dangling.cfg': 'x'}})
    assert dang.status_code == 400


def test_klipper_control_routes_success_and_error_mapping(monkeypatch):
    monkeypatch.setattr(native_routes, 'firmware_restart_klipper', lambda: {
        'status': 'ok', 'method': 'gcode/firmware_restart', 'socket_path': '/tmp/klippy_uds',
    })
    ok = client.post('/api/native/klipper/firmware-restart')
    assert ok.status_code == 200
    assert ok.json()['status'] == 'ok'

    monkeypatch.setattr(
        native_routes, 'firmware_restart_klipper',
        lambda: (_ for _ in ()).throw(FileNotFoundError('no socket')),
    )
    assert client.post('/api/native/klipper/firmware-restart').status_code == 503

    monkeypatch.setattr(
        native_routes, 'firmware_restart_klipper',
        lambda: (_ for _ in ()).throw(RuntimeError('api error')),
    )
    assert client.post('/api/native/klipper/firmware-restart').status_code == 500

    monkeypatch.setattr(native_routes, 'query_klipper_status', lambda: {'status': 'ok', 'state': 'ready'})
    status_ok = client.get('/api/native/klipper/status')
    assert status_ok.status_code == 200
    assert status_ok.json()['state'] == 'ready'

    monkeypatch.setattr(
        native_routes, 'query_klipper_status',
        lambda: (_ for _ in ()).throw(FileNotFoundError('no socket')),
    )
    assert client.get('/api/native/klipper/status').status_code == 503

    monkeypatch.setattr(
        native_routes, 'query_klipper_status',
        lambda: (_ for _ in ()).throw(RuntimeError('broken')),
    )
    assert client.get('/api/native/klipper/status').status_code == 500

    seen = {}
    def fake_excerpt(section_name=None, error_text=None, context_lines=40):
        seen.update(section_name=section_name, error_text=error_text, context_lines=context_lines)
        return {'status': 'ok', 'log_path': None, 'excerpt': 'boom', 'matched_on': 'boom'}
    monkeypatch.setattr(native_routes, 'get_klippy_log_excerpt', fake_excerpt)
    excerpt = client.post('/api/native/klipper/log-excerpt', json={
        'section_name': 'stepper_x', 'error_text': 'boom', 'context_lines': 10,
    })
    assert excerpt.status_code == 200
    assert seen == {'section_name': 'stepper_x', 'error_text': 'boom', 'context_lines': 10}

    monkeypatch.setattr(
        native_routes, 'get_klippy_log_excerpt',
        lambda **kw: (_ for _ in ()).throw(RuntimeError('log exploded')),
    )
    assert client.post('/api/native/klipper/log-excerpt', json={}).status_code == 500


def test_flash_checkout_scan_config_and_job_routes(monkeypatch, tmp_path):
    seen = {}
    def fake_set_checkout(target, path):
        seen['checkout'] = (target, path)
        return {'ok': True, 'checkout_path': path}
    monkeypatch.setattr(native_routes, 'set_flash_target_checkout_path', fake_set_checkout)
    resp = client.put('/api/native/flash/klipper/checkout-path', json={'checkout_path': str(tmp_path)})
    assert resp.status_code == 200
    assert seen['checkout'] == ('klipper', str(tmp_path))

    monkeypatch.setattr(
        native_routes, 'scan_flash_target_devices',
        lambda target, checkout, force: seen.update(scan=(target, checkout, force)) or {'devices': []},
    )
    scan = client.get('/api/native/flash/klipper/scan-devices', params={'force_refresh': 'true'})
    assert scan.status_code == 200
    assert seen['scan'] == ('klipper', None, True)

    monkeypatch.setattr(
        native_routes, 'save_flash_target_config',
        lambda target, assignments, checkout, help_limit=0: seen.update(
            save=(target, assignments, checkout, help_limit)) or {'saved': True},
    )
    saved = client.put('/api/native/flash/klipper/config', json={
        'checkout_path': '/checkout',
        'assignments': [{'symbol': 'A', 'value': 'y'}],
        'help_limit': 500,
    })
    assert saved.status_code == 200
    assert seen['save'] == ('klipper', [('A', 'y')], '/checkout', 500)

    # Build immediate result
    monkeypatch.setattr(native_routes, 'plan_build_flash_job', lambda target, checkout: {
        'immediate': True, 'result': {'success': False, 'error': 'no checkout'},
    })
    build_imm = client.post('/api/native/flash/klipper/build', json={})
    assert build_imm.status_code == 200
    assert build_imm.json()['error'] == 'no checkout'

    # Build runner conflict
    monkeypatch.setattr(native_routes, 'plan_build_flash_job', lambda target, checkout: {
        'immediate': False, 'commands': [['make']], 'checkout_path': str(tmp_path),
    })
    class _ConflictRunner:
        def start(self, *a, **k):
            raise ValueError('job already running')
    monkeypatch.setattr(native_routes, 'flash_job_runner', _ConflictRunner())
    build_conf = client.post('/api/native/flash/klipper/build', json={})
    assert build_conf.status_code == 409
    assert build_conf.json()['detail'] == 'job already running'

    # Flash immediate + runner conflict
    monkeypatch.setattr(native_routes, 'plan_flash_flash_job', lambda *a, **k: {
        'immediate': True, 'result': {'success': False, 'error': 'unsafe'},
    })
    flash_imm = client.post('/api/native/flash/klipper/flash', json={})
    assert flash_imm.status_code == 200
    assert flash_imm.json()['error'] == 'unsafe'

    monkeypatch.setattr(native_routes, 'plan_flash_flash_job', lambda *a, **k: {
        'immediate': False, 'commands': [['make', 'flash']], 'checkout_path': str(tmp_path),
        'flash_device': 'dev', 'flash_method': 'make_flash',
    })
    flash_conf = client.post('/api/native/flash/klipper/flash', json={})
    assert flash_conf.status_code == 409


def test_flash_artifact_and_profile_routes(monkeypatch, tmp_path):
    artifact = tmp_path / 'klipper.bin'
    artifact.write_bytes(b'firmware-bytes')

    monkeypatch.setattr(
        native_routes, 'get_flash_target_artifact_path',
        lambda target, filename, checkout: (_ for _ in ()).throw(ValueError('bad filename')),
    )
    assert client.get('/api/native/flash/klipper/artifacts/x.bin').status_code == 400
    monkeypatch.setattr(
        native_routes, 'get_flash_target_artifact_path',
        lambda target, filename, checkout: (_ for _ in ()).throw(FileNotFoundError('missing')),
    )
    assert client.get('/api/native/flash/klipper/artifacts/x.bin').status_code == 404
    monkeypatch.setattr(native_routes, 'get_flash_target_artifact_path', lambda *a: artifact)
    dl = client.get('/api/native/flash/klipper/artifacts/klipper.bin')
    assert dl.status_code == 200
    assert dl.content == b'firmware-bytes'
    assert dl.headers['content-type'] == 'application/octet-stream'

    monkeypatch.setattr(
        native_routes, 'delete_flash_target_artifact',
        lambda *a: (_ for _ in ()).throw(ValueError('bad')),
    )
    assert client.delete('/api/native/flash/klipper/artifacts/x.bin').status_code == 400
    monkeypatch.setattr(
        native_routes, 'delete_flash_target_artifact',
        lambda *a: (_ for _ in ()).throw(FileNotFoundError('missing')),
    )
    assert client.delete('/api/native/flash/klipper/artifacts/x.bin').status_code == 404
    monkeypatch.setattr(native_routes, 'delete_flash_target_artifact', lambda *a: {'deleted': True})
    assert client.delete('/api/native/flash/klipper/artifacts/x.bin').json() == {'deleted': True}

    monkeypatch.setattr(
        native_routes, 'list_flash_profiles',
        lambda target: (_ for _ in ()).throw(ValueError('bad target name')),
    )
    assert client.get('/api/native/flash/klipper/profiles').status_code == 400

    monkeypatch.setattr(
        native_routes, 'load_flash_profile',
        lambda target, name: (_ for _ in ()).throw(ValueError('bad name')),
    )
    assert client.get('/api/native/flash/klipper/profiles/bad').status_code == 400
    monkeypatch.setattr(
        native_routes, 'load_flash_profile',
        lambda target, name: (_ for _ in ()).throw(FileNotFoundError('not found')),
    )
    assert client.get('/api/native/flash/klipper/profiles/gone').status_code == 404
    monkeypatch.setattr(native_routes, 'load_flash_profile', lambda target, name: {'name': name, 'flash_method': 'make_flash'})
    loaded = client.get('/api/native/flash/klipper/profiles/board')
    assert loaded.status_code == 200
    assert loaded.json()['name'] == 'board'

    monkeypatch.setattr(
        native_routes, 'save_flash_profile',
        lambda *a, **k: (_ for _ in ()).throw(FileExistsError('exists')),
    )
    body = {'name': 'board', 'checkout_path': '/c', 'flash_device': 'dev', 'flash_method': 'make_flash',
            'assignments': [{'symbol': 'S', 'value': 'y'}], 'overwrite': False}
    assert client.post('/api/native/flash/klipper/profiles', json=body).status_code == 409
    monkeypatch.setattr(
        native_routes, 'save_flash_profile',
        lambda *a, **k: (_ for _ in ()).throw(ValueError('bad profile')),
    )
    assert client.post('/api/native/flash/klipper/profiles', json=body).status_code == 400
    captured = {}
    def fake_save(target, name, data, overwrite=False):
        captured.update(target=target, name=name, data=data, overwrite=overwrite)
        return {'name': name, 'saved': True}
    monkeypatch.setattr(native_routes, 'save_flash_profile', fake_save)
    saved = client.post('/api/native/flash/klipper/profiles', json={**body, 'overwrite': True})
    assert saved.status_code == 200
    assert captured == {
        'target': 'klipper', 'name': 'board', 'overwrite': True,
        'data': {
            'checkout_path': '/c', 'flash_device': 'dev', 'flash_method': 'make_flash',
            'assignments': [{'symbol': 'S', 'value': 'y'}],
        },
    }

    monkeypatch.setattr(
        native_routes, 'delete_flash_profile',
        lambda target, name: (_ for _ in ()).throw(ValueError('bad')),
    )
    assert client.delete('/api/native/flash/klipper/profiles/bad').status_code == 400
    monkeypatch.setattr(native_routes, 'delete_flash_profile', lambda target, name: False)
    missing = client.delete('/api/native/flash/klipper/profiles/gone')
    assert missing.status_code == 404
    assert missing.json()['detail'] == 'Flash profile not found: gone'
    monkeypatch.setattr(native_routes, 'delete_flash_profile', lambda target, name: True)
    deleted = client.delete('/api/native/flash/klipper/profiles/board')
    assert deleted.status_code == 200
    assert deleted.json() == {'status': 'deleted', 'name': 'board'}


def test_klipper_firmware_preview_artifact_and_layout_routes(monkeypatch, tmp_path):
    seen = {}
    def fake_preview(assignments, path):
        seen['preview'] = (assignments, path)
        return {'config_diff': 'diff'}
    monkeypatch.setattr(native_routes, 'preview_klipper_menuconfig', fake_preview)
    resp = client.post('/api/native/firmware/preview', json={
        'klipper_path': '/klipper', 'assignments': [{'symbol': 'A', 'value': 'y'}],
    })
    assert resp.status_code == 200
    assert resp.json() == {'config_diff': 'diff'}
    assert seen['preview'] == ([('A', 'y')], '/klipper')

    artifact = tmp_path / 'klipper.bin'
    artifact.write_bytes(b'klipper-fw')
    monkeypatch.setattr(
        native_routes, 'get_klipper_firmware_artifact_path',
        lambda filename, path: (_ for _ in ()).throw(ValueError('bad')),
    )
    assert client.get('/api/native/firmware/artifacts/x.bin').status_code == 400
    monkeypatch.setattr(
        native_routes, 'get_klipper_firmware_artifact_path',
        lambda filename, path: (_ for _ in ()).throw(FileNotFoundError('missing')),
    )
    assert client.get('/api/native/firmware/artifacts/x.bin').status_code == 404
    monkeypatch.setattr(native_routes, 'get_klipper_firmware_artifact_path', lambda filename, path: artifact)
    dl = client.get('/api/native/firmware/artifacts/klipper.bin')
    assert dl.status_code == 200
    assert dl.content == b'klipper-fw'

    monkeypatch.setattr(native_routes, 'load_layout', lambda: {'panels': [1]})
    assert client.get('/api/native/layout').json() == {'layout': {'panels': [1]}}
    monkeypatch.setattr(native_routes, 'load_layout', lambda: None)
    assert client.get('/api/native/layout').json() == {'layout': None}

    monkeypatch.setattr(native_routes, 'save_layout', lambda data: seen.update(layout=data))
    saved = client.post('/api/native/layout', json={'layout': {'panels': [2]}})
    assert saved.status_code == 200
    assert saved.json() == {'status': 'saved'}
    assert seen['layout'] == {'panels': [2]}

    monkeypatch.setattr(native_routes, 'delete_layout', lambda: True)
    assert client.delete('/api/native/layout').json() == {'status': 'deleted'}
    monkeypatch.setattr(native_routes, 'delete_layout', lambda: False)
    assert client.delete('/api/native/layout').json() == {'status': 'not_found'}


def test_config_files_listing_invalid_target_and_delete_escape(monkeypatch, tmp_path):
    monkeypatch.setattr(native_routes, 'load_settings', lambda: {'config_path': str(tmp_path)})
    seen = {}
    def fake_list(path):
        seen['path'] = path
        return [{'name': 'printer.cfg'}]
    monkeypatch.setattr(native_routes, 'list_config_files', fake_list)

    listed = client.get('/api/native/config-files')
    assert listed.status_code == 200
    assert listed.json() == {'config_path': str(tmp_path), 'files': [{'name': 'printer.cfg'}]}
    assert seen['path'] == str(tmp_path)

    outside = tmp_path.parent / 'escape-target.cfg'
    outside.write_text('x', encoding='utf-8')
    link = tmp_path / 'escape.cfg'
    link.symlink_to(outside)
    escaped = client.post('/api/native/apply', json={'files': {}, 'deleted': ['escape.cfg']})
    assert escaped.status_code == 400
    assert 'resolves outside the config directory' in escaped.json()['detail']

    assert client.get('/api/native/flash/unknown-target/profiles').status_code == 404

