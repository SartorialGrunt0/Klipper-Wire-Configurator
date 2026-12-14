"""Producer-leg pins for services/native_services.py.

L-1 (PR #55 round 3): every consumer test of the CAN scan stubs
query_canbus_uuids wholesale, so the regex capture and the applications-map
build — the OBSERVATION half of the A-L1 mode honesty — had no pin of their
own. These tests drive the real parse loop with canned canbus_query.py
output.
"""
import pathlib
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import services.native_services as native_services  # noqa: E402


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
