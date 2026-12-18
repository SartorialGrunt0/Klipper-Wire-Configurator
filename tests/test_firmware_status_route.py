"""GET /api/native/flash/{target}/firmware-status — route wiring.

The correlation math is NOT mocked here: the route composes patched I/O
(scan/collector/config-load) with the REAL services.firmware_status
functions, so the wiring under test is the shipping wiring.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import api.native_routes as native_routes  # noqa: E402
from main import app  # noqa: E402
from parser.config_parser import parse_config  # noqa: E402

from fastapi.testclient import TestClient  # noqa: E402

client = TestClient(app)

CONFIG_TEXT = (
    "[mcu]\n"
    "serial: /dev/ttyACM0\n"
    "[mcu sb]\n"
    "canbus_uuid: aabbccddeeff\n"
)


def _wire(monkeypatch, *, candidates=None, scan_error=None,
          state='ready', state_message='Printer is ready',
          host_version='29d4ec2-dirty', mcu_versions=None, warnings=None,
          config_raises=None, tmp_path=None):
    def fake_scan(target, checkout_path=None, force_refresh=False):
        return {
            'target': target,
            'candidates': [{'value': v} for v in (candidates or [])],
            'error': scan_error,
            'cached': False,
        }

    def fake_signals(checkout_path=None):
        return {
            'state': state,
            'state_message': state_message,
            'host_version': host_version,
            'mcu_versions': dict(mcu_versions or {}),
            'warnings': list(warnings or []),
        }

    def fake_load(base, seeds):
        if config_raises is not None:
            raise config_raises
        return {'printer.cfg': parse_config(CONFIG_TEXT, 'printer.cfg')}, {}, []

    monkeypatch.setattr(native_routes, 'scan_flash_target_devices', fake_scan)
    monkeypatch.setattr(native_routes, 'collect_klipper_firmware_signals', fake_signals)
    monkeypatch.setattr(native_routes, 'resolve_flash_target_checkout',
                        lambda target, requested=None, **kw: (tmp_path, None))
    monkeypatch.setattr(native_routes, 'load_native_project', fake_load)


def test_route_composes_scan_signals_and_config_into_the_payload(monkeypatch):
    _wire(monkeypatch,
          candidates=['/dev/ttyACM0', 'can0:aabbccddeeff'],
          mcu_versions={'mcu': '29d4ec2', 'mcu sb': '29d4ec2'})

    response = client.get('/api/native/flash/klipper/firmware-status')

    assert response.status_code == 200
    body = response.json()
    assert body['target'] == 'klipper'
    assert body['host_version'] == '29d4ec2-dirty'
    assert body['severity'] == 'green'
    assert body['error'] is None
    rows = {row['device']: row for row in body['boards']}
    assert rows['/dev/ttyACM0']['mcu_name'] == 'mcu'
    assert rows['/dev/ttyACM0']['verdict'] == 'up_to_date'
    assert rows['can0:aabbccddeeff']['mcu_name'] == 'mcu sb'
    assert rows['can0:aabbccddeeff']['verdict'] == 'up_to_date'


def test_route_reports_a_stale_board_without_losing_the_facts(monkeypatch):
    _wire(monkeypatch,
          candidates=['/dev/ttyACM0'],
          mcu_versions={'mcu': '9a0b1c2'})

    body = client.get('/api/native/flash/klipper/firmware-status').json()

    assert body['severity'] == 'yellow'
    assert body['boards'][0]['mcu_version'] == '9a0b1c2'
    assert body['boards'][0]['verdict'] == 'differs'


def test_scan_error_surfaces_instead_of_a_500(monkeypatch):
    _wire(monkeypatch, candidates=[], scan_error='checkout not found')

    response = client.get('/api/native/flash/klipper/firmware-status')

    assert response.status_code == 200
    body = response.json()
    assert body['scan_error'] == 'checkout not found'
    assert body['boards'] == []
    # No signals at all is 'unknown', not a defaulted green.
    assert body['severity'] == 'neutral'


def test_unreadable_config_degrades_rows_to_unknown_not_a_500(monkeypatch):
    _wire(monkeypatch,
          candidates=['/dev/ttyACM0'],
          mcu_versions={'mcu': '29d4ec2'},
          config_raises=ValueError('seed path escapes the config root'))

    response = client.get('/api/native/flash/klipper/firmware-status')

    assert response.status_code == 200
    body = response.json()
    assert body['config_error']
    [row] = body['boards']
    assert row['verdict'] == 'unknown'
    assert row['mcu_version'] == ''


def test_checkout_path_query_param_is_inert_on_the_read_path(monkeypatch):
    # PR #48 round-4 law, route-level: no route parameter may steer the
    # checkout a GET reads. The route declares NO checkout_path parameter;
    # the scan/resolve doubles prove nothing was threaded through.
    def suspicious_scan(target, checkout_path=None, force_refresh=False):
        assert checkout_path is None, "checkout_path leaked into the read path"
        return {'target': target, 'candidates': [], 'error': None, 'cached': False}

    def suspicious_signals(checkout_path=None):
        return {'state': '', 'state_message': '', 'host_version': '',
                'mcu_versions': {}, 'warnings': []}

    monkeypatch.setattr(native_routes, 'scan_flash_target_devices', suspicious_scan)
    monkeypatch.setattr(native_routes, 'collect_klipper_firmware_signals', suspicious_signals)

    response = client.get('/api/native/flash/klipper/firmware-status',
                          params={'checkout_path': '/tmp/evil-checkout'})
    assert response.status_code == 200


def test_unsupported_target_is_404_like_every_other_flash_route(monkeypatch):
    response = client.get('/api/native/flash/moonraker/firmware-status')
    assert response.status_code == 404
