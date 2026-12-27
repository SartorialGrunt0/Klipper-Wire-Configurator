"""Live collectors for firmware status — services/native_services.py
(the socket seam itself moved to services/klipper_rpc.py::_send_klipper_request).

The socket is monkeypatched at _send_klipper_request (the single UDS seam)
and git describe at subprocess.run; every other law (join, verdict,
severity) is pinned in test_firmware_status.py against the pure module.

Plan Task 1.2 laws pinned here: the item-list query shape (never None —
that would ship mcu_constants/mcu_kconfig on every wizard open), the
mcu/'mcu ' object-name filter, per-collector socket timeouts (probe
budget: no collector may burn the default 10 s), and git describe as
FALLBACK only.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

from services import native_services  # noqa: E402
from services import klipper_rpc  # noqa: E402


def _fake_sender(responses):
    calls = []

    def send(method, params=None, timeout=10.0):
        calls.append((method, params, timeout))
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
})


def test_live_versions_read_state_host_version_and_per_mcu_versions(monkeypatch):
    send, calls = _fake_sender({
        "info": INFO_READY,
        "objects/list": _result({"objects": ["gcode_move", "mcu", "mcu rpi", "configfile"]}),
        "objects/query": _result({"status": {
            "mcu": {"mcu_version": "29d4ec2"},
            "mcu rpi": {"mcu_version": "9a0b1c2"},
        }}),
    })
    monkeypatch.setattr(klipper_rpc, "_send_klipper_request", send)

    signals = native_services.collect_live_mcu_versions()

    assert signals == {
        "state": "ready",
        "state_message": "Printer is ready",
        "host_version": "29d4ec2-dirty",
        "mcu_versions": {"mcu": "29d4ec2", "mcu rpi": "9a0b1c2"},
    }
    # Probe budget: no collector may sit on the default 10 s socket timeout.
    assert all(timeout < 10.0 for (_m, _p, timeout) in calls)


def test_versions_are_queried_with_item_lists_not_whole_objects(monkeypatch):
    # objects/query with None fields returns the ENTIRE object status —
    # mcu_constants/mcu_kconfig ride along on every wizard open. The plan
    # pins the item-list form: {'mcu': ['mcu_version'], ...}.
    send, calls = _fake_sender({
        "info": INFO_READY,
        # Decoys: 'mcu_stats' shares the 'mcu' prefix but is NOT an MCU
        # object; a loose startswith filter would query it (current
        # Klipper's webhooks resolves unknown names to an empty entry
        # rather than failing — the filter is the only thing keeping the
        # payload to real MCUs).
        "objects/list": _result({"objects": ["gcode_move", "toolhead", "mcu", "mcu sb", "mcu_stats", "configfile"]}),
        "objects/query": _result({"status": {"mcu": {"mcu_version": "29d4ec2"}, "mcu sb": {}}}),
    })
    monkeypatch.setattr(klipper_rpc, "_send_klipper_request", send)
    native_services.collect_live_mcu_versions()
    query = next(p for (m, p, _t) in calls if m == "objects/query")
    assert query["objects"] == {"mcu": ["mcu_version"], "mcu sb": ["mcu_version"]}


def test_info_without_software_version_yields_empty_not_a_borrowed_version(monkeypatch):
    # The git FALLBACK belongs to the caller (route) via
    # resolve_checkout_version — the collector itself never shells out.
    send, _calls = _fake_sender({
        "info": _result({"state": "ready", "state_message": "Printer is ready"}),
        "objects/list": _result({"objects": []}),
    })
    monkeypatch.setattr(klipper_rpc, "_send_klipper_request", send)

    def no_git(*args, **kwargs):
        raise AssertionError("collectors must not invoke git; the fallback is resolve_checkout_version")

    monkeypatch.setattr(native_services.subprocess, "run", no_git)
    signals = native_services.collect_live_mcu_versions()
    assert signals["host_version"] == ""


def test_socket_down_yields_empty_signals_not_an_error(monkeypatch):
    def dead(method, params=None, timeout=10.0):
        raise FileNotFoundError("Klipper API socket not found.")

    monkeypatch.setattr(klipper_rpc, "_send_klipper_request", dead)
    signals = native_services.collect_live_mcu_versions()
    assert signals == {
        "state": "", "state_message": "", "host_version": "", "mcu_versions": {},
    }


def test_objects_list_failure_degrades_to_no_versions(monkeypatch):
    def partial(method, params=None, timeout=10.0):
        if method == "objects/list":
            raise RuntimeError("Klipper API error: unknown command")
        if method == "info":
            return INFO_READY
        if method == "objects/query":
            # configfile belongs to the OTHER collector; with no surviving
            # mcu names the version collector must not query at all.
            raise AssertionError("no mcu objects — nothing to query")
        raise AssertionError(method)

    monkeypatch.setattr(klipper_rpc, "_send_klipper_request", partial)
    signals = native_services.collect_live_mcu_versions()
    assert signals["state"] == "ready"
    assert signals["mcu_versions"] == {}


def test_query_failure_degrades_versions_to_empty(monkeypatch):
    def partial(method, params=None, timeout=10.0):
        if method == "objects/query":
            raise RuntimeError("Klipper API error: Object 'mcu' is not valid")
        if method == "info":
            return INFO_READY
        if method == "objects/list":
            return _result({"objects": ["mcu"]})
        raise AssertionError(method)

    monkeypatch.setattr(klipper_rpc, "_send_klipper_request", partial)
    signals = native_services.collect_live_mcu_versions()
    assert signals["state"] == "ready"
    assert signals["mcu_versions"] == {}


def test_deprecation_warnings_read_the_item_list(monkeypatch):
    send, calls = _fake_sender({
        "objects/query": _result({"status": {"configfile": {"warnings": [
            {"type": "deprecated_mcu_code", "mcu": "rpi",
             "feature": "STEPPER_STEP_BOTH_EDGE",
             "message": "MCU 'mcu rpi' has deprecated code"},
            {"type": "runtime_warning", "message": "some other notice"},
        ]}}}),
    })
    monkeypatch.setattr(klipper_rpc, "_send_klipper_request", send)

    warnings = native_services.collect_deprecation_warnings()

    query = next(p for (m, p, _t) in calls if m == "objects/query")
    assert query["objects"] == {"configfile": ["warnings"]}
    # Entries pass through RAW — filtering by type is the pure module's law.
    assert warnings == [
        {"type": "deprecated_mcu_code", "mcu": "rpi",
         "feature": "STEPPER_STEP_BOTH_EDGE",
         "message": "MCU 'mcu rpi' has deprecated code"},
        {"type": "runtime_warning", "message": "some other notice"},
    ]


def test_deprecation_warnings_failure_yields_empty_list(monkeypatch):
    def dead(method, params=None, timeout=10.0):
        raise RuntimeError("Klipper API error: Object 'configfile' is not valid")

    monkeypatch.setattr(klipper_rpc, "_send_klipper_request", dead)
    assert native_services.collect_deprecation_warnings() == []


def test_checkout_version_uses_klipper_exact_describe_argv(monkeypatch):
    # klippy's own build uses `git describe --always --tags --long --dirty`
    # (buildcommands.py) — the fallback string must be shaped identically.
    seen = {}

    class Done:
        returncode = 0
        stdout = "v0.12.0-38-g29d4ec2\n"
        stderr = ""

    def capture(cmd, *args, **kwargs):
        seen["cmd"] = cmd
        return Done()

    monkeypatch.setattr(native_services.subprocess, "run", capture)
    version = native_services.resolve_checkout_version("/home/x/klipper")
    assert version == "v0.12.0-38-g29d4ec2"
    assert seen["cmd"] == ["git", "-C", "/home/x/klipper", "describe",
                           "--always", "--tags", "--long", "--dirty"]


def test_checkout_version_failure_yields_empty_not_a_claim(monkeypatch):
    class Done:
        returncode = 128
        stdout = ""
        stderr = "fatal: not a git repository"

    monkeypatch.setattr(native_services.subprocess, "run", lambda *a, **k: Done())
    assert native_services.resolve_checkout_version("/nope") == ""


# ── glob-expanded include closure (D9) ─────────────────────────────────

def test_glob_includes_are_expanded_from_disk(tmp_path):
    # load_native_project SKIPS glob include specs (in-memory loader); a
    # [mcu] behind [include cfg/*.cfg] would be invisible without this
    # expansion — Klipper's own _resolve_include globs (configfile.py).
    (tmp_path / "cfg").mkdir()
    (tmp_path / "printer.cfg").write_text(
        "[include cfg/*.cfg]\n[mcu]\nserial: /dev/ttyACM0\n", encoding="utf-8")
    (tmp_path / "cfg" / "sb.cfg").write_text(
        "[include other.inc]\n[mcu sb]\nserial: /dev/ttyUSB7\n", encoding="utf-8")
    (tmp_path / "cfg" / "other.inc").write_text(
        "[mcu toolboard]\ncanbus_uuid: aabbccddeeff\n", encoding="utf-8")

    configs = native_services.load_project_with_glob_includes(tmp_path, ["printer.cfg"])

    names = set()
    for cfg in configs.values():
        for section in cfg.sections:
            if section.section_type == "mcu" and not section.is_commented_out:
                names.add(str(section.section_name or ""))
    assert {"", "sb", "toolboard"} <= names


def test_glob_expansion_terminates_on_cycles(tmp_path):
    (tmp_path / "printer.cfg").write_text(
        "[include loop/*.cfg]\n[mcu]\nserial: /dev/ttyACM0\n", encoding="utf-8")
    (tmp_path / "loop").mkdir()
    (tmp_path / "loop" / "a.cfg").write_text("[include ../printer.cfg]\n", encoding="utf-8")
    configs = native_services.load_project_with_glob_includes(tmp_path, ["printer.cfg"])
    assert "printer.cfg" in configs  # cycle: loaded once, no hang


# ── route-total deadline (review round 1: budgets must not stack) ─────────

def test_expired_route_budget_degrades_without_touching_the_socket(monkeypatch):
    calls = []

    def sender(method, params=None, timeout=10.0):
        calls.append(method)
        raise AssertionError("an expired budget must not touch the socket")

    monkeypatch.setattr(klipper_rpc, "_send_klipper_request", sender)
    expired = time.monotonic() - 1.0

    signals = native_services.collect_live_mcu_versions(deadline=expired)
    assert signals == {
        "state": "", "state_message": "", "host_version": "", "mcu_versions": {},
    }
    assert native_services.collect_deprecation_warnings(deadline=expired) == []
    assert calls == []


def test_remaining_budget_caps_each_socket_timeout(monkeypatch):
    send, calls = _fake_sender({
        "info": INFO_READY,
        "objects/list": _result({"objects": ["mcu"]}),
        "objects/query": _result({"status": {"mcu": {"mcu_version": "29d4ec2"}}}),
    })
    monkeypatch.setattr(klipper_rpc, "_send_klipper_request", send)

    native_services.collect_live_mcu_versions(deadline=time.monotonic() + 1.0)

    assert calls, "the deadline must not pre-expire the whole probe"
    assert all(timeout <= 1.0 for (_m, _p, timeout) in calls)


def test_git_fallback_deadline_expired_never_spawns_git(monkeypatch):
    calls = []

    def fake_run(*args, **kwargs):
        calls.append(args)
        raise AssertionError("an expired budget must not spawn a git subprocess")

    monkeypatch.setattr(native_services.subprocess, "run", fake_run)
    assert native_services.resolve_checkout_version(
        "/opt/klipper", deadline=time.monotonic() - 1.0) == ""
    assert calls == []


def test_git_fallback_timeout_is_capped_by_remaining_budget(monkeypatch):
    recorded = {}

    class _Completed:
        returncode = 0
        stdout = "29d4ec2\n"
        stderr = ""

    def fake_run(*args, **kwargs):
        recorded["timeout"] = kwargs.get("timeout")
        return _Completed()

    monkeypatch.setattr(native_services.subprocess, "run", fake_run)
    assert native_services.resolve_checkout_version(
        "/opt/klipper", deadline=time.monotonic() + 2.0) == "29d4ec2"
    assert recorded["timeout"] is not None and recorded["timeout"] <= 2.0
