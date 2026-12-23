"""D-08: one project-summary builder shared by /api/import-project and
/api/native/config-files/read.

RED before consolidation: `services.project_summary` did not exist and the
two routes carried byte-cloned summary blocks whose main-file pick disagreed
on an empty project (the native copy guarded empty dicts, routes.py's did
not).
"""
import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import api.native_routes as native_routes  # noqa: E402
from main import app  # noqa: E402
from parser.config_parser import parse_config  # noqa: E402
from services.project_summary import build_project_summary  # noqa: E402

client = TestClient(app)

CFG_MAIN = """[printer]
kinematics: corexy
max_velocity: 500
max_accel: 5000

[mcu]
serial: /dev/serial/by-id/usb-klipper

[include other.cfg]
"""

CFG_OTHER = """[mcu EBBCan]
canbus_uuid: 1234

[extruder]
step_pin: PA0
"""


def test_build_project_summary_empty_is_safe():
    assert build_project_summary({}) == {
        'main_file': None,
        'mcus': [],
        'includes': [],
        'file_count': 0,
    }


def test_build_project_summary_canonical():
    configs = {
        'printer.cfg': parse_config(CFG_MAIN, 'printer.cfg'),
        'other.cfg': parse_config(CFG_OTHER, 'other.cfg'),
    }
    summary = build_project_summary(configs)
    assert summary['main_file'] == 'printer.cfg'
    assert summary['file_count'] == 2
    assert [m['name'] for m in summary['mcus']] == ['', 'EBBCan']
    assert summary['mcus'][0]['file'] == 'printer.cfg'
    assert summary['mcus'][0]['params']['serial'] == '/dev/serial/by-id/usb-klipper'
    assert summary['includes'] == [{
        'path': 'other.cfg',
        'resolved': True,
        'filename': 'other.cfg',
    }]


def test_import_and_native_read_agree_on_project_summary(monkeypatch, tmp_path):
    resp = client.post(
        '/api/import-project',
        files=[
            ('files', ('printer.cfg', CFG_MAIN.encode(), 'text/plain')),
            ('files', ('other.cfg', CFG_OTHER.encode(), 'text/plain')),
        ],
    )
    assert resp.status_code == 200, resp.text
    import_summary = resp.json()['project']

    (tmp_path / 'printer.cfg').write_text(CFG_MAIN, encoding='utf-8')
    (tmp_path / 'other.cfg').write_text(CFG_OTHER, encoding='utf-8')
    monkeypatch.setattr(native_routes, 'load_settings',
                        lambda: {'config_path': str(tmp_path)})
    native = client.post('/api/native/config-files/read', json={
        'config_path': str(tmp_path),
        'filenames': ['printer.cfg', 'other.cfg'],
    })
    assert native.status_code == 200, native.text
    assert native.json()['project'] == import_summary
    assert import_summary == build_project_summary({
        'printer.cfg': parse_config(CFG_MAIN, 'printer.cfg'),
        'other.cfg': parse_config(CFG_OTHER, 'other.cfg'),
    })
