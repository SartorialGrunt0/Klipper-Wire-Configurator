"""GET /api/native/flash/{target}/firmware-status — route wiring.

The correlation math is NOT mocked here: the route composes patched I/O
(collectors / config-load) with the REAL services.firmware_status
functions, so the wiring under test is the shipping wiring.

Plan Task 1.4 laws pinned here: candidates arrive as repeated ``device=``
query params (GET + body is illegal on api.ts's fetch client); the route
runs NO device scan (``flashtool -q`` broadcasts CLEAR_NODE_ID and would
fault a running klippy); and the literal URL is registered — no shadow.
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


def test_firmware_status_url_is_registered_no_shadow():
    # Literal registration pin (catch-all trap): the SPA fallback would
    # happily 200-HTML an unregistered path — check the router itself.
    paths = {(tuple(sorted(r.methods)), r.path) for r in native_routes.router.routes
             if hasattr(r, "methods")}
    assert (("GET",), "/flash/{target}/firmware-status") in paths


def _wire(monkeypatch, *, signals=None, warnings=None, config_raises=None,
          checkout_version='', checkout=None):
    state = {"git_called": False, "checkout_version": checkout_version,
             "resolver_requested": "NOT-CALLED",
             "resolver_persist": "NOT-CALLED",
             "collector_deadline": "MISSING", "git_deadline": "MISSING"}

    def fake_live_versions(**kwargs):
        state["collector_deadline"] = kwargs.get("deadline", "MISSING")
        return dict(signals or {
            "state": "ready", "state_message": "Printer is ready",
            "host_version": "29d4ec2-dirty", "mcu_versions": {},
        })

    def fake_warnings(**kwargs):
        return list(warnings or [])

    def fake_checkout_version(checkout_path, **kwargs):
        state["git_called"] = True
        state["git_deadline"] = kwargs.get("deadline", "MISSING")
        return state["checkout_version"]

    def fake_load(base, seeds):
        if config_raises is not None:
            raise config_raises
        return {'printer.cfg': parse_config(CONFIG_TEXT, 'printer.cfg')}

    def forbidden_scan(*args, **kwargs):
        raise AssertionError(
            "firmware-status must NOT run a device scan: flashtool -q "
            "broadcasts CLEAR_NODE_ID and faults a running klippy")

    monkeypatch.setattr(native_routes, "collect_live_mcu_versions", fake_live_versions)
    monkeypatch.setattr(native_routes, "collect_deprecation_warnings", fake_warnings)
    monkeypatch.setattr(native_routes, "resolve_checkout_version", fake_checkout_version)
    def fake_resolver(target, requested=None, **kw):
        state["resolver_requested"] = requested
        state["resolver_persist"] = kw.get("persist", "MISSING")
        return (checkout, None)

    monkeypatch.setattr(native_routes, "resolve_flash_target_checkout", fake_resolver)
    monkeypatch.setattr(native_routes, "load_project_with_glob_includes", fake_load)
    monkeypatch.setattr(native_routes, "scan_flash_target_devices", forbidden_scan)
    return state


def test_route_composes_device_params_signals_and_config(monkeypatch, tmp_path):
    _wire(monkeypatch, checkout=tmp_path,
          signals={"state": "ready", "state_message": "Printer is ready",
                   "host_version": "29d4ec2-dirty",
                   "mcu_versions": {"mcu": "29d4ec2", "mcu sb": "29d4ec2"}})

    response = client.get(
        "/api/native/flash/klipper/firmware-status",
        params=[("device", "/dev/ttyACM0"), ("device", "aabbccddeeff")])

    assert response.status_code == 200
    body = response.json()
    assert body['target'] == 'klipper'
    assert body['host_version'] == '29d4ec2-dirty'
    assert body['severity'] == 'green'
    assert body['error'] is None
    rows = {row['device']: row for row in body['boards']}
    assert rows['/dev/ttyACM0']['mcu_name'] == 'mcu'
    assert rows['/dev/ttyACM0']['verdict'] == 'up_to_date'
    # The bare-uuid device folds to the can0 key and finds [mcu sb].
    assert rows['aabbccddeeff']['mcu_name'] == 'mcu sb'


def test_route_reports_a_stale_board_without_losing_the_facts(monkeypatch):
    _wire(monkeypatch,
          signals={"state": "ready", "state_message": "Printer is ready",
                   "host_version": "29d4ec2-dirty",
                   "mcu_versions": {"mcu": "9a0b1c2"}})

    body = client.get("/api/native/flash/klipper/firmware-status",
                      params=[("device", "/dev/ttyACM0")]).json()

    assert body['severity'] == 'yellow'
    assert body['boards'][0]['mcu_version'] == '9a0b1c2'
    assert body['boards'][0]['verdict'] == 'differs'


def test_no_candidates_yields_empty_boards_and_host_severity_only(monkeypatch):
    # Task 1.4: "with no candidates the route returns {boards: []} +
    # host-level severity only" — the wizard fires the fetch only after
    # scanDevices settles, so an empty settle is a legal input.
    _wire(monkeypatch)

    body = client.get("/api/native/flash/klipper/firmware-status").json()

    assert body['boards'] == []
    # Round-1 review: an all-clear claim needs an all-clear DETECTION —
    # zero rows is "the check saw no boards", NOT green (vacuous green
    # banned at every door, services/firmware_status.py severity law).
    assert body['severity'] == 'neutral'


def test_unreadable_config_degrades_rows_and_blocks_green(monkeypatch):
    _wire(monkeypatch, config_raises=ValueError('seed path escapes the config root'))

    response = client.get("/api/native/flash/klipper/firmware-status",
                          params=[("device", "/dev/ttyACM0")])

    assert response.status_code == 200
    body = response.json()
    assert body['config_error']
    [row] = body['boards']
    assert row['verdict'] == 'unknown'
    assert row['mcu_version'] == ''
    # A failed config read cannot produce an all-clear.
    assert body['severity'] != 'green'


def test_host_version_fallback_describes_the_klipper_checkout(monkeypatch, tmp_path):
    _wire(monkeypatch,
          signals={"state": "ready", "state_message": "Printer is ready",
                   "host_version": "", "mcu_versions": {}},
          checkout_version="v0.12.0-38-g29d4ec2", checkout=tmp_path)

    body = client.get("/api/native/flash/klipper/firmware-status").json()

    assert body['host_version'] == "v0.12.0-38-g29d4ec2"


def test_host_version_from_info_skips_the_checkout_describe(monkeypatch, tmp_path):
    state = _wire(monkeypatch, checkout=tmp_path, checkout_version="SHOULD-NOT-APPEAR")

    body = client.get("/api/native/flash/klipper/firmware-status").json()

    assert body['host_version'] == '29d4ec2-dirty'
    assert state['git_called'] is False


def test_checkout_path_query_param_is_inert(monkeypatch):
    # The route declares NO checkout_path parameter; whatever the client
    # sends must not reach any collector (PR #48 round-4, GET-exempt arm).
    # Force the git-fallback path so the resolver IS called: the tripwire
    # then asserts it saw None — honouring a client-supplied path (the
    # evil value above) would show up as a non-None request.
    state = _wire(monkeypatch,
                  signals={"state": "ready", "state_message": "Printer is ready",
                           "host_version": "", "mcu_versions": {}},
                  checkout="/opt/klipper")
    response = client.get("/api/native/flash/klipper/firmware-status",
                          params={"checkout_path": "/tmp/evil", "device": "/dev/ttyACM0"})
    assert response.status_code == 200
    assert state["resolver_requested"] is None
    # The checkout-version fallback is a status poll: read law (PR48) —
    # persist=False, or every firmware-status GET rewrites settings.
    assert state["resolver_persist"] is False


def test_unsupported_target_is_404_like_every_other_flash_route(monkeypatch):
    _wire(monkeypatch)
    response = client.get('/api/native/flash/moonraker/firmware-status')
    assert response.status_code == 404


def test_route_threads_the_deadline_into_every_probe(monkeypatch):
    # Round-2 review: a fake that swallows **kwargs would let 'deadline='
    # vanish from the call sites with the suite green. Pin the threading:
    # collectors AND the git fallback must receive the route budget.
    import time as _time

    state = _wire(monkeypatch,
                  signals={"state": "ready", "state_message": "Printer is ready",
                           "host_version": "", "mcu_versions": {}},
                  checkout="/opt/klipper")

    response = client.get("/api/native/flash/klipper/firmware-status",
                          params=[("device", "/dev/ttyACM0")])

    assert response.status_code == 200
    budget = native_routes.FIRMWARE_STATUS_ROUTE_BUDGET
    for key in ("collector_deadline", "git_deadline"):
        value = state[key]
        assert value != "MISSING", f"{key}: route dropped the deadline kwarg"
        assert value is not None, f"{key}: collectors require a real deadline"
        assert _time.monotonic() - 1.0 < value < _time.monotonic() + budget + 5.0, key
