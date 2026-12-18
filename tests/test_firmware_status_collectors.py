"""Live collectors for firmware status — services/native_services.py.

The socket is monkeypatched at _send_klipper_request (the single UDS seam)
and git describe at subprocess.run; every other law (join, verdict,
severity) is pinned in test_firmware_status.py against the pure module.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import pytest  # noqa: E402

from services import native_services  # noqa: E402


def _fake_sender(responses):
    """_send_klipper_request stand-in keyed by method name (params-dependent
    fixtures use their own inline fakes instead)."""
    calls = []

    def send(method, params=None, timeout=10.0):
        calls.append((method, params))
        if method in responses:
            return responses[method]
        raise AssertionError(f"unexpected Klipper request: {method} {params}")

    return send, calls


def _result(payload):
    return {"socket_path": "/tmp/fake.sock", "result": payload}


INFO_READY = _result({
    "state": "ready",
    "state_message": "Printer is ready",
    "software_version": "29d4ec2-dirty",
    "config_file": "/home/printer/printer_data/config/printer.cfg",
})


def test_snapshot_reads_state_host_version_and_per_mcu_versions(monkeypatch):
    send, _calls = _fake_sender({
        "info": INFO_READY,
        "objects/list": _result({"objects": ["gcode_move", "mcu", "mcu rpi", "configfile"]}),
        "objects/query": _result({"status": {
            "mcu": {"mcu_version": "29d4ec2"},
            "mcu rpi": {"mcu_version": "9a0b1c2"},
            "configfile": {"warnings": [
                {"type": "deprecated_mcu_code", "mcu": "mcu rpi",
                 "feature": "STEPPER_STEP_BOTH_EDGE",
                 "message": "MCU 'mcu rpi' has deprecated code"},
            ]},
        }}),
    })
    monkeypatch.setattr(native_services, "_send_klipper_request", send)

    snapshot = native_services.collect_klipper_firmware_signals()

    assert snapshot["state"] == "ready"
    assert snapshot["state_message"] == "Printer is ready"
    assert snapshot["host_version"] == "29d4ec2-dirty"
    assert snapshot["mcu_versions"] == {"mcu": "29d4ec2", "mcu rpi": "9a0b1c2"}
    assert snapshot["warnings"] == [
        {"type": "deprecated_mcu_code", "mcu": "mcu rpi",
         "feature": "STEPPER_STEP_BOTH_EDGE",
         "message": "MCU 'mcu rpi' has deprecated code"}]


def test_only_mcu_objects_and_configfile_are_queried(monkeypatch):
    # objects/query payloads are big; the collector must not ask for every
    # object on the printer just to read versions.
    send, calls = _fake_sender({
        "info": INFO_READY,
        "objects/list": _result({"objects": ["gcode_move", "toolhead", "mcu", "mcu sb", "configfile"]}),
        "objects/query": _result({"status": {"mcu": {}, "mcu sb": {}, "configfile": {"warnings": []}}}),
    })
    monkeypatch.setattr(native_services, "_send_klipper_request", send)
    native_services.collect_klipper_firmware_signals()
    query_call = next(p for (m, p) in calls if m == "objects/query")
    assert set(query_call["objects"]) == {"mcu", "mcu sb", "configfile"}


def test_info_software_version_is_authoritative_and_skips_git(monkeypatch):
    # git describe is only the fallback; with klippy answering, the checkout
    # can't disagree with what the RUNNING process reports.
    send, _calls = _fake_sender({
        "info": INFO_READY,
        "objects/list": _result({"objects": ["configfile"]}),
        "objects/query": _result({"status": {"configfile": {"warnings": []}}}),
    })
    monkeypatch.setattr(native_services, "_send_klipper_request", send)

    def no_git(*args, **kwargs):
        raise AssertionError("git must not run when info reports a version")

    monkeypatch.setattr(native_services.subprocess, "run", no_git)
    snapshot = native_services.collect_klipper_firmware_signals(checkout_path="/home/x/klipper")
    assert snapshot["host_version"] == "29d4ec2-dirty"


def test_socket_down_falls_back_to_checkout_git_describe(monkeypatch):
    def dead(method, params=None, timeout=10.0):
        raise FileNotFoundError("Klipper API socket not found.")

    class Done:
        returncode = 0
        stdout = "29d4ec2-dirty\n"
        stderr = ""

    monkeypatch.setattr(native_services, "_send_klipper_request", dead)
    monkeypatch.setattr(native_services.subprocess, "run", lambda *a, **k: Done())

    snapshot = native_services.collect_klipper_firmware_signals(checkout_path="/home/x/klipper")
    assert snapshot["state"] == ""
    assert snapshot["state_message"] == ""
    assert snapshot["host_version"] == "29d4ec2-dirty"
    assert snapshot["mcu_versions"] == {}
    assert snapshot["warnings"] == []


def test_git_fallback_failure_yields_empty_version_not_a_claim(monkeypatch):
    def dead(method, params=None, timeout=10.0):
        raise FileNotFoundError("Klipper API socket not found.")

    class Done:
        returncode = 128
        stdout = ""
        stderr = "fatal: not a git repository"

    monkeypatch.setattr(native_services, "_send_klipper_request", dead)
    monkeypatch.setattr(native_services.subprocess, "run", lambda *a, **k: Done())

    snapshot = native_services.collect_klipper_firmware_signals(checkout_path="/nope")
    assert snapshot["host_version"] == ""


def test_info_without_software_version_still_uses_git_fallback(monkeypatch):
    # Very old / stripped klippy: start_args may lack the key — the checkout
    # describe is the only remaining truth source.
    send, _calls = _fake_sender({
        "info": _result({"state": "ready", "state_message": "Printer is ready"}),
        "objects/list": _result({"objects": ["configfile"]}),
        "objects/query": _result({"status": {"configfile": {"warnings": []}}}),
    })

    class Done:
        returncode = 0
        stdout = "v0.12.0-38-g29d4ec2\n"
        stderr = ""

    monkeypatch.setattr(native_services, "_send_klipper_request", send)
    monkeypatch.setattr(native_services.subprocess, "run", lambda *a, **k: Done())
    snapshot = native_services.collect_klipper_firmware_signals(checkout_path="/home/x/klipper")
    assert snapshot["host_version"] == "v0.12.0-38-g29d4ec2"


def test_objects_list_failure_degrades_to_no_versions_not_an_error(monkeypatch):
    def partial(method, params=None, timeout=10.0):
        if method == "objects/list":
            raise RuntimeError("Klipper API error: unknown command")
        if method == "info":
            return INFO_READY
        if method == "objects/query":
            # configfile is always queryable — only the mcu half is lost.
            assert set((params or {})["objects"]) == {"configfile"}
            return _result({"status": {"configfile": {"warnings": []}}})
        raise AssertionError(method)

    monkeypatch.setattr(native_services, "_send_klipper_request", partial)
    snapshot = native_services.collect_klipper_firmware_signals()
    assert snapshot["state"] == "ready"
    assert snapshot["host_version"] == "29d4ec2-dirty"
    assert snapshot["mcu_versions"] == {}
    assert snapshot["warnings"] == []


def test_query_failure_degrades_every_later_field_to_empty(monkeypatch):
    def partial(method, params=None, timeout=10.0):
        if method == "objects/query":
            raise RuntimeError("Klipper API error: Object 'mcu' is not valid")
        if method == "info":
            return INFO_READY
        if method == "objects/list":
            return _result({"objects": ["mcu", "configfile"]})
        raise AssertionError(method)

    monkeypatch.setattr(native_services, "_send_klipper_request", partial)
    snapshot = native_services.collect_klipper_firmware_signals()
    assert snapshot["state"] == "ready"
    assert snapshot["mcu_versions"] == {}
    assert snapshot["warnings"] == []
