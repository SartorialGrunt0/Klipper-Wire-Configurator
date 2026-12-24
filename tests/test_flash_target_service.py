import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

from services.flash_targets import (  # noqa: E402
    _FLASH_METHOD_DFU_UTIL,
    _FLASH_METHOD_FLASHTOOL,
    _FLASH_METHOD_MAKE_FLASH,
    _is_dfu_util_success,
    _resolve_dfu_util_flash_command,
    delete_flash_target_artifact,
    derive_flash_steps,
    get_flash_field_help,
    get_flash_target_state,
    flash_flash_target,
    list_flash_target_artifacts,
    pick_primary_flash_target_artifact,
    plan_build_flash_job,
    plan_flash_flash_job,
    save_flash_target_config,
    scan_flash_target_devices,
)

import services.flash_targets as flash_targets  # noqa: E402
# LF-B4: transport scanning / candidate code moved to services.device_scan and
# the kconfig engine to services.kconfig_io; patch those owner modules there.
from services.device_scan import (  # noqa: E402
    _can_flash_device_candidates,
    _config_can_uuid_candidates,
    _katapult_can_flash_device_candidates,
    _parse_dfu_util_flash_candidates,
    _parse_lsusb_flash_candidates,
    _serial_device_mode,
    normalize_flash_device_key,
)
from services.kconfig_io import _truncate_help  # noqa: E402
import services.device_scan as device_scan  # noqa: E402
import services.kconfig_io as kconfig_io  # noqa: E402


def _setattr_native_bound(monkeypatch, name, value):
    """Patch a native_services binding in EVERY module that holds it.

    LF-B4: device_scan binds its own copies of native_services names, so
    patching only flash_targets would leave the moved code paths live.
    """
    for _mod in (flash_targets, device_scan, kconfig_io):
        if hasattr(_mod, name):
            monkeypatch.setattr(_mod, name, value)


@pytest.fixture(autouse=True)
def _neutralize_live_can_probes(monkeypatch):
    """No test in this file may reach a live CAN probe, a Moonraker port, or
    the real config dir (pitfall 14 — the CAN scan leg now asks who owns the
    bus): klippy state -> unknown (conservative), service -> absent, safe
    probe -> empty, config-derived -> empty. Individual tests override."""
    monkeypatch.setattr('services.moonraker_status._query_moonraker_klippy_state', lambda timeout=1.0: None)
    monkeypatch.setattr('services.klipper_rpc.klipper_service_state', lambda: '')
    # The user-level port-holder scan must never read the real /proc in a
    # plan test — individual tests inject their own report.
    monkeypatch.setattr('services.klipper_rpc.klipper_port_holder_report', lambda device: None)
    monkeypatch.setattr(device_scan, 'query_canbus_uuids',
                        lambda interface='can0': {'uuids': [], 'applications': {},
                                                  'interface': interface, 'error': None})
    monkeypatch.setattr(device_scan, '_config_can_uuid_candidates', lambda **kw: [])


class _FakeSymbol:
    def __init__(self, value: str):
        self.str_value = value
        self.nodes: list[_FakeMenuNode] = []


class _FakeMenuNode:
    def __init__(self, help_text: str = "", prompt=("Prompt", None), filename: str = "Kconfig", linenr: int = 1):
        self.help = help_text
        self.prompt = prompt
        self.filename = filename
        self.linenr = linenr


class _FakeKconf:
    def __init__(self, nodes: list[_FakeMenuNode] | None = None, **symbols):
        self.syms = {name: _FakeSymbol(value) for name, value in symbols.items()}
        self._nodes = list(nodes or [])
        self.loads: list[str] = []

    def node_iter(self):
        return iter(self._nodes)

    def load_config(self, filename):
        """Mirror kconfiglib's replace semantics: reset, then apply the file."""
        self.loads.append(str(filename))
        for sym in self.syms.values():
            sym.str_value = "n"
        try:
            text = Path(filename).read_text(encoding="utf-8")
        except OSError:
            return
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("CONFIG_") and "=" in line:
                name, value = line[len("CONFIG_"):].split("=", 1)
                self.syms.setdefault(name, _FakeSymbol("n")).str_value = value

    def unset_values(self):
        for sym in self.syms.values():
            sym.str_value = "n"

    def write_config(self, filename):
        lines = [f"CONFIG_{name}={sym.str_value}" for name, sym in sorted(self.syms.items())]
        Path(filename).write_text("\n".join(lines) + "\n", encoding="utf-8")


class _CountingKconfigLib:
    """Stand-in for the vendored kconfiglib module; counts tree parses."""

    def __init__(self):
        self.kconfig_calls = 0
        self.last_kconf: _FakeKconf | None = None

    def Kconfig(self, filename):
        self.kconfig_calls += 1
        self.last_kconf = _FakeKconf()
        return self.last_kconf


def test_list_flash_target_artifacts_prefers_katapult_primary_names(tmp_path):
    out_dir = tmp_path / 'out'
    out_dir.mkdir()
    # RP-configured checkout: the static name priority stands (uf2 leads).
    (tmp_path / '.config').write_text('CONFIG_MACH_RPXXXX=y\n', encoding='utf-8')
    (out_dir / 'katapult.bin').write_bytes(b'bin')
    (out_dir / 'katapult.uf2').write_bytes(b'uf2')
    (out_dir / 'deployer.bin').write_bytes(b'deployer')

    artifacts = list_flash_target_artifacts('katapult', tmp_path)

    assert [artifact['name'] for artifact in artifacts] == ['katapult.uf2', 'katapult.bin', 'deployer.bin']
    assert pick_primary_flash_target_artifact('katapult', artifacts)['name'] == 'katapult.uf2'


def test_artifact_list_demotes_uf2_when_checkout_is_not_rp_configured(tmp_path):
    """The reported bug: an STM32-configured checkout whose out/ still held
    katapult.uf2 from an earlier RP2040 build ranked the stale .uf2 FIRST,
    so the flash menu offered it as the primary artifact. A .uf2 can only be
    current output of an RP part's build — demote it below every other
    artifact, but keep it listed (downloadable/deletable)."""
    out_dir = tmp_path / 'out'
    out_dir.mkdir()
    (tmp_path / '.config').write_text(
        'CONFIG_MACH_STM32=y\nCONFIG_MCU="stm32f042x6"\n', encoding='utf-8')
    (out_dir / 'katapult.uf2').write_bytes(b'stale-rp2040-uf2')
    (out_dir / 'katapult.bin').write_bytes(b'fresh-stm32-bin')

    artifacts = list_flash_target_artifacts('katapult', tmp_path)

    assert pick_primary_flash_target_artifact('katapult', artifacts)['name'] == 'katapult.bin'
    assert artifacts[-1]['name'] == 'katapult.uf2'


def test_artifact_list_keeps_uf2_primary_for_rp_configured_checkout(tmp_path):
    out_dir = tmp_path / 'out'
    out_dir.mkdir()
    (tmp_path / '.config').write_text(
        'CONFIG_MACH_RPXXXX=y\nCONFIG_MACH_RP2040=y\n', encoding='utf-8')
    (out_dir / 'katapult.uf2').write_bytes(b'rp2040-uf2')
    (out_dir / 'katapult.bin').write_bytes(b'bin')

    artifacts = list_flash_target_artifacts('katapult', tmp_path)

    assert pick_primary_flash_target_artifact('katapult', artifacts)['name'] == 'katapult.uf2'


def test_artifact_list_demotes_uf2_without_a_config(tmp_path):
    out_dir = tmp_path / 'out'
    out_dir.mkdir()
    (out_dir / 'katapult.uf2').write_bytes(b'uf2')
    (out_dir / 'katapult.bin').write_bytes(b'bin')

    artifacts = list_flash_target_artifacts('katapult', tmp_path)

    # No .config = unknown family: conservative demote, .bin leads.
    assert pick_primary_flash_target_artifact('katapult', artifacts)['name'] == 'katapult.bin'


# ---------------------------------------------------------------------------
# Stale-artifact guards (2026-12-14): a Katapult build on an STM32-configured
# checkout surfaced a stale RP2040 katapult.uf2 (left in out/ by an earlier
# family's build) as the PRIMARY artifact. Two laws pin the fix:
#   (a) every job plan that builds starts with `make clean`, so out/ never
#       carries artifacts from an earlier MCU-family build into a new one;
#   (b) the artifact ranking demotes .uf2 files when the checkout's .config
#       does not select an RP part — UF2 is the RP bootrom format, so a .uf2
#       in a non-RP out/ is by definition stale output.
# ---------------------------------------------------------------------------

def test_build_plan_prepends_make_clean(monkeypatch, tmp_path):
    checkout = tmp_path / 'katapult'
    checkout.mkdir()
    monkeypatch.setattr(flash_targets, 'resolve_flash_target_checkout',
                        lambda target, path=None, **kw: (checkout, None))

    planned = plan_build_flash_job('katapult', str(checkout))

    assert planned['immediate'] is False
    assert planned['commands'][0] == ['make', 'clean']
    assert planned['commands'][1] == ['make', 'olddefconfig']


def test_flash_plan_make_flash_prepends_make_clean(monkeypatch, tmp_path):
    checkout, _ = _stub_plan_target(monkeypatch, tmp_path)
    monkeypatch.setattr('services.moonraker_status._query_moonraker_print_status',
                        lambda *a, **k: dict(_NOT_PRINTING_STATUS))

    planned = plan_flash_flash_job('klipper', str(checkout))

    assert planned['immediate'] is False
    assert planned['commands'][0] == ['make', 'clean']
    assert planned['commands'][1] == ['make', 'olddefconfig']


def test_flash_plan_dfu_util_prepends_make_clean(monkeypatch, tmp_path):
    checkout, _ = _stub_plan_target(monkeypatch, tmp_path,
                                    method=_FLASH_METHOD_DFU_UTIL, device='0483:df11')
    monkeypatch.setattr('services.moonraker_status._query_moonraker_print_status',
                        lambda *a, **k: dict(_NOT_PRINTING_STATUS))
    monkeypatch.setattr(
        'services.flash_targets._resolve_dfu_util_flash_command',
        lambda *args: (['dfu-util', '-d', ',0483:df11', '-D', 'out/klipper.bin'], None, ''),
    )

    planned = plan_flash_flash_job('klipper', str(checkout), '0483:df11', _FLASH_METHOD_DFU_UTIL)

    assert planned['immediate'] is False
    assert planned['commands'][0] == ['make', 'clean']
    assert planned['commands'][-1][0] == 'dfu-util'


def test_flash_plan_flashtool_prepends_make_clean(monkeypatch, tmp_path):
    """The flashtool plan rebuilds (olddefconfig + make -jN) before the
    upload, so a leading `make clean` is safe there too — and required: the
    uploaded artifact must come from the CURRENT .config, never survive from
    an older build of a different MCU family."""
    planned = _flashtool_plan(monkeypatch, tmp_path, '/dev/serial/by-id/usb-Klipper_x-if00')

    assert planned['immediate'] is False
    assert planned['commands'][0] == ['make', 'clean']
    assert planned['commands'][1] == ['make', 'olddefconfig']
    assert planned['commands'][-1][0] == 'python3'


def test_get_flash_target_state_keeps_dynamic_serial_candidates_in_scan_results(monkeypatch, tmp_path):
    config_path = tmp_path / '.config'
    config_path.write_text('CONFIG_MACH_AVR=y\n', encoding='utf-8')

    monkeypatch.setattr(
        'services.flash_targets.resolve_flash_target_checkout',
        lambda target, checkout_path=None, **kw: (tmp_path, None),
    )
    monkeypatch.setattr(
        'services.kconfig_io._load_target_kconfig_state',
        lambda target, checkout_path: (object(), _FakeKconf(MACH_AVR='y'), config_path),
    )
    monkeypatch.setattr('services.kconfig_io._serialize_kconfig_fields', lambda kconfiglib, kconf, help_limit=0: [])
    monkeypatch.setattr(
        'services.device_scan.list_usb_serial_devices',
        lambda: [{
            'path': '/dev/ttyACM0',
            'description': 'usb-Klipper_atmega32u4-if00',
            'by_id': '/dev/serial/by-id/usb-Klipper_atmega32u4-if00',
        }],
    )
    monkeypatch.setattr(
        'services.device_scan.list_uart_devices',
        lambda: [{'path': '/dev/ttyS0', 'description': 'ttyS0', 'by_id': ''}],
    )
    monkeypatch.setattr('services.device_scan._dfu_flash_device_candidates', lambda: [])
    monkeypatch.setattr('services.device_scan._rp2040_usb_flash_device_candidates', lambda: [])

    state = get_flash_target_state('klipper', str(tmp_path))
    scan_result = scan_flash_target_devices('klipper', str(tmp_path))

    assert state['flash_supported'] is True
    assert state['flash_device_candidates'] == []
    assert [candidate['value'] for candidate in state['flash_method_candidates']] == [_FLASH_METHOD_MAKE_FLASH]
    assert state['default_flash_method'] == _FLASH_METHOD_MAKE_FLASH

    assert scan_result == {
        'target': 'klipper',
        'candidates': [
        {
            'value': '/dev/serial/by-id/usb-Klipper_atmega32u4-if00',
            'label': 'USB serial: usb-Klipper_atmega32u4-if00 (/dev/ttyACM0)',
            'transport': 'serial',
            'mode': 'app',
        },
        {
            'value': '/dev/ttyS0',
            'label': 'Serial: ttyS0',
            'transport': 'serial',
        },
        ],
        'error': None,
        'cached': False,
    }


def test_get_flash_target_state_keeps_dynamic_dfu_candidates_in_scan_results(monkeypatch, tmp_path):
    monkeypatch.setattr(
        'services.flash_targets.resolve_flash_target_checkout',
        lambda target, checkout_path=None, **kw: (tmp_path, None),
    )
    monkeypatch.setattr(
        'services.kconfig_io._load_target_kconfig_state',
        lambda target, checkout_path: (object(), _FakeKconf(MACH_STM32='y'), tmp_path / '.config'),
    )
    monkeypatch.setattr('services.kconfig_io._serialize_kconfig_fields', lambda kconfiglib, kconf, help_limit=0: [])
    monkeypatch.setattr(
        'services.device_scan._dfu_flash_device_candidates',
        lambda: [{'value': '0483:df11', 'label': 'DFU device: 0483:df11 (STM32 DFU mode)'}],
    )
    monkeypatch.setattr('services.device_scan._rp2040_usb_flash_device_candidates', lambda: [])
    monkeypatch.setattr('services.device_scan.list_usb_serial_devices', lambda: [])
    monkeypatch.setattr('services.device_scan.list_uart_devices', lambda: [])

    state = get_flash_target_state('katapult', str(tmp_path))
    scan_result = scan_flash_target_devices('katapult', str(tmp_path))

    assert state['flash_supported'] is True
    assert state['flash_device_candidates'] == []
    assert [candidate['value'] for candidate in state['flash_method_candidates']] == [
        _FLASH_METHOD_MAKE_FLASH,
        _FLASH_METHOD_DFU_UTIL,
    ]
    assert state['default_flash_method'] == _FLASH_METHOD_MAKE_FLASH

    assert scan_result == {
        'target': 'katapult',
        'candidates': [
            {
                'value': '0483:df11',
                'label': 'DFU device: 0483:df11 (STM32 DFU mode)',
                'transport': 'usb_id',
            },
        ],
        'error': None,
        'cached': False,
    }


def test_get_flash_target_state_surfaces_rp2040_candidates_for_katapult(monkeypatch, tmp_path):
    monkeypatch.setattr(
        'services.flash_targets.resolve_flash_target_checkout',
        lambda target, checkout_path=None, **kw: (tmp_path, None),
    )
    monkeypatch.setattr(
        'services.kconfig_io._load_target_kconfig_state',
        lambda target, checkout_path: (object(), _FakeKconf(MACH_RPXXXX='y'), tmp_path / '.config'),
    )
    monkeypatch.setattr('services.kconfig_io._serialize_kconfig_fields', lambda kconfiglib, kconf, help_limit=0: [])
    monkeypatch.setattr('services.device_scan._dfu_flash_device_candidates', lambda: [])
    monkeypatch.setattr('services.device_scan.list_usb_serial_devices', lambda: [])
    monkeypatch.setattr('services.device_scan.list_uart_devices', lambda: [])

    state = get_flash_target_state('katapult', str(tmp_path))

    assert state['flash_supported'] is True
    assert state['flash_device_candidates'] == [
        {
            'value': 'first',
            'label': 'Auto-detect the first RP2040 mass-storage target',
            'transport': 'mass_storage',
        },
    ]
    assert [candidate['value'] for candidate in state['flash_method_candidates']] == [_FLASH_METHOD_MAKE_FLASH]
    assert state['default_flash_method'] == _FLASH_METHOD_MAKE_FLASH


def test_get_flash_target_state_keeps_dynamic_can_candidates_in_scan_results(monkeypatch, tmp_path):
    script_path = tmp_path / 'scripts' / 'flashtool.py'
    script_path.parent.mkdir()
    script_path.write_text('#!/usr/bin/env python3\n', encoding='utf-8')

    monkeypatch.setattr(
        'services.flash_targets.resolve_flash_target_checkout',
        lambda target, checkout_path=None, **kw: (tmp_path, None),
    )
    monkeypatch.setattr(
        'services.kconfig_io._load_target_kconfig_state',
        lambda target, checkout_path: (object(), _FakeKconf(MACH_STM32='y'), tmp_path / '.config'),
    )
    monkeypatch.setattr('services.kconfig_io._serialize_kconfig_fields', lambda kconfiglib, kconf, help_limit=0: [])
    monkeypatch.setattr('services.device_scan._dfu_flash_device_candidates', lambda: [])
    monkeypatch.setattr('services.device_scan._rp2040_usb_flash_device_candidates', lambda: [])
    monkeypatch.setattr('services.device_scan.list_usb_serial_devices', lambda: [])
    monkeypatch.setattr('services.device_scan.list_uart_devices', lambda: [])
    monkeypatch.setattr(
        'services.device_scan._can_flash_device_candidates',
        lambda script, interface='can0': [{
            'value': 'aabbccddeeff',
            'label': 'CAN UUID: aabbccddeeff (can0, Katapult)',
            'transport': 'can_uuid',
            'interface': 'can0',
            'mode': 'bootloader',
        }],
    )

    state = get_flash_target_state('klipper', str(tmp_path))
    scan_result = scan_flash_target_devices('klipper', str(tmp_path))

    assert state['flash_device_candidates'] == []
    assert [candidate['value'] for candidate in state['flash_method_candidates']] == [
        _FLASH_METHOD_MAKE_FLASH,
        _FLASH_METHOD_DFU_UTIL,
        _FLASH_METHOD_FLASHTOOL,
    ]
    assert state['default_flash_method'] == _FLASH_METHOD_MAKE_FLASH
    assert state['default_flash_device'] == ''

    assert scan_result == {
        'target': 'klipper',
        'candidates': [
            {
                'value': 'aabbccddeeff',
                'label': 'CAN UUID: aabbccddeeff (can0, Katapult)',
                'transport': 'can_uuid',
                'interface': 'can0',
                'mode': 'bootloader',
            },
        ],
        'error': None,
        'cached': False,
    }


def test_scan_lists_serial_devices_for_rp2040_configured_checkout(monkeypatch, tmp_path):
    """Regression (2026-12-13): a Pico running Klipper vanished from the Klipper
    dropdown once the checkout was configured for RP2040 (building its
    klipper.bin) — the serial scan leg was gated on the checkout's MCU family,
    and that gate never included MACH_RPXXXX. Enumeration is a pure
    /dev/serial/by-id walk (zero device I/O), so the leg must run for every
    checkout config, same rule b56f395 adopted for the USB-bootloader legs."""
    monkeypatch.setattr(
        'services.flash_targets.resolve_flash_target_checkout',
        lambda target, checkout_path=None, **kw: (tmp_path, None),
    )
    monkeypatch.setattr(
        'services.kconfig_io._load_target_kconfig_state',
        lambda target, checkout_path: (object(), _FakeKconf(MACH_RPXXXX='y'), tmp_path / '.config'),
    )
    monkeypatch.setattr('services.device_scan._dfu_flash_device_candidates', lambda: [])
    monkeypatch.setattr('services.device_scan._rp2040_usb_flash_device_candidates', lambda: [])
    monkeypatch.setattr('services.device_scan._can_flash_device_candidates', lambda script, interface='can0': [])
    monkeypatch.setattr('services.device_scan.list_uart_devices', lambda: [])
    monkeypatch.setattr(
        'services.device_scan.list_usb_serial_devices',
        lambda: [{
            'path': '/dev/ttyACM0',
            'description': 'usb-Klipper_rp2040_E66058919F342E30-if00',
            'by_id': '/dev/serial/by-id/usb-Klipper_rp2040_E66058919F342E30-if00',
        }],
    )

    scan_result = scan_flash_target_devices('klipper', str(tmp_path), force_refresh=True)

    assert scan_result['candidates'] == [{
        'value': '/dev/serial/by-id/usb-Klipper_rp2040_E66058919F342E30-if00',
        'label': 'USB serial: usb-Klipper_rp2040_E66058919F342E30-if00 (/dev/ttyACM0)',
        'transport': 'serial',
        'mode': 'app',
    }]


def test_flash_target_uses_flashtool_for_can_uuid(monkeypatch, tmp_path):
    artifacts_dir = tmp_path / 'out'
    artifacts_dir.mkdir()
    (artifacts_dir / 'klipper.bin').write_bytes(b'bin')

    script_path = tmp_path / 'scripts' / 'flashtool.py'
    script_path.parent.mkdir(exist_ok=True)
    script_path.write_text('#!/usr/bin/env python3\nis_usb_can_bridge = True\n', encoding='utf-8')

    monkeypatch.setattr(
        'services.flash_targets.resolve_flash_target_checkout',
        lambda target, checkout_path=None, **kw: (tmp_path, None),
    )
    monkeypatch.setattr(
        'services.flash_targets.get_flash_target_state',
        lambda target, checkout_path=None, **kwargs: {
            'flash_supported': True,
            'flash_reason': None,
            'default_flash_device': '',
            'default_flash_method': _FLASH_METHOD_FLASHTOOL,
            'flash_method_candidates': [
                {
                    'value': _FLASH_METHOD_FLASHTOOL,
                    'device_required': True,
                    'default_device': '',
                },
            ],
        },
    )

    captured = {}

    def fake_run(target, checkout_path, commands, timeout, **kwargs):
        captured['target'] = target
        captured['checkout_path'] = checkout_path
        captured['commands'] = commands
        captured['timeout'] = timeout
        return {
            'target': target,
            'display_name': 'Klipper',
            'success': True,
            'error': None,
            'log': '$ python3 scripts/flashtool.py',
            'checkout_path': str(checkout_path),
            'out_path': str(checkout_path / 'out'),
            'artifacts': [],
            'primary_artifact': None,
            'flash_device': '',
            'flash_method': '',
        }

    monkeypatch.setattr('services.flash_targets._run_commands', fake_run)
    monkeypatch.setattr('services.klipper_rpc.klipper_service_stop_command', lambda: None)
    # The CAN branch now prechecks the interface (host has no can0).
    monkeypatch.setattr(
        'services.device_scan.list_can_interfaces',
        lambda: [{'name': 'can0', 'state': 'up', 'bitrate': 500000}],
    )

    result = flash_flash_target('klipper', str(tmp_path), 'aabbccddeeff', _FLASH_METHOD_FLASHTOOL)

    assert result['success'] is True
    assert result['flash_device'] == 'aabbccddeeff'
    assert result['flash_method'] == _FLASH_METHOD_FLASHTOOL
    assert captured['commands'][-1] == [
        'python3',
        str(script_path),
        '-i',
        'can0',
        '-f',
        str(artifacts_dir / 'klipper.bin'),
        '-u',
        'aabbccddeeff',
    ]


def test_flash_target_auto_selects_method_from_serial_device(monkeypatch, tmp_path):
    artifacts_dir = tmp_path / 'out'
    artifacts_dir.mkdir()
    (artifacts_dir / 'klipper.bin').write_bytes(b'bin')

    script_path = tmp_path / 'scripts' / 'flashtool.py'
    script_path.parent.mkdir(exist_ok=True)
    script_path.write_text('#!/usr/bin/env python3\n', encoding='utf-8')

    monkeypatch.setattr(
        'services.flash_targets.resolve_flash_target_checkout',
        lambda target, checkout_path=None, **kw: (tmp_path, None),
    )
    monkeypatch.setattr(
        'services.flash_targets.get_flash_target_state',
        lambda target, checkout_path=None, **kwargs: {
            'flash_supported': True,
            'flash_reason': None,
            'default_flash_device': '',
            'default_flash_method': _FLASH_METHOD_MAKE_FLASH,
            'flash_device_candidates': [
                {
                    'value': '/dev/serial/by-id/usb-test',
                    'label': 'USB serial: test',
                    'transport': 'serial',
                    'preferred_flash_method': _FLASH_METHOD_FLASHTOOL,
                },
            ],
            'flash_method_candidates': [
                {
                    'value': _FLASH_METHOD_MAKE_FLASH,
                    'device_required': True,
                    'default_device': '',
                },
                {
                    'value': _FLASH_METHOD_FLASHTOOL,
                    'device_required': True,
                    'default_device': '',
                },
            ],
        },
    )

    captured = {}

    def fake_run(target, checkout_path, commands, timeout, **kwargs):
        captured['commands'] = commands
        return {
            'target': target,
            'display_name': 'Klipper',
            'success': True,
            'error': None,
            'log': '$ python3 scripts/flashtool.py',
            'checkout_path': str(checkout_path),
            'out_path': str(checkout_path / 'out'),
            'artifacts': [],
            'primary_artifact': None,
            'flash_device': '',
            'flash_method': '',
        }

    monkeypatch.setattr('services.flash_targets._run_commands', fake_run)
    monkeypatch.setattr('services.klipper_rpc.klipper_service_stop_command', lambda: None)

    result = flash_flash_target('klipper', str(tmp_path), '/dev/serial/by-id/usb-test')

    assert result['success'] is True
    assert result['flash_method'] == _FLASH_METHOD_FLASHTOOL
    assert captured['commands'][-1] == [
        'python3',
        str(script_path),
        '-d',
        '/dev/serial/by-id/usb-test',
        '-f',
        str(artifacts_dir / 'klipper.bin'),
    ]


def test_delete_flash_target_artifact_removes_file(monkeypatch, tmp_path):
    out_dir = tmp_path / 'out'
    out_dir.mkdir()
    artifact = out_dir / 'klipper.bin'
    artifact.write_bytes(b'firmware')
    (out_dir / 'klipper.uf2').write_bytes(b'uf2')

    monkeypatch.setattr(
        'services.flash_targets.resolve_flash_target_checkout',
        lambda target, checkout_path=None, **kw: (tmp_path, None),
    )

    result = delete_flash_target_artifact('klipper', 'klipper.bin', str(tmp_path))

    assert artifact.exists() is False
    assert result['status'] == 'deleted'
    assert [item['name'] for item in result['artifacts']] == ['klipper.uf2']


def _fake_checkout(tmp_path, config_text: str | None = None) -> Path:
    """Create a minimal checkout with src/Kconfig so the tree cache keying works."""
    src_kconfig = tmp_path / 'src' / 'Kconfig'
    src_kconfig.parent.mkdir()
    src_kconfig.write_text('mainmenu "Test"\n', encoding='utf-8')
    (tmp_path / 'lib' / 'kconfiglib').mkdir(parents=True)
    (tmp_path / 'lib' / 'kconfiglib' / 'kconfiglib.py').write_text('', encoding='utf-8')
    if config_text is not None:
        (tmp_path / '.config').write_text(config_text, encoding='utf-8')
    return tmp_path


def _monkeypatch_state_deps(monkeypatch, checkout: Path, config_text: str | None):
    monkeypatch.setattr(
        'services.flash_targets.resolve_flash_target_checkout',
        # **kw: read paths pass persist=False (PR #48 B-01 read-path fix).
        lambda target, checkout_path=None, **kw: (checkout, None),
    )
    monkeypatch.setattr('services.kconfig_io._serialize_kconfig_fields', lambda kconfiglib, kconf, help_limit=0: [])
    monkeypatch.setattr('services.device_scan.list_usb_serial_devices', lambda: [])
    monkeypatch.setattr('services.device_scan.list_uart_devices', lambda: [])
    monkeypatch.setattr('services.device_scan._dfu_flash_device_candidates', lambda: [])
    monkeypatch.setattr('services.device_scan._katapult_can_flash_device_candidates', lambda script, interface='can0': [])


def test_get_flash_target_state_reuses_cached_kconfig_tree(monkeypatch, tmp_path):
    checkout = _fake_checkout(tmp_path, config_text='CONFIG_MACH_AVR=y\n')
    fake_lib = _CountingKconfigLib()
    monkeypatch.setattr('services.kconfig_io._load_kconfiglib_module', lambda module_path: fake_lib)
    _monkeypatch_state_deps(monkeypatch, checkout, None)

    state1 = get_flash_target_state('klipper', str(checkout))
    assert state1['available'] is True

    # The .config changed on disk between requests; the cached tree must pick
    # it up (fresh load_config per request) without re-parsing the Kconfig.
    (checkout / '.config').write_text('CONFIG_MACH_STM32=y\n', encoding='utf-8')
    state2 = get_flash_target_state('klipper', str(checkout))
    assert state2['available'] is True

    assert fake_lib.kconfig_calls == 1, 'Kconfig tree should be parsed once for two requests'
    kconf = fake_lib.last_kconf
    assert kconf is not None
    assert kconf.syms['MACH_STM32'].str_value == 'y'
    assert kconf.syms['MACH_AVR'].str_value == 'n', 'stale symbol from the first request leaked'
    assert len(kconf.loads) == 2, 'config must be reloaded fresh on every request'


class _TypeLib:
    """Stand-in for the kconfiglib module's type constants."""
    BOOL, TRISTATE, STRING, INT, HEX = range(5)


def test_assignment_string_value_in_menuconfig_quotes_is_not_double_escaped():
    # The writer adds the quotes, so a value pasted in menuconfig shape
    # ("PD3") must be unwrapped first — otherwise .config gets
    # CONFIG_X="\"PD3\"" and the firmware build dies in the
    # compile-time-request step (bench repro, 2026-12-13).
    sym = SimpleNamespace(orig_type=_TypeLib.STRING)
    line = kconfig_io._assignment_to_config_line(_TypeLib(), 'STATUS_LED_PIN', sym, '"PD3"')
    assert line == 'CONFIG_STATUS_LED_PIN="PD3"'


def test_assignment_plain_string_value_is_quoted_once():
    sym = SimpleNamespace(orig_type=_TypeLib.STRING)
    line = kconfig_io._assignment_to_config_line(_TypeLib(), 'STATUS_LED_PIN', sym, 'PD3')
    assert line == 'CONFIG_STATUS_LED_PIN="PD3"'


def test_assignment_hex_value_in_menuconfig_quotes_is_unwrapped_unquoted():
    # C-L1: HEX takes the same unwrap branch as string, but the writer emits
    # hex UNQUOTED — the unwrap must not leave the quotes behind.
    sym = SimpleNamespace(orig_type=_TypeLib.HEX)
    line = kconfig_io._assignment_to_config_line(_TypeLib(), 'FLASH_BOOT_ADDRESS', sym, '"0x20000"')
    assert line == 'CONFIG_FLASH_BOOT_ADDRESS=0x20000'


def test_assignment_inner_escaped_quotes_round_trip():
    # C-L1: menuconfig escapes inner quotes as \" — the unwrap must
    # round-trip them so .config gets the value Klipper expects.
    sym = SimpleNamespace(orig_type=_TypeLib.STRING)
    line = kconfig_io._assignment_to_config_line(_TypeLib(), 'STATUS_LED_PIN', sym, '"say \\"hi\\""')
    assert line == 'CONFIG_STATUS_LED_PIN="say \\"hi\\""'


def test_assignment_bool_value_is_not_quote_unwrapped():
    # C-L1 boundary: the unwrap branch must stay confined to string/hex — a
    # quoted bool is NOT a truthy word ('"y"' normalizes to 'n'), proving
    # the branch never leaks into the bool/tristate mapping.
    sym = SimpleNamespace(orig_type=_TypeLib.BOOL)
    line = kconfig_io._assignment_to_config_line(_TypeLib(), 'ENABLE_BUTTON', sym, '"y"')
    assert line == '# CONFIG_ENABLE_BUTTON is not set'


def test_run_optional_text_command_strips_ambient_srctree(monkeypatch, tmp_path):
    # B-G1: the scan legs (lsusb, dfu-util -l, flashtool -q, canbus_query)
    # spawn while a Kconfig parse may hold `srctree` in os.environ
    # process-wide — the same Trident window the job/build spawns close.
    import subprocess as _sp
    monkeypatch.setenv('srctree', str(tmp_path / 'poisoned-checkout'))
    captured = {}

    def fake_run(cmd, **kwargs):
        captured.update(kwargs)
        return _sp.CompletedProcess(cmd, 0, stdout='ok', stderr='')

    monkeypatch.setattr(flash_targets.subprocess, 'run', fake_run)

    assert device_scan._run_optional_text_command(['lsusb']) == 'ok'
    env = captured.get('env')
    assert env is not None and 'srctree' not in env


def test_run_commands_children_do_not_inherit_srctree(monkeypatch, tmp_path):
    # Same process-wide srctree window as the job-runner test: the sync
    # executor's children (make olddefconfig/genconfig, flashtool) must not
    # see the ambient parse scratch either.
    monkeypatch.setenv('srctree', str(tmp_path / 'poisoned-checkout'))
    script = "import os; print('SRCTREE=' + repr(os.environ.get('srctree')))"

    result = flash_targets._run_commands('klipper', tmp_path, [[sys.executable, '-c', script]], 30)

    assert result['success'] is True
    assert 'SRCTREE=None' in result['log']


def test_save_flash_target_config_invalidates_kconfig_cache(monkeypatch, tmp_path):
    checkout = _fake_checkout(tmp_path, config_text='CONFIG_MACH_AVR=y\n')
    fake_lib = _CountingKconfigLib()
    monkeypatch.setattr('services.kconfig_io._load_kconfiglib_module', lambda module_path: fake_lib)
    _monkeypatch_state_deps(monkeypatch, checkout, None)

    get_flash_target_state('klipper', str(checkout))
    get_flash_target_state('klipper', str(checkout))
    assert fake_lib.kconfig_calls == 1

    result = save_flash_target_config('klipper', [], str(checkout))
    assert result['available'] is True
    # The save's own state read reuses the cache; the invalidation forces the
    # NEXT request to re-parse.
    get_flash_target_state('klipper', str(checkout))
    assert fake_lib.kconfig_calls == 2, 'cache entry should be invalidated after a save'


def test_get_flash_target_state_passes_help_limit_to_serializer(monkeypatch, tmp_path):
    config_path = tmp_path / '.config'
    config_path.write_text('CONFIG_MACH_AVR=y\n', encoding='utf-8')
    monkeypatch.setattr(
        'services.flash_targets.resolve_flash_target_checkout',
        lambda target, checkout_path=None, **kw: (tmp_path, None),
    )
    monkeypatch.setattr(
        'services.kconfig_io._load_target_kconfig_state',
        lambda target, checkout_path: (object(), _FakeKconf(MACH_AVR='y'), config_path),
    )
    captured = {}

    def fake_serialize(kconfiglib, kconf, help_limit=0):
        captured['help_limit'] = help_limit
        return []

    monkeypatch.setattr('services.kconfig_io._serialize_kconfig_fields', fake_serialize)
    monkeypatch.setattr('services.device_scan.list_usb_serial_devices', lambda: [])
    monkeypatch.setattr('services.device_scan.list_uart_devices', lambda: [])
    monkeypatch.setattr('services.device_scan._dfu_flash_device_candidates', lambda: [])

    get_flash_target_state('klipper', str(tmp_path), help_limit=400)
    assert captured['help_limit'] == 400

    get_flash_target_state('klipper', str(tmp_path))
    assert captured['help_limit'] == 0, 'default keeps the full-help contract'


def test_truncate_help_caps_long_text():
    assert _truncate_help('short', 400) == 'short'
    assert _truncate_help('', 400) == ''
    assert _truncate_help('x' * 500, 400) == 'x' * 400 + '…'
    assert _truncate_help('x' * 400, 400) == 'x' * 400


def test_get_flash_field_help_returns_full_text_for_symbol(monkeypatch, tmp_path):
    full_help = 'FULL HELP ' + 'x' * 500
    node = _FakeMenuNode(help_text=full_help, filename='Kconfig', linenr=42)
    kconf = _FakeKconf(MACH_AVR='y')
    kconf.syms['MACH_AVR'].nodes = [node]

    monkeypatch.setattr(
        'services.flash_targets.resolve_flash_target_checkout',
        lambda target, checkout_path=None, **kw: (tmp_path, None),
    )
    monkeypatch.setattr(
        'services.kconfig_io._load_target_kconfig_state',
        lambda target, checkout_path: (object(), kconf, tmp_path / '.config'),
    )

    result = get_flash_field_help('klipper', 'MACH_AVR', str(tmp_path))

    assert result == {'field_id': 'MACH_AVR', 'help': full_help}
    assert len(result['help']) > 400, 'full help must not be truncated'


def test_get_flash_field_help_resolves_choice_ids(monkeypatch, tmp_path):
    full_help = 'Choice help text'
    node = _FakeMenuNode(help_text=full_help, filename='Kconfig', linenr=42)
    kconf = _FakeKconf(nodes=[node])

    monkeypatch.setattr(
        'services.flash_targets.resolve_flash_target_checkout',
        lambda target, checkout_path=None, **kw: (tmp_path, None),
    )
    monkeypatch.setattr(
        'services.kconfig_io._load_target_kconfig_state',
        lambda target, checkout_path: (object(), kconf, tmp_path / '.config'),
    )

    result = get_flash_field_help('klipper', 'choice:Kconfig:42', str(tmp_path))

    assert result == {'field_id': 'choice:Kconfig:42', 'help': full_help}


def test_get_flash_field_help_returns_empty_for_unknown(monkeypatch, tmp_path):
    kconf = _FakeKconf(MACH_AVR='y')

    monkeypatch.setattr(
        'services.flash_targets.resolve_flash_target_checkout',
        lambda target, checkout_path=None, **kw: (tmp_path, None),
    )
    monkeypatch.setattr(
        'services.kconfig_io._load_target_kconfig_state',
        lambda target, checkout_path: (object(), kconf, tmp_path / '.config'),
    )

    assert get_flash_field_help('klipper', 'NO_SUCH_SYMBOL', str(tmp_path)) == {
        'field_id': 'NO_SUCH_SYMBOL',
        'help': '',
    }
    assert get_flash_field_help('klipper', 'choice:bad', str(tmp_path)) == {
        'field_id': 'choice:bad',
        'help': '',
    }


class _FakeCompleted:
    def __init__(self, returncode: int = 0, stdout: str = '', stderr: str = ''):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _write_bin_artifact(root: Path) -> Path:
    artifact = root / 'out' / 'klipper.bin'
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b'\x00' * 16)
    return artifact


def test_dfu_util_fallback_used_when_make_fails_but_device_listed(monkeypatch, tmp_path):
    artifact = _write_bin_artifact(tmp_path)
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if command[0] == 'make':
            return _FakeCompleted(returncode=1, stderr='make: *** No rule to make target')
        return _FakeCompleted(
            stdout='Found DFU: [0483:df11] ver=2200, devnum=13, cfg=1, alt=0, name="STM32 BOOTLOADER"'
        )

    monkeypatch.setattr('services.flash_targets.subprocess.run', fake_run)

    command, error, log = _resolve_dfu_util_flash_command(tmp_path, '0483:df11', artifact)

    assert command == [
        'dfu-util', '-d', ',0483:df11', '-R', '-a', '0', '-s', '0x08000000:leave', '-D', str(artifact),
    ]
    assert error is None
    assert ['dfu-util', '-l'] in calls


def test_dfu_util_fallback_used_when_make_parses_no_token(monkeypatch, tmp_path):
    artifact = _write_bin_artifact(tmp_path)
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if command[0] == 'make':
            return _FakeCompleted(returncode=0, stdout='make: Nothing to be done for `flash`.')
        return _FakeCompleted(stdout='Found DFU: [0483:df11] ver=2200')

    monkeypatch.setattr('services.flash_targets.subprocess.run', fake_run)

    command, error, log = _resolve_dfu_util_flash_command(tmp_path, '0483:df11', artifact)

    assert command == [
        'dfu-util', '-d', ',0483:df11', '-R', '-a', '0', '-s', '0x08000000:leave', '-D', str(artifact),
    ]
    assert error is None


def test_dfu_util_fallback_uses_kconf_application_address(monkeypatch, tmp_path):
    artifact = _write_bin_artifact(tmp_path)
    (tmp_path / '.config').write_text(
        'CONFIG_MACH_STM32=y\nCONFIG_FLASH_APPLICATION_ADDRESS=0x08004000\n',
        encoding='utf-8',
    )

    def fake_run(command, **kwargs):
        if command[0] == 'make':
            return _FakeCompleted(returncode=1)
        return _FakeCompleted(stdout='Found DFU: [0483:df11] ver=2200')

    monkeypatch.setattr('services.flash_targets.subprocess.run', fake_run)

    command, error, log = _resolve_dfu_util_flash_command(tmp_path, '0483:df11', artifact)

    assert command == [
        'dfu-util', '-d', ',0483:df11', '-R', '-a', '0', '-s', '0x08004000:leave', '-D', str(artifact),
    ]
    assert error is None


def test_dfu_util_fallback_rejects_when_device_not_listed(monkeypatch, tmp_path):
    artifact = _write_bin_artifact(tmp_path)

    def fake_run(command, **kwargs):
        if command[0] == 'make':
            return _FakeCompleted(returncode=1)
        return _FakeCompleted(stdout='No DFU capable USB device available')

    monkeypatch.setattr('services.flash_targets.subprocess.run', fake_run)

    command, error, log = _resolve_dfu_util_flash_command(tmp_path, '0483:df11', artifact)

    assert command is None
    assert error is not None
    assert '0483:df11' in error


def test_dfu_util_fallback_rejects_when_no_artifact(monkeypatch, tmp_path):
    missing_artifact = tmp_path / 'out' / 'missing.bin'
    dfu_util_called = []

    def fake_run(command, **kwargs):
        if command[0] == 'make':
            return _FakeCompleted(returncode=1)
        dfu_util_called.append(command)
        return _FakeCompleted(stdout='Found DFU: [0483:df11]')

    monkeypatch.setattr('services.flash_targets.subprocess.run', fake_run)

    command, error, log = _resolve_dfu_util_flash_command(tmp_path, '0483:df11', missing_artifact)

    assert command is None
    assert error is not None
    # Without an artifact the fallback must not even list devices.
    assert dfu_util_called == []


def test_dfu_util_make_resolution_still_preferred(monkeypatch, tmp_path):
    artifact = _write_bin_artifact(tmp_path)
    calls: list[list[str]] = []

    def fake_run(command, **kwargs):
        calls.append(command)
        if command[0] == 'make':
            return _FakeCompleted(stdout=f'dfu-util -a 0 -R -D {artifact}')
        return _FakeCompleted(stdout='Found DFU: [0483:df11]')

    monkeypatch.setattr('services.flash_targets.subprocess.run', fake_run)

    command, error, log = _resolve_dfu_util_flash_command(tmp_path, '0483:df11', artifact)

    assert command == ['dfu-util', '-a', '0', '-R', '-D', str(artifact)]
    assert error is None
    assert ['dfu-util', '-l'] not in calls


def test_is_dfu_util_success_detects_downloaded_marker():
    assert _is_dfu_util_success(
        ['dfu-util', '-d', ',0483:df11', '-D', 'x.bin'],
        'Download done.\nFile downloaded successfully\n',
    ) is True
    assert _is_dfu_util_success(['dfu-util', '-l'], 'Found DFU: [0483:df11]') is False
    # Katapult's `make flash` rule wraps dfu-util and inherits the same exit
    # 251 "can't detach" quirk; the marker still proves the download completed.
    katapult_make_output = (
        'Download done.\n'
        'File downloaded successfully\n'
        'Submitting leave request...\n'
        "dfu-util: can't detach\n"
        'make: *** [src/stm32/Makefile:65: flash] Error 251\n'
    )
    assert _is_dfu_util_success(['make', 'flash', 'NOSUDO=1'], katapult_make_output, 251) is True
    # make PRINTS 'Error 251' but EXITS 2 (verified): the textual report is
    # the production-real detach evidence, no detach line required.
    assert _is_dfu_util_success(['make', 'flash', 'NOSUDO=1'],
                                'File downloaded successfully\ndfu-util -a 0\nmake: *** [flash] Error 251\n', 2) is True
    # C-L3: the detach-TEXT branch in isolation — rc is neither 251 nor an
    # 'Error 251' report; only "dfu-util: can't detach" proves the quirk.
    assert _is_dfu_util_success(['make', 'flash', 'NOSUDO=1'],
                                'File downloaded successfully\ndfu-util -a 0 -R -D klipper.bin\n'
                                "dfu-util: can't detach\n", 2) is True
    # F1: a marker inside make output with an UNRELATED failure (exit 2 = a
    # build error or a later recipe line) is NOT proof of a completed flash.
    assert _is_dfu_util_success(
        ['make', 'flash', 'NOSUDO=1'],
        'File downloaded successfully\ndfu-util -a 0 -R -D klipper.bin\nmake: *** [Makefile:9: all] Error 2\n',
        2,
    ) is False
    # Nor a stray marker with no exit-code evidence at all.
    assert _is_dfu_util_success(['make', 'flash'], 'File downloaded successfully\ndfu-util -l\n', None) is False
    # Direct dfu-util keeps the blanket tolerance (the guide documents its rc).
    assert _is_dfu_util_success(['dfu-util', '-d', ',0483:df11', '-D', 'x.bin'],
                                'Download done.\nFile downloaded successfully\n', 2) is True
    # The marker alone on a non-dfu-util command is still not proof of a DFU flash.
    assert _is_dfu_util_success(['make', 'flash'], 'File downloaded successfully') is False
    # ...nor is a dfu-util-looking make output without the download marker.
    assert _is_dfu_util_success(['make', 'flash'], "dfu-util: can't detach") is False
    assert _is_dfu_util_success(['dfu-util', '-D', 'x.bin'], 'download failed') is False


def test_plan_flash_flash_job_wraps_commands_with_klipper_service(monkeypatch, tmp_path):
    checkout = tmp_path / 'klipper'
    checkout.mkdir()
    (checkout / '.config').write_text('CONFIG_MACH_STM32=y\n', encoding='utf-8')

    monkeypatch.setattr(flash_targets, 'resolve_flash_target_checkout', lambda target, path=None, **kw: (checkout, None))
    monkeypatch.setattr(flash_targets, 'get_flash_target_state', lambda target, path, **kwargs: {
        'flash_supported': True,
        'flash_reason': None,
        'flash_method_candidates': [{
            'value': _FLASH_METHOD_MAKE_FLASH,
            'label': 'make flash',
            'supported': True,
            'device_required': False,
        }],
        'flash_device_candidates': [],
        'default_flash_method': _FLASH_METHOD_MAKE_FLASH,
        'default_flash_device': '',
    })
    monkeypatch.setattr('services.klipper_rpc.klipper_service_stop_command', lambda: ['sudo', '-n', 'systemctl', 'stop', 'klipper'])
    monkeypatch.setattr('services.klipper_rpc.klipper_service_start_command', lambda: ['sudo', '-n', 'systemctl', 'start', 'klipper'])
    monkeypatch.setattr('services.klipper_rpc.klipper_service_can_control', lambda: True)

    planned = plan_flash_flash_job('klipper', str(checkout))

    assert planned['immediate'] is False
    assert planned['commands'][0] == ['sudo', '-n', 'systemctl', 'stop', 'klipper']
    assert planned['cleanup_commands'] == [['sudo', '-n', 'systemctl', 'start', 'klipper']]


def test_plan_flash_flash_job_skips_klipper_stop_for_dfu_util(monkeypatch, tmp_path):
    checkout = tmp_path / 'klipper'
    checkout.mkdir()
    (checkout / '.config').write_text('CONFIG_MACH_STM32=y\n', encoding='utf-8')

    monkeypatch.setattr(flash_targets, 'resolve_flash_target_checkout', lambda target, path=None, **kw: (checkout, None))
    monkeypatch.setattr(flash_targets, 'get_flash_target_state', lambda target, path, **kwargs: {
        'flash_supported': True,
        'flash_reason': None,
        'flash_method_candidates': [{
            'value': _FLASH_METHOD_DFU_UTIL,
            'label': 'dfu-util',
            'supported': True,
            'device_required': True,
            'default_device': '0483:df11',
        }],
        'flash_device_candidates': [{'value': '0483:df11', 'label': 'STM32 DFU device: 0483:df11'}],
        'default_flash_method': _FLASH_METHOD_DFU_UTIL,
        'default_flash_device': '0483:df11',
    })
    monkeypatch.setattr(flash_targets, '_resolve_dfu_util_flash_command', lambda *args: (
        ['dfu-util', '-d', ',0483:df11', '-D', 'x.bin'], None, '',
    ))
    monkeypatch.setattr('services.klipper_rpc.klipper_service_stop_command', lambda: ['sudo', '-n', 'systemctl', 'stop', 'klipper'])
    monkeypatch.setattr('services.klipper_rpc.klipper_service_can_control', lambda: True)

    planned = plan_flash_flash_job('klipper', str(checkout))

    assert planned['immediate'] is False
    # dfu-util talks to a separate USB interface; klipper must NOT be stopped.
    assert all(command[0] != 'sudo' for command in planned['commands'])
    assert planned['cleanup_commands'] == []


def test_plan_flash_flash_job_skips_klipper_stop_for_usb_id_make_flash(monkeypatch, tmp_path):
    checkout = tmp_path / 'klipper'
    checkout.mkdir()
    (checkout / '.config').write_text('CONFIG_MACH_RPXXXX=y\n', encoding='utf-8')

    monkeypatch.setattr(flash_targets, 'resolve_flash_target_checkout', lambda target, path=None, **kw: (checkout, None))
    monkeypatch.setattr(flash_targets, 'get_flash_target_state', lambda target, path, **kwargs: {
        'flash_supported': True,
        'flash_reason': None,
        'flash_method_candidates': [{
            'value': _FLASH_METHOD_MAKE_FLASH,
            'label': 'make flash',
            'supported': True,
            'device_required': True,
            'default_device': '2e8a:0003',
        }],
        'flash_device_candidates': [{'value': '2e8a:0003', 'label': 'RP2040 bootloader: 2e8a:0003'}],
        'default_flash_method': _FLASH_METHOD_MAKE_FLASH,
        'default_flash_device': '2e8a:0003',
    })
    monkeypatch.setattr('services.klipper_rpc.klipper_service_stop_command', lambda: ['sudo', '-n', 'systemctl', 'stop', 'klipper'])
    monkeypatch.setattr('services.klipper_rpc.klipper_service_can_control', lambda: True)

    planned = plan_flash_flash_job('klipper', str(checkout))

    assert planned['immediate'] is False
    # RP2040 bootrom is a separate USB interface; no klipper stop needed.
    assert all(command[0] != 'sudo' for command in planned['commands'])
    assert planned['cleanup_commands'] == []


def test_plan_flash_flash_job_fails_fast_when_klipper_active_but_no_sudo(monkeypatch, tmp_path):
    checkout = tmp_path / 'klipper'
    checkout.mkdir()
    (checkout / '.config').write_text('CONFIG_MACH_STM32=y\n', encoding='utf-8')

    monkeypatch.setattr(flash_targets, 'resolve_flash_target_checkout', lambda target, path=None, **kw: (checkout, None))
    monkeypatch.setattr(flash_targets, 'get_flash_target_state', lambda target, path, **kwargs: {
        'flash_supported': True,
        'flash_reason': None,
        'flash_method_candidates': [{
            'value': _FLASH_METHOD_MAKE_FLASH,
            'label': 'make flash',
            'supported': True,
            'device_required': True,
            'default_device': '/dev/serial/by-id/usb-Klipper_stm32f042x6-if00',
        }],
        'flash_device_candidates': [],
        'default_flash_method': _FLASH_METHOD_MAKE_FLASH,
        'default_flash_device': '/dev/serial/by-id/usb-Klipper_stm32f042x6-if00',
    })
    monkeypatch.setattr('services.klipper_rpc.klipper_service_stop_command', lambda: ['sudo', '-n', 'systemctl', 'stop', 'klipper'])
    monkeypatch.setattr('services.klipper_rpc.klipper_service_can_control', lambda: False)

    planned = plan_flash_flash_job('klipper', str(checkout))

    assert planned['immediate'] is True
    assert planned['result']['success'] is False
    assert 'passwordless sudo' in planned['result']['error']


def test_plan_flash_flash_job_skips_klipper_service_when_inactive(monkeypatch, tmp_path):
    checkout = tmp_path / 'klipper'
    checkout.mkdir()
    (checkout / '.config').write_text('CONFIG_MACH_STM32=y\n', encoding='utf-8')

    monkeypatch.setattr(flash_targets, 'resolve_flash_target_checkout', lambda target, path=None, **kw: (checkout, None))
    monkeypatch.setattr(flash_targets, 'get_flash_target_state', lambda target, path, **kwargs: {
        'flash_supported': True,
        'flash_reason': None,
        'flash_method_candidates': [{
            'value': _FLASH_METHOD_MAKE_FLASH,
            'label': 'make flash',
            'supported': True,
            'device_required': False,
        }],
        'flash_device_candidates': [],
        'default_flash_method': _FLASH_METHOD_MAKE_FLASH,
        'default_flash_device': '',
    })
    monkeypatch.setattr('services.klipper_rpc.klipper_service_stop_command', lambda: None)

    planned = plan_flash_flash_job('klipper', str(checkout))

    assert planned['immediate'] is False
    assert planned['commands'][0][0] == 'make'
    assert planned['cleanup_commands'] == []


def test_flash_flash_target_runs_cleanup_after_main_commands(monkeypatch, tmp_path):
    """The synchronous flash path must run cleanup (klipper start) even on
    success, mirroring the job runner — otherwise the legacy /firmware/flash
    route stops Klipper and never restarts it."""
    checkout = tmp_path / 'klipper'
    checkout.mkdir()
    (checkout / '.config').write_text('CONFIG_MACH_STM32=y\n', encoding='utf-8')
    (checkout / 'Makefile').write_text('all:\n\t@true\nflash:\n\t@true\n', encoding='utf-8')
    (checkout / 'src').mkdir()

    ran_cleanup: list[list[str]] = []

    def fake_run(target, checkout_path, commands, timeout, **kwargs):
        return {
            'success': True,
            'error': None,
            'log': '$ make flash',
            'returncode': 0,
        }

    def fake_subprocess_run(command, **kwargs):
        ran_cleanup.append(command)
        return type('Completed', (), {'returncode': 0, 'stdout': '', 'stderr': ''})()

    monkeypatch.setattr(
        'services.flash_targets.resolve_flash_target_checkout',
        # **kw: read paths pass persist=False (PR #48 B-01 read-path fix).
        lambda target, checkout_path=None, **kw: (checkout, None),
    )
    monkeypatch.setattr(
        'services.flash_targets.get_flash_target_state',
        lambda target, checkout_path=None, **kwargs: {
            'flash_supported': True,
            'flash_reason': None,
            'default_flash_device': '',
            'default_flash_method': _FLASH_METHOD_MAKE_FLASH,
            'flash_device_candidates': [],
            'flash_method_candidates': [{
                'value': _FLASH_METHOD_MAKE_FLASH,
                'label': 'make flash',
                'supported': True,
                'device_required': True,
                'default_device': '/dev/serial/by-id/usb-test',
            }],
        },
    )
    monkeypatch.setattr('services.flash_targets._run_commands', fake_run)
    monkeypatch.setattr(
        'services.klipper_rpc.klipper_service_stop_command',
        lambda: ['sudo', '-n', 'systemctl', 'stop', 'klipper'],
    )
    monkeypatch.setattr('services.klipper_rpc.klipper_service_start_command',
                        lambda: ['sudo', '-n', 'systemctl', 'start', 'klipper'])
    monkeypatch.setattr('services.klipper_rpc.klipper_service_can_control', lambda: True)
    monkeypatch.setattr('services.flash_targets.subprocess.run', fake_subprocess_run)

    result = flash_flash_target('klipper', str(checkout), '/dev/serial/by-id/usb-test', _FLASH_METHOD_MAKE_FLASH)

    assert result['success'] is True
    assert ran_cleanup == [['sudo', '-n', 'systemctl', 'start', 'klipper']]


# ---------------------------------------------------------------------------
# Phase 1 — print guard: EVERY flash method is blocked while a print is
# active (printing or paused). An unreadable print state is NOT a fake
# "not printing" — it proceeds, honestly.
# ---------------------------------------------------------------------------

_NOT_PRINTING_STATUS = {
    'is_printing': False,
    'print_state': 'standby',
    'print_filename': None,
}


@pytest.fixture(autouse=True)
def _stub_moonraker_print_status(monkeypatch):
    """No test may fire a real Moonraker HTTP call from the plan path.

    tests/conftest.py has no network guard and the print check now runs on
    EVERY plan call, so an unstubbed module would hit :7125 for real.
    """
    monkeypatch.setattr(
        'services.moonraker_status._query_moonraker_print_status',
        lambda *args, **kwargs: dict(_NOT_PRINTING_STATUS),
    )


def _stub_plan_target(monkeypatch, tmp_path, method=_FLASH_METHOD_MAKE_FLASH, device=''):
    """Stub checkout + state so plan_flash_flash_job can build a make-flash plan."""
    checkout = tmp_path / 'klipper'
    checkout.mkdir()
    (checkout / '.config').write_text('CONFIG_MACH_STM32=y\n', encoding='utf-8')

    state_calls = []

    def fake_state(target, path, **kwargs):
        state_calls.append(path)
        return {
            'flash_supported': True,
            'flash_reason': None,
            'flash_method_candidates': [{
                'value': method,
                'label': method,
                'supported': True,
                'device_required': bool(device),
                'default_device': device,
            }],
            'flash_device_candidates': [],
            'default_flash_method': method,
            'default_flash_device': device,
        }

    monkeypatch.setattr(flash_targets, 'resolve_flash_target_checkout',
                        lambda target, path=None, **kw: (checkout, None))
    monkeypatch.setattr(flash_targets, 'get_flash_target_state', fake_state)
    monkeypatch.setattr('services.klipper_rpc.klipper_service_stop_command', lambda: None)
    return checkout, state_calls


def test_plan_blocks_every_flash_while_printing(monkeypatch, tmp_path):
    checkout, state_calls = _stub_plan_target(monkeypatch, tmp_path)
    monkeypatch.setattr('services.moonraker_status._query_moonraker_print_status',
                        lambda *a, **k: {'is_printing': True, 'print_state': 'printing',
                                         'print_filename': 'part.gcode'})

    planned = plan_flash_flash_job('klipper', str(checkout))

    assert planned['immediate'] is True
    assert planned['result']['success'] is False
    assert 'print is active' in planned['result']['error'].lower()
    assert 'printing' in planned['result']['error']
    # The guard bails before the expensive Kconfig state read.
    assert state_calls == []


def test_plan_blocks_every_flash_while_paused(monkeypatch, tmp_path):
    checkout, _ = _stub_plan_target(monkeypatch, tmp_path)
    monkeypatch.setattr('services.moonraker_status._query_moonraker_print_status',
                        lambda *a, **k: {'is_printing': True, 'print_state': 'paused',
                                         'print_filename': 'part.gcode'})

    planned = plan_flash_flash_job('klipper', str(checkout))

    assert planned['immediate'] is True
    assert planned['result']['success'] is False
    assert 'paused' in planned['result']['error']


def test_plan_blocks_printing_even_for_dfu_util(monkeypatch, tmp_path):
    """D2: no bench carve-out — the Pi is inside the printer, so DFU while
    printing is blocked too."""
    checkout, _ = _stub_plan_target(monkeypatch, tmp_path,
                                    method=_FLASH_METHOD_DFU_UTIL, device='0483:df11')
    monkeypatch.setattr('services.moonraker_status._query_moonraker_print_status',
                        lambda *a, **k: {'is_printing': True, 'print_state': 'printing',
                                         'print_filename': None})

    planned = plan_flash_flash_job('klipper', str(checkout), '0483:df11', _FLASH_METHOD_DFU_UTIL)

    assert planned['immediate'] is True
    assert planned['result']['success'] is False


def test_plan_proceeds_when_print_state_is_unknown(monkeypatch, tmp_path):
    checkout, _ = _stub_plan_target(monkeypatch, tmp_path)
    monkeypatch.setattr('services.moonraker_status._query_moonraker_print_status',
                        lambda *a, **k: {'is_printing': False, 'print_state': 'unknown',
                                         'print_filename': None})

    planned = plan_flash_flash_job('klipper', str(checkout))

    assert planned['immediate'] is False
    assert planned['commands'][0][0] == 'make'
    assert any('print state could not be read' in w for w in planned['plan_warnings'])


def test_plan_proceeds_when_moonraker_unreachable(monkeypatch, tmp_path):
    checkout, _ = _stub_plan_target(monkeypatch, tmp_path)
    monkeypatch.setattr('services.moonraker_status._query_moonraker_print_status',
                        lambda *a, **k: {'is_printing': False, 'print_state': None,
                                         'print_filename': None})

    planned = plan_flash_flash_job('klipper', str(checkout))

    assert planned['immediate'] is False
    assert any('print state could not be read' in w for w in planned['plan_warnings'])


def test_plan_warns_and_proceeds_when_moonraker_requires_auth(monkeypatch, tmp_path):
    """F2: a 401 (moonraker_auth_required) must NOT be a silent no-op."""
    checkout, _ = _stub_plan_target(monkeypatch, tmp_path)
    monkeypatch.setattr('services.moonraker_status._query_moonraker_print_status',
                        lambda *a, **k: {'is_printing': False, 'print_state': 'unknown',
                                         'print_filename': None, 'moonraker_auth_required': True})

    planned = plan_flash_flash_job('klipper', str(checkout))

    assert planned['immediate'] is False
    assert any('print state could not be read' in w for w in planned['plan_warnings'])


def test_plan_print_query_uses_short_timeout(monkeypatch, tmp_path):
    """A blackholed :7125 must not add seconds to every flash POST."""
    checkout, _ = _stub_plan_target(monkeypatch, tmp_path)
    seen = {}

    def fake_query(*args, **kwargs):
        seen.update(kwargs)
        return dict(_NOT_PRINTING_STATUS)

    monkeypatch.setattr('services.moonraker_status._query_moonraker_print_status', fake_query)

    plan_flash_flash_job('klipper', str(checkout))

    assert seen.get('timeout') == 1.0


def test_sync_flash_blocks_while_printing_without_running_commands(monkeypatch, tmp_path):
    """The legacy sync twin shares the planner — it must block identically and
    never reach the command executor."""
    checkout, _ = _stub_plan_target(monkeypatch, tmp_path)
    ran = []
    monkeypatch.setattr(flash_targets, '_run_commands',
                        lambda *a, **k: ran.append(a) or {'success': True, 'log': ''})
    monkeypatch.setattr('services.moonraker_status._query_moonraker_print_status',
                        lambda *a, **k: {'is_printing': True, 'print_state': 'printing',
                                         'print_filename': None})

    result = flash_flash_target('klipper', str(checkout))

    assert result['success'] is False
    assert 'print is active' in result['error'].lower()
    assert ran == []


def test_print_guard_value_classifies_readability():
    assert device_scan._print_guard_value(
        {'is_printing': True, 'print_state': 'printing'}) == 'printing'
    assert device_scan._print_guard_value(
        {'is_printing': True, 'print_state': 'paused'}) == 'printing'
    assert device_scan._print_guard_value(
        {'is_printing': False, 'print_state': 'standby'}) == 'ok'
    assert device_scan._print_guard_value(
        {'is_printing': False, 'print_state': 'complete'}) == 'ok'
    assert device_scan._print_guard_value(
        {'is_printing': False, 'print_state': 'unknown'}) == 'unreadable'
    assert device_scan._print_guard_value(
        {'is_printing': False, 'print_state': None}) == 'unreadable'
    assert device_scan._print_guard_value(
        {'is_printing': False, 'print_state': 'standby', 'moonraker_auth_required': True}) == 'unreadable'


def test_print_recheck_aborts_when_a_print_started_after_confirmation(monkeypatch):
    monkeypatch.setattr('services.moonraker_status._query_moonraker_print_status',
                        lambda *a, **k: {'is_printing': True, 'print_state': 'printing',
                                         'print_filename': 'p.gcode'})

    error, log = device_scan._print_recheck_before_stop()

    assert error is not None and 'print started' in error
    assert log is None


def test_print_recheck_logs_the_blind_proceed(monkeypatch):
    monkeypatch.setattr('services.moonraker_status._query_moonraker_print_status',
                        lambda *a, **k: {'is_printing': False, 'print_state': 'unknown',
                                         'print_filename': None})

    error, log = device_scan._print_recheck_before_stop()

    assert error is None
    assert log is not None and 'could not be read' in log


def test_print_recheck_is_silent_when_the_state_is_readable(monkeypatch):
    monkeypatch.setattr('services.moonraker_status._query_moonraker_print_status',
                        lambda *a, **k: dict(_NOT_PRINTING_STATUS))

    assert device_scan._print_recheck_before_stop() == (None, None)


def test_sync_run_commands_aborts_klipper_stop_when_a_print_started(monkeypatch, tmp_path):
    """The legacy sync twin re-checks before the stop command too."""
    ran = []
    monkeypatch.setattr('services.flash_targets.subprocess.run',
                        lambda command, **kwargs: ran.append(command) or _FakeCompleted(returncode=0, stdout=''))
    monkeypatch.setattr('services.moonraker_status._query_moonraker_print_status',
                        lambda *a, **k: {'is_printing': True, 'print_state': 'printing',
                                         'print_filename': 'p.gcode'})

    result = flash_targets._run_commands(
        'klipper', tmp_path,
        [['sudo', '-n', 'systemctl', 'stop', 'klipper'], ['make', '-j1']], timeout=30)

    assert result['success'] is False
    assert 'print started' in result['error']
    assert ran == []


def test_sync_run_commands_records_the_blind_stop(monkeypatch, tmp_path):
    ran = []
    monkeypatch.setattr('services.flash_targets.subprocess.run',
                        lambda command, **kwargs: ran.append(command) or _FakeCompleted(returncode=0, stdout='ok'))
    monkeypatch.setattr('services.moonraker_status._query_moonraker_print_status',
                        lambda *a, **k: {'is_printing': False, 'print_state': 'unknown',
                                         'print_filename': None})

    result = flash_targets._run_commands(
        'klipper', tmp_path,
        [['sudo', '-n', 'systemctl', 'stop', 'klipper']], timeout=30)

    assert result['success'] is True
    assert ran and 'could not be read' in result['log']


def test_is_klipper_stop_command_matches_only_klipper_stops():
    assert device_scan._is_klipper_stop_command(['sudo', '-n', 'systemctl', 'stop', 'klipper']) is True
    # KWC_KLIPPER_SERVICE overrides (e.g. 'klipper.service') must not
    # silently disable the pre-stop recheck.
    assert device_scan._is_klipper_stop_command(['sudo', '-n', 'systemctl', 'stop', 'klipper.service']) is True
    assert device_scan._is_klipper_stop_command(['sudo', '-n', 'systemctl', 'start', 'klipper']) is False
    assert device_scan._is_klipper_stop_command(['systemctl', 'stop', 'mainsail']) is False
    assert device_scan._is_klipper_stop_command(['python3', 'scripts/flashtool.py', '-f', 'x.bin']) is False


def test_state_surfaces_the_print_guard_value(monkeypatch, tmp_path):
    """F2: the flash dialog branches on the state response's print_guard."""
    config_path = tmp_path / '.config'
    config_path.write_text('CONFIG_MACH_AVR=y\n', encoding='utf-8')
    monkeypatch.setattr(
        'services.flash_targets.resolve_flash_target_checkout',
        lambda target, checkout_path=None, **kw: (tmp_path, None),
    )
    monkeypatch.setattr(
        'services.kconfig_io._load_target_kconfig_state',
        lambda target, checkout_path: (object(), _FakeKconf(MACH_AVR='y'), config_path),
    )
    monkeypatch.setattr('services.kconfig_io._serialize_kconfig_fields', lambda kconfiglib, kconf, help_limit=0: [])

    assert get_flash_target_state('klipper', str(tmp_path), include_print_guard=True)['print_guard'] == 'ok'

    monkeypatch.setattr('services.moonraker_status._query_moonraker_print_status',
                        lambda *a, **k: {'is_printing': False, 'print_state': 'unknown',
                                         'print_filename': None})
    assert get_flash_target_state('klipper', str(tmp_path), include_print_guard=True)['print_guard'] == 'unreadable'

    monkeypatch.setattr('services.moonraker_status._query_moonraker_print_status',
                        lambda *a, **k: {'is_printing': True, 'print_state': 'printing',
                                         'print_filename': 'p.gcode'})
    assert get_flash_target_state('klipper', str(tmp_path), include_print_guard=True)['print_guard'] == 'printing'

    # r2-03 lock: opt-OUT means NO Moonraker round trip for preview/save/legacy.
    def explode(*args, **kwargs):
        raise AssertionError('state reads without include_print_guard must not query Moonraker')
    monkeypatch.setattr('services.moonraker_status._query_moonraker_print_status', explode)
    assert 'print_guard' not in get_flash_target_state('klipper', str(tmp_path))
    assert 'print_guard' not in get_flash_target_state('klipper', str(tmp_path), print_status={})


# ---------------------------------------------------------------------------
# Phase 2 — device `mode` on scan candidates (display-only).
#
# mode is set where candidate dicts are BUILT (parsers), never in the
# filters. Unknown means the key is ABSENT — no literal "unknown" string.
# ---------------------------------------------------------------------------

def test_serial_device_mode_classifies_by_id_manufacturer():
    assert _serial_device_mode('/dev/serial/by-id/usb-Klipper_stm32f042x6-if00') == 'app'
    assert _serial_device_mode('/dev/serial/by-id/usb-katapult_stm32f042x6-if00') == 'bootloader'
    assert _serial_device_mode('/dev/serial/by-id/usb-canboot_stm32f042x6-if00') == 'bootloader'
    assert _serial_device_mode('/dev/serial/by-id/usb-1a86_USB_Serial-if00-port0') is None
    assert _serial_device_mode('/dev/ttyS0') is None
    assert _serial_device_mode('') is None


def test_serial_candidates_carry_mode_from_by_id_name(monkeypatch):
    monkeypatch.setattr(
        'services.device_scan.list_usb_serial_devices',
        lambda: [
            {'path': '/dev/ttyACM0', 'by_id': '/dev/serial/by-id/usb-Klipper_rp2040_ABC-if00', 'description': ''},
            {'path': '/dev/ttyACM1', 'by_id': '/dev/serial/by-id/usb-katapult_stm32f042x6-if00', 'description': ''},
        ],
    )
    monkeypatch.setattr('services.device_scan.list_uart_devices', lambda: [])

    candidates = device_scan._serial_flash_device_candidates()

    assert [c.get('mode') for c in candidates] == ['app', 'bootloader']


def test_dfu_util_parser_marks_bootloader_mode():
    output = 'Found DFU: [0483:df11] ver=2200, devnum=8, cfg=1, intf=0, path="1-1", alt=0, name="@Internal Flash", serial="ABC"'

    candidates = _parse_dfu_util_flash_candidates(output)

    assert len(candidates) == 1
    assert candidates[0]['value'] == '0483:df11'
    assert candidates[0]['mode'] == 'bootloader'


def test_lsusb_parser_marks_bootloader_mode():
    output = (
        'Bus 001 Device 005: ID 2e8a:0003 Raspberry Pi RP2 Boot\n'
        'Bus 001 Device 006: ID 0483:df11 STMicroelectronics STM Device in DFU Mode\n'
    )

    candidates = _parse_lsusb_flash_candidates(output)

    assert {c['value'] for c in candidates} == {'2e8a:0003', '0483:df11'}
    assert all(c['mode'] == 'bootloader' for c in candidates)


def test_can_parser_mode_from_application_string(monkeypatch, tmp_path):
    script = tmp_path / 'flashtool.py'
    script.write_text('#!/usr/bin/env python3\n', encoding='utf-8')
    monkeypatch.setattr(
        'services.device_scan._run_optional_text_command',
        lambda command, timeout=5: (
            'Detected UUID: aabbccddeeff, Application: Klipper\n'
            'Detected UUID: 112233445566, Application: Katapult\n'
            'Detected UUID: 665544332211, Application: Unknown\n'
            'Detected UUID: feedfacebeef\n'
        ),
    )

    candidates = _katapult_can_flash_device_candidates(script)

    modes = {c['value']: c.get('mode') for c in candidates}
    assert modes == {
        'aabbccddeeff': 'app',
        '112233445566': 'bootloader',
        '665544332211': None,  # key absent for unknown
        'feedfacebeef': None,
    }
    for value in ('665544332211', 'feedfacebeef'):
        assert 'mode' not in next(c for c in candidates if c['value'] == value)
    # F5: an OLD tool omitting the Application field reads as Unknown in the
    # label - never a default claim of Katapult (which would fake 'bootloader'
    # mode and suppress the frontend's Katapult notice).
    labels = {c['value']: c['label'] for c in candidates}
    assert 'Unknown' in labels['feedfacebeef']
    assert 'Katapult' not in labels['feedfacebeef']


def test_katapult_builder_carries_non_default_interface_in_value(monkeypatch, tmp_path):
    """A-L2 wiring pin (PR #55 round 3, L-2): the KATAPULT builder's
    non-default-interface leg. The config builder's can1 leg is pinned
    separately; without this, reverting the builder's _can_candidate_value
    call back to a bare uuid would keep the whole suite green."""
    script = tmp_path / 'flashtool.py'
    script.write_text('#!/usr/bin/env python3\n', encoding='utf-8')
    captured = []

    def fake_run(command, timeout=5):
        captured.append(command)
        return 'Detected UUID: aabbccddeeff, Application: Klipper\n'

    monkeypatch.setattr('services.device_scan._run_optional_text_command', fake_run)

    candidates = _katapult_can_flash_device_candidates(script, interface='can1')

    assert captured and captured[0][2:4] == ['-i', 'can1']
    assert candidates[0]['value'] == 'can1:aabbccddeeff'
    assert candidates[0]['interface'] == 'can1'


def test_safe_enumeration_carries_non_default_interface_in_value(monkeypatch):
    """A-L2 wiring pin (PR #55 round 3, L-2): the SAFE-ENUMERATION leg on a
    non-default bus — probe candidates must carry can1:<uuid> so the plan
    flashes the configured bus, never the can0 default."""
    monkeypatch.setattr(
        device_scan, 'query_canbus_uuids',
        lambda interface='can0': {
            'uuids': ['f3cc6f667348'],
            'applications': {'f3cc6f667348': 'Klipper'},
            'interface': interface,
            'error': None,
        },
    )
    candidates = device_scan._safe_can_device_candidates('can1')
    assert candidates[0]['value'] == 'can1:f3cc6f667348'
    assert candidates[0]['interface'] == 'can1'
    assert candidates[0]['mode'] == 'app'


def test_scan_forwards_mode_from_dynamic_candidates(monkeypatch, tmp_path):
    """The rebuild sites must forward `mode` or the parsers' work is dropped."""
    monkeypatch.setattr(
        'services.flash_targets.resolve_flash_target_checkout',
        lambda target, checkout_path=None, **kw: (tmp_path, None),
    )
    monkeypatch.setattr(
        'services.kconfig_io._load_target_kconfig_state',
        lambda target, checkout_path: (object(), _FakeKconf(MACH_STM32='y'), tmp_path / '.config'),
    )
    monkeypatch.setattr('services.kconfig_io._serialize_kconfig_fields', lambda kconfiglib, kconf, help_limit=0: [])
    monkeypatch.setattr(
        'services.device_scan._dfu_flash_device_candidates',
        lambda: [{'value': '0483:df11', 'label': 'DFU device: 0483:df11', 'transport': 'usb_id', 'mode': 'bootloader'}],
    )
    monkeypatch.setattr(
        'services.device_scan._rp2040_usb_flash_device_candidates',
        lambda: [{'value': '2e8a:0003', 'label': 'RP2040 (RP2 Boot)', 'transport': 'usb_id', 'mode': 'bootloader'}],
    )
    monkeypatch.setattr('services.device_scan.list_usb_serial_devices', lambda: [])
    monkeypatch.setattr('services.device_scan.list_uart_devices', lambda: [])

    result = scan_flash_target_devices('katapult', str(tmp_path), force_refresh=True)

    modes = {c['value']: c.get('mode') for c in result['candidates']}
    assert modes['0483:df11'] == 'bootloader'
    # F10 lock: the rp2040 list must actually be forwarded (was stubbed [] everywhere).
    assert modes['2e8a:0003'] == 'bootloader'


# ---------------------------------------------------------------------------
# Phase 3 — success markers: the planner attaches them to flashtool upload
# commands only; both executors (job runner + sync) refuse to go green on
# exit 0 alone.
# ---------------------------------------------------------------------------

def _flashtool_plan(monkeypatch, tmp_path, device, *, bridge_supported=True, can_interfaces=None):
    artifacts_dir = tmp_path / 'out'
    artifacts_dir.mkdir(exist_ok=True)
    (artifacts_dir / 'klipper.bin').write_bytes(b'bin')
    script_path = tmp_path / 'scripts' / 'flashtool.py'
    script_path.parent.mkdir(exist_ok=True)
    script_text = '#!/usr/bin/env python3\n'
    if bridge_supported:
        script_text += 'is_usb_can_bridge = True\n'
    script_path.write_text(script_text, encoding='utf-8')

    monkeypatch.setattr(
        'services.flash_targets.resolve_flash_target_checkout',
        lambda target, checkout_path=None, **kw: (tmp_path, None),
    )
    monkeypatch.setattr(
        'services.flash_targets.get_flash_target_state',
        lambda target, checkout_path=None, **kwargs: {
            'flash_supported': True,
            'flash_reason': None,
            'default_flash_device': '',
            'default_flash_method': _FLASH_METHOD_FLASHTOOL,
            'flash_device_candidates': [],
            'flash_method_candidates': [{
                'value': _FLASH_METHOD_FLASHTOOL,
                'device_required': True,
                'default_device': '',
            }],
        },
    )
    monkeypatch.setattr('services.klipper_rpc.klipper_service_stop_command', lambda: None)
    if can_interfaces is None:
        can_interfaces = [{'name': 'can0', 'state': 'up', 'bitrate': 500000}]
    monkeypatch.setattr('services.device_scan.list_can_interfaces', lambda: can_interfaces)

    return plan_flash_flash_job('klipper', str(tmp_path), device, _FLASH_METHOD_FLASHTOOL)


def test_plan_attaches_upload_marker_to_can_flashtool_command(monkeypatch, tmp_path):
    planned = _flashtool_plan(monkeypatch, tmp_path, 'aabbccddeeff')

    upload = planned['commands'][-1]
    assert upload[0] == 'python3' and '-f' in upload
    assert planned['success_markers'] == {' '.join(upload): ['Write complete']}


def test_plan_uses_the_configured_interface_for_a_prefixed_can_device(monkeypatch, tmp_path):
    # A-L2 end-to-end: a 'can1:<uuid>' candidate value must plan with
    # `-i can1` — bare-uuid candidates silently flashed can0 for can1 nodes.
    planned = _flashtool_plan(
        monkeypatch, tmp_path, 'can1:cafe00000000',
        can_interfaces=[{'name': 'can1', 'state': 'up', 'bitrate': 500000}],
    )

    upload = planned['commands'][-1]
    assert upload == [
        'python3', str(tmp_path / 'scripts' / 'flashtool.py'),
        '-i', 'can1', '-f', str(tmp_path / 'out' / 'klipper.bin'),
        '-u', 'cafe00000000',
    ]


def test_plan_attaches_upload_marker_to_serial_flashtool_command(monkeypatch, tmp_path):
    planned = _flashtool_plan(monkeypatch, tmp_path, '/dev/serial/by-id/usb-Klipper_x-if00')

    upload = planned['commands'][-1]
    assert upload[0] == 'python3' and '-d' in upload
    assert planned['success_markers'] == {' '.join(upload): ['Write complete']}


def test_plan_make_flash_carries_no_success_markers(monkeypatch, tmp_path):
    checkout, _ = _stub_plan_target(monkeypatch, tmp_path, method=_FLASH_METHOD_MAKE_FLASH)

    planned = plan_flash_flash_job('klipper', str(checkout))

    assert planned['immediate'] is False
    assert planned['success_markers'] == {}


def test_plan_dfu_util_carries_no_success_markers(monkeypatch, tmp_path):
    checkout, _ = _stub_plan_target(monkeypatch, tmp_path,
                                    method=_FLASH_METHOD_DFU_UTIL, device='0483:df11')
    monkeypatch.setattr(
        'services.flash_targets._resolve_dfu_util_flash_command',
        lambda *args: (['dfu-util', '-d', ',0483:df11', '-D', 'x.bin'], None, ''),
    )

    planned = plan_flash_flash_job('klipper', str(checkout), '0483:df11', _FLASH_METHOD_DFU_UTIL)

    assert planned['immediate'] is False
    assert planned['success_markers'] == {}


def test_run_commands_fails_on_exit_zero_without_marker(monkeypatch, tmp_path):
    command = ['python3', 'scripts/flashtool.py', '-i', 'can0', '-f', 'klipper.bin', '-u', 'aabbccddeeff']
    monkeypatch.setattr(
        'services.flash_targets.subprocess.run',
        lambda *a, **k: _FakeCompleted(returncode=0, stdout='Device is not Katapult, exiting...\n'),
    )

    result = flash_targets._run_commands(
        'klipper', tmp_path, [command], timeout=30,
        success_markers={' '.join(command): ['Write complete']},
    )

    assert result['success'] is False
    assert 'did not confirm success' in result['error']


def test_run_commands_passes_on_exit_zero_with_marker(monkeypatch, tmp_path):
    command = ['python3', 'scripts/flashtool.py', '-i', 'can0', '-f', 'klipper.bin', '-u', 'aabbccddeeff']
    monkeypatch.setattr(
        'services.flash_targets.subprocess.run',
        lambda *a, **k: _FakeCompleted(returncode=0, stdout='Programming Complete\nWrite complete: 128 pages\n'),
    )

    result = flash_targets._run_commands(
        'klipper', tmp_path, [command], timeout=30,
        success_markers={' '.join(command): ['Write complete']},
    )

    assert result['success'] is True


def test_sync_flash_forwards_success_markers_to_executor(monkeypatch, tmp_path):
    planned = _flashtool_plan(monkeypatch, tmp_path, 'aabbccddeeff')
    received = {}

    def fake_run(t, checkout_path, commands, timeout, **kwargs):
        received['success_markers'] = kwargs.get('success_markers')
        return {'target': t, 'success': True, 'error': None, 'log': '', 'returncode': 0}

    monkeypatch.setattr('services.flash_targets._run_commands', fake_run)

    flash_flash_target('klipper', str(tmp_path), 'aabbccddeeff', _FLASH_METHOD_FLASHTOOL)

    assert received['success_markers'] == planned['success_markers']
    assert received['success_markers'], 'marker map must reach the sync executor'


# ---------------------------------------------------------------------------
# Phase 4 — wiring matrix: CAN iface precheck, old-Katapult warn gate,
# UART app-mode entry command.
# ---------------------------------------------------------------------------

def test_plan_fails_when_can_interface_is_missing(monkeypatch, tmp_path):
    planned = _flashtool_plan(monkeypatch, tmp_path, 'aabbccddeeff', can_interfaces=[])

    assert planned['immediate'] is True
    assert planned['result']['success'] is False
    assert 'can0' in planned['result']['error']
    assert planned['commands'] is None


def test_plan_fails_when_can_interface_is_down(monkeypatch, tmp_path):
    planned = _flashtool_plan(
        monkeypatch, tmp_path, 'aabbccddeeff',
        can_interfaces=[{'name': 'can0', 'state': 'down', 'bitrate': 500000}],
    )

    assert planned['immediate'] is True
    assert 'down' in planned['result']['error']


def test_plan_fails_when_can_bitrate_is_unknown(monkeypatch, tmp_path):
    planned = _flashtool_plan(
        monkeypatch, tmp_path, 'aabbccddeeff',
        can_interfaces=[{'name': 'can0', 'state': 'up', 'bitrate': None}],
    )

    assert planned['immediate'] is True
    assert 'bitrate' in planned['result']['error']


def test_can_precheck_fails_before_klipper_stop(monkeypatch, tmp_path):
    """A precheck failure must not touch klipper: no stop command planned."""
    stop_queries = []
    monkeypatch.setattr(
        'services.klipper_rpc.klipper_service_stop_command',
        lambda: stop_queries.append('asked') or ['sudo', '-n', 'systemctl', 'stop', 'klipper'],
    )
    monkeypatch.setattr('services.klipper_rpc.klipper_service_can_control', lambda: True)

    planned = _flashtool_plan(monkeypatch, tmp_path, 'aabbccddeeff', can_interfaces=[])

    assert planned['immediate'] is True
    assert planned['commands'] is None
    # F10 lock: the stop command must never even be QUERIED when the CAN
    # precheck already failed (previously the assert was tautological).
    assert stop_queries == []


def test_plan_warns_when_flashtool_predates_bridge_handoff(monkeypatch, tmp_path):
    planned = _flashtool_plan(monkeypatch, tmp_path, 'aabbccddeeff', bridge_supported=False)

    assert planned['immediate'] is False
    warnings = planned['plan_warnings']
    assert len(warnings) == 1
    assert 'b22330e' in warnings[0]


def test_plan_is_silent_when_flashtool_supports_bridges(monkeypatch, tmp_path):
    planned = _flashtool_plan(monkeypatch, tmp_path, 'aabbccddeeff')

    assert planned['immediate'] is False
    assert planned['plan_warnings'] == []


def test_plan_prepends_entry_command_for_raw_uart(monkeypatch, tmp_path):
    planned = _flashtool_plan(monkeypatch, tmp_path, '/dev/ttyUSB0')

    commands = planned['commands']
    upload = commands[-1]
    entry = commands[-2]
    assert entry[0] == 'python3' and entry[2] == '-r' and entry[3] == '-d' and entry[4] == '/dev/ttyUSB0'
    assert upload[2] == '-d' and '-f' in upload
    assert upload[2] != '-r'
    # The entry command is exit-code-only; only the upload carries a marker.
    assert list(planned['success_markers']) == [' '.join(upload)]


def test_plan_skips_entry_command_for_usb_klipper_serial(monkeypatch, tmp_path):
    planned = _flashtool_plan(monkeypatch, tmp_path, '/dev/serial/by-id/usb-Klipper_x-if00')

    commands = planned['commands']
    assert all('-r' not in command for command in commands)


def test_plan_prepends_entry_for_katapult_serial(monkeypatch, tmp_path):
    # A board already in Katapult has nothing to enter; -r is idempotent there,
    # but the running-mode signal is bootloader, so no prepend is needed.
    planned = _flashtool_plan(monkeypatch, tmp_path, '/dev/serial/by-id/usb-katapult_x-if00')

    commands = planned['commands']
    assert all('-r' not in command for command in commands)


def test_is_raw_uart_device_classifies_cdc_proof():
    # CDC-proven names: known MCU by-id names and bare ttyACM skip the entry.
    assert device_scan._is_raw_uart_device('/dev/serial/by-id/usb-Klipper_rp2040_x-if00') is False
    assert device_scan._is_raw_uart_device('/dev/serial/by-id/usb-katapult_stm32f042x6-if00') is False
    assert device_scan._is_raw_uart_device('/dev/serial/by-id/usb-canboot_rp2040-if00') is False
    assert device_scan._is_raw_uart_device('/dev/ttyACM0') is False
    # USB-UART BRIDGE by-id names are raw UART behind a serial chip - the
    # very false-green class this PR fixes. A plain "usb-" prefix proves nothing.
    assert device_scan._is_raw_uart_device('/dev/serial/by-id/usb-1a86_CH340_Serial-if00-port0') is True
    assert device_scan._is_raw_uart_device('/dev/serial/by-id/usb-10c4_CP2102-if00-port0') is True
    # by-path names carry -usb- for bridges too: unprovable, defaults to raw.
    assert device_scan._is_raw_uart_device('/dev/serial/by-path/platform-x-usb-0:1.2:1.0-port0') is True
    assert device_scan._is_raw_uart_device('/dev/ttyUSB0') is True
    assert device_scan._is_raw_uart_device('/dev/ttyS0') is True
    assert device_scan._is_raw_uart_device('/dev/ttyAMA0') is True
    assert device_scan._is_raw_uart_device('/dev/whatever9') is True


def test_plan_skips_entry_command_for_bare_ttyacm(monkeypatch, tmp_path):
    # F3 regression lock: main flashed bare CDC paths with a single -f.
    planned = _flashtool_plan(monkeypatch, tmp_path, '/dev/ttyACM0')

    assert all('-r' not in command for command in planned['commands'])


def test_plan_prepends_entry_for_ch340_bridge_by_id(monkeypatch, tmp_path):
    planned = _flashtool_plan(monkeypatch, tmp_path, '/dev/serial/by-id/usb-1a86_CH340_Serial-if00-port0')

    commands = planned['commands']
    entry = commands[-2]
    assert entry[0] == 'python3' and entry[2] == '-r'
    assert list(planned['success_markers']) == [' '.join(commands[-1])]


def test_plan_prepends_entry_for_by_path_device(monkeypatch, tmp_path):
    # by-path cannot prove CDC-ness; the safe default is the entry step.
    planned = _flashtool_plan(monkeypatch, tmp_path, '/dev/serial/by-path/platform-x-usb-0:1.2:1.0-port0')

    assert any('-r' in command for command in planned['commands'])


def test_plan_rejects_shell_metacharacters_in_flash_device(monkeypatch, tmp_path):
    # A-S1 (pre-existing surface, PR #55 round 2): Klipper's Makefile expands
    # FLASH_DEVICE through make's variable machinery — $(shell ...) runs at
    # expansion time and the recipe line runs through /bin/sh — so a
    # request-supplied device must never carry metacharacters.
    (tmp_path / '.config').write_text('CONFIG_MACH_STM32=y\n', encoding='utf-8')
    monkeypatch.setattr('services.flash_targets.resolve_flash_target_checkout',
                        lambda target, checkout_path=None, **kw: (tmp_path, None))
    monkeypatch.setattr('services.flash_targets.get_flash_target_state',
                        lambda target, checkout_path=None, **kwargs: {
                            'flash_supported': True,
                            'flash_reason': None,
                            'default_flash_device': '',
                            'default_flash_method': _FLASH_METHOD_MAKE_FLASH,
                            'flash_device_candidates': [],
                            'flash_method_candidates': [{
                                'value': _FLASH_METHOD_MAKE_FLASH,
                                'device_required': True,
                                'default_device': '',
                            }],
                        })
    monkeypatch.setattr('services.klipper_rpc.klipper_service_stop_command', lambda: None)

    for hostile in ('can0; touch /tmp/pwned', '$(id)', 'x`id`y', "a'b", 'a|b', 'a\nb'):
        planned = plan_flash_flash_job('klipper', str(tmp_path), hostile, _FLASH_METHOD_MAKE_FLASH)
        assert planned['immediate'] is True, hostile
        assert planned['result']['success'] is False
        assert 'cannot be passed' in planned['result']['error']

    # A legitimate device passes validation untouched.
    planned = plan_flash_flash_job(
        'klipper', str(tmp_path), '/dev/serial/by-id/usb-Klipper_x-if00',
        _FLASH_METHOD_MAKE_FLASH,
    )
    assert planned['immediate'] is False
    flash_cmd = next(c for c in planned['commands'] if c[0] == 'make' and 'flash' in c)
    assert flash_cmd[-1] == 'FLASH_DEVICE=/dev/serial/by-id/usb-Klipper_x-if00'


# --- CAN scan vs bus ownership (2026-12: flashtool -q starts with a
# CLEAR_NODE_ID broadcast, which un-assigns every node a running klippy owns) ---

def _stub_can_scan(monkeypatch, tmp_path, *, klippy_state=None, service_state='',
                   script=True, q_calls=None, probe_uuids=(), config_candidates=(),
                   applications=None):
    """Standard checkout + all scan legs stubbed; the CAN seams record/return
    what the test asks for. q_calls collects every -q invocation."""
    config_path = tmp_path / '.config'
    config_path.write_text('CONFIG_MACH_STM32F042=y\n', encoding='utf-8')
    monkeypatch.setattr('services.flash_targets.resolve_flash_target_checkout',
                        lambda target, checkout_path=None, **kw: (tmp_path, None))
    monkeypatch.setattr('services.kconfig_io._load_target_kconfig_state',
                        lambda target, checkout_path: (object(), _FakeKconf(MACH_STM32F042='y'), config_path))
    monkeypatch.setattr('services.device_scan._rp2040_usb_flash_device_candidates', lambda: [])
    monkeypatch.setattr('services.device_scan._dfu_flash_device_candidates', lambda: [])
    monkeypatch.setattr('services.device_scan.list_usb_serial_devices', lambda: [])
    monkeypatch.setattr('services.device_scan.list_uart_devices', lambda: [])
    monkeypatch.setattr(device_scan, '_katapult_flashtool_path',
                        lambda target, checkout_path: (tmp_path / 'flashtool.py') if script else None)
    monkeypatch.setattr('services.moonraker_status._query_moonraker_klippy_state', lambda timeout=1.0: klippy_state)
    monkeypatch.setattr('services.klipper_rpc.klipper_service_state', lambda: service_state)
    monkeypatch.setattr(device_scan, 'query_canbus_uuids',
                        lambda interface='can0': {'uuids': list(probe_uuids),
                                                  'applications': dict(applications or {}),
                                                  'interface': interface, 'error': None})
    monkeypatch.setattr(device_scan, '_config_can_uuid_candidates', lambda **kw: list(config_candidates))

    def _q(script_path, interface='can0'):
        if q_calls is not None:
            q_calls.append(script_path)
        return [{
            'value': 'cafe00000000',
            'label': f'CAN UUID: cafe00000000 ({interface}, Katapult)',
            'transport': 'can_uuid',
            'interface': interface,
            'preferred_flash_method': _FLASH_METHOD_FLASHTOOL,
            'mode': 'bootloader',
        }]

    monkeypatch.setattr(device_scan, '_katapult_can_flash_device_candidates', _q)


def _config_candidate(uuid, interface='can0'):
    # Mirrors production _config_can_uuid_candidates: interface-carrying
    # value for non-default buses, NO mode key (a config line is an
    # inference, never an observation — PR #55 #10/A-L2).
    return {
        'value': uuid if interface == 'can0' else f'{interface}:{uuid}',
        'label': f'CAN UUID: {uuid} ({interface}, Klipper (config))',
        'transport': 'can_uuid',
        'interface': interface,
        'preferred_flash_method': _FLASH_METHOD_FLASHTOOL,
    }


def test_scan_can_runs_broadcast_query_only_when_klippy_disconnected(monkeypatch, tmp_path):
    calls = []
    _stub_can_scan(monkeypatch, tmp_path, klippy_state='disconnected', q_calls=calls)

    scan_result = scan_flash_target_devices('klipper', str(tmp_path))

    assert len(calls) == 1
    assert [candidate['value'] for candidate in scan_result['candidates']] == ['cafe00000000']


def test_scan_can_uses_safe_enumeration_while_klippy_connected(monkeypatch, tmp_path):
    calls = []
    _stub_can_scan(monkeypatch, tmp_path, klippy_state='ready', q_calls=calls,
                   probe_uuids=['a1b2c3d4e5f6'],
                   applications={'a1b2c3d4e5f6': 'Katapult'},
                   config_candidates=[_config_candidate('f3cc6f667348')])

    scan_result = scan_flash_target_devices('klipper', str(tmp_path))

    # The broadcast must never fire while klippy owns the bus, and both safe
    # sources must land. Modes follow the OBSERVED Application field only:
    # the probe responder answered as Katapult; the config line is an
    # inference and carries NO mode key (PR #55 #10/A-L1).
    assert calls == []
    by_value = {candidate['value']: candidate for candidate in scan_result['candidates']}
    assert set(by_value) == {'f3cc6f667348', 'a1b2c3d4e5f6'}
    assert 'mode' not in by_value['f3cc6f667348']
    assert by_value['f3cc6f667348']['transport'] == 'can_uuid'
    assert by_value['a1b2c3d4e5f6']['mode'] == 'bootloader'


def test_scan_can_runs_query_when_state_unknown_but_service_inactive(monkeypatch, tmp_path):
    # Moonraker-less bench with Klipper stopped: the service probe answers the
    # ownership question, so the full -q enumeration is safe and useful.
    calls = []
    _stub_can_scan(monkeypatch, tmp_path, klippy_state=None, service_state='inactive', q_calls=calls)

    scan_result = scan_flash_target_devices('klipper', str(tmp_path))

    assert len(calls) == 1
    assert scan_result['candidates'][0]['value'] == 'cafe00000000'


def test_scan_can_unknown_state_active_service_stays_conservative(monkeypatch, tmp_path):
    calls = []
    _stub_can_scan(monkeypatch, tmp_path, klippy_state=None, service_state='active',
                   q_calls=calls, probe_uuids=['a1b2c3d4e5f6'])

    scan_result = scan_flash_target_devices('klipper', str(tmp_path))

    assert calls == []
    assert [candidate['value'] for candidate in scan_result['candidates']] == ['a1b2c3d4e5f6']


def test_scan_can_without_katapult_still_lists_config_uuids(monkeypatch, tmp_path):
    # Config-derived candidates need no flashtool script; the method gating
    # (Katapult notice/reason) happens at capability level, not here.
    calls = []
    _stub_can_scan(monkeypatch, tmp_path, klippy_state='ready', script=False,
                   q_calls=calls, config_candidates=[_config_candidate('f3cc6f667348')])

    scan_result = scan_flash_target_devices('klipper', str(tmp_path))

    assert calls == []
    assert [candidate['value'] for candidate in scan_result['candidates']] == ['f3cc6f667348']


def test_scan_can_probe_candidate_wins_dedup_over_config(monkeypatch, tmp_path):
    # A UUID both in config and answering as UNASSIGNED was re-flashed (or is
    # a first boot): the observation beats the inference — bootloader mode
    # shows the right notice and skips any app-mode assumption.
    shared = 'f3cc6f667348'
    _stub_can_scan(monkeypatch, tmp_path, klippy_state='ready',
                   probe_uuids=[shared], applications={shared: 'Katapult'},
                   config_candidates=[_config_candidate(shared)])

    scan_result = scan_flash_target_devices('klipper', str(tmp_path))

    assert [candidate['value'] for candidate in scan_result['candidates']] == [shared]
    by_value = {candidate['value']: candidate for candidate in scan_result['candidates']}
    assert by_value[shared]['mode'] == 'bootloader'


def test_scan_can_safe_enumeration_mode_follows_observed_application(monkeypatch, tmp_path):
    # A-L1: an unassigned-query responder is NOT necessarily a bootloader —
    # plain Klipper CAN firmware that is currently unbound answers the same
    # query (canbus_query.py prints Application: Klipper for it). The mode
    # must follow the OBSERVED field; an absent/unknown one OMITS the key
    # entirely (a default 'bootloader' would suppress the Katapult notice).
    _stub_can_scan(
        monkeypatch, tmp_path, klippy_state='ready',
        probe_uuids=['a1b2c3d4e5f6', 'b2c3d4e5f6a1', 'c3d4e5f6a1b2'],
        applications={'a1b2c3d4e5f6': 'Klipper', 'b2c3d4e5f6a1': 'CanBoot'},
    )

    scan_result = scan_flash_target_devices('klipper', str(tmp_path))

    by_value = {candidate['value']: candidate for candidate in scan_result['candidates']}
    assert by_value['a1b2c3d4e5f6']['mode'] == 'app'
    assert 'mode' not in by_value['b2c3d4e5f6a1']
    assert 'mode' not in by_value['c3d4e5f6a1b2']


def test_config_can_uuid_candidates_reads_mcu_sections_from_disk(tmp_path):
    (tmp_path / 'printer.cfg').write_text(
        '[mcu]\nserial: /dev/ttyS0\n', encoding='utf-8')
    (tmp_path / 'EBB.cfg').write_text(
        '[mcu EBBCan]\ncanbus_uuid: F3CC6F667348\ncanbus_interface: can1\n', encoding='utf-8')
    (tmp_path / 'old.cfg').write_text(
        '[mcu old]\n# canbus_uuid: aabbccddeeff\n', encoding='utf-8')
    (tmp_path / 'broken.cfg').write_text(
        '[mcu bad]\ncanbus_uuid: not-a-uuid\n', encoding='utf-8')
    (tmp_path / 'zero.cfg').write_text(
        '[mcu zero]\ncanbus_uuid: 000000000000\n', encoding='utf-8')

    candidates = _config_can_uuid_candidates(tmp_path)

    # A-L2: the configured canbus_interface must reach the PLAN — the value
    # carries it so the flashtool command flashes can1, not a can0 default.
    assert [candidate['value'] for candidate in candidates] == ['can1:f3cc6f667348']
    assert candidates[0]['interface'] == 'can1'
    # #10: a config line is an inference — no mode chip may assert it.
    assert 'mode' not in candidates[0]
    assert candidates[0]['transport'] == 'can_uuid'
    assert candidates[0]['preferred_flash_method'] == _FLASH_METHOD_FLASHTOOL


# ── Device-key normalization (alias/profile lookup law) ───────
#
# The scanner emits `can0:<uuid>` while the planner also accepts a bare
# 12-hex UUID (both route through _parse_can_flash_device). Keying a
# store on the raw string would fork one board into two entries. The
# frontend mirrors this exact rule in utils/flashWizard.ts
# normalizeDeviceKey — change it here first, then mirror there.


def test_normalize_flash_device_key_canonicalizes_can_spellings():
    assert normalize_flash_device_key('aabbccddeeff') == 'can0:aabbccddeeff'
    assert normalize_flash_device_key('AABBCCDDEEFF') == 'can0:aabbccddeeff'
    assert normalize_flash_device_key('  can0:AABBCCDDEEFF  ') == 'can0:aabbccddeeff'
    # The bare and interface-qualified spellings collapse to ONE key.
    assert normalize_flash_device_key('aabbccddeeff') == normalize_flash_device_key('can0:aabbccddeeff')
    # A non-default interface is a DIFFERENT device — not folded into can0.
    assert normalize_flash_device_key('can1:aabbccddeeff') == 'can1:aabbccddeeff'


def test_normalize_flash_device_key_passes_non_can_values_through():
    # Serial paths / VID:PID pairs must NOT be case-folded or rewritten.
    assert normalize_flash_device_key('/dev/serial/by-id/usb-Klipper_STM32F446_if00') == '/dev/serial/by-id/usb-Klipper_STM32F446_if00'
    assert normalize_flash_device_key(' 2e3c:f008 ') == '2e3c:f008'
    assert normalize_flash_device_key('') == ''
    assert normalize_flash_device_key('   ') == ''
    # A 12-hex value with a non-word interface prefix is NOT a CAN candidate.
    assert normalize_flash_device_key('/dev:aabbccddeeff') == '/dev:aabbccddeeff'


# ── derive_flash_steps: wizard checklist rows from planner commands ──
#
# Step-mapping law: a row appears ONLY if a matching command exists
# (klipper_running excepted — it rides the post-job probe, command_count
# 0, resolved by the runner). Cleanup commands are labeled EXPLICITLY as
# starting_klipper and NEVER routed through the matcher — routing
# `systemctl start klipper` through the matcher falls to the default
# bucket and renders a phantom "Flashing board" row (harness bug T-series
# 2026-12-13). First matching pattern wins so stop/build/entry/upload
# rows stay disjoint; unknown shapes default INTO flashing_board (never
# drop a command).


_STOP = ['sudo', 'systemctl', 'stop', 'klipper.service']
_START = ['sudo', 'systemctl', 'start', 'klipper.service']
_OLDDEF = ['make', 'olddefconfig']
_MAKE_J = ['make', '-j8']
_MAKE_FLASH = ['make', 'flash', 'NOSUDO=1', 'FLASH_DEVICE=/dev/serial/by-id/usb-xyz']
_DFU = ['dfu-util', '-d', '0483:df11', '-R', '-a', '0', '-D', 'out/klipper.bin']
_FT = '/home/pi/katapult/scripts/flashtool.py'
_FT_ENTRY = ['python3', _FT, '-r', '-d', '/dev/ttyUSB0']
_FT_UPLOAD_SERIAL = ['python3', _FT, '-d', '/dev/ttyUSB0', '-f', 'out/klipper.bin']
_FT_UPLOAD_CAN = ['python3', _FT, '-i', 'can0', '-f', 'out/klipper.bin', '-u', 'aabbccddeeff']


def _row_ids(steps):
    return [row['id'] for row in steps]


def test_derive_flash_steps_make_flash_serial_full_sequence():
    steps = derive_flash_steps([_STOP, _OLDDEF, _MAKE_FLASH], [_START])

    assert _row_ids(steps) == [
        'stopping_klipper', 'building_firmware', 'flashing_board',
        'starting_klipper', 'klipper_running',
    ]
    assert [row['command_count'] for row in steps] == [1, 1, 1, 1, 0]
    # make_flash compiles INSIDE `make flash` — the build row is
    # olddefconfig-only; the display sublabel law lives frontend-side.
    assert all(row['label'] for row in steps)


def test_derive_flash_steps_make_flash_rp2040_no_stop_no_klipper_rows():
    steps = derive_flash_steps([_OLDDEF, ['make', 'flash', 'NOSUDO=1', 'FLASH_DEVICE=1234:abcd']], [])

    assert _row_ids(steps) == ['building_firmware', 'flashing_board']
    assert [row['command_count'] for row in steps] == [1, 1]


def test_derive_flash_steps_dfu_util_merges_both_make_rows():
    steps = derive_flash_steps([_OLDDEF, _MAKE_J, _DFU], [])

    assert _row_ids(steps) == ['building_firmware', 'flashing_board']
    assert [row['command_count'] for row in steps] == [2, 1]


def test_derive_flash_steps_flashtool_serial_entry_gets_its_own_row():
    steps = derive_flash_steps([_STOP, _OLDDEF, _MAKE_J, _FT_ENTRY, _FT_UPLOAD_SERIAL], [_START])

    assert _row_ids(steps) == [
        'stopping_klipper', 'building_firmware', 'entering_bootloader',
        'flashing_board', 'starting_klipper', 'klipper_running',
    ]
    assert [row['command_count'] for row in steps] == [1, 2, 1, 1, 1, 0]


def test_derive_flash_steps_flashtool_can_has_no_bootloader_row():
    """The CAN upload carries -f (entry+upload in ONE flashtool call) —
    it claims flashing_board, so NO fake entering_bootloader row appears."""
    steps = derive_flash_steps([_STOP, _OLDDEF, _MAKE_J, _FT_UPLOAD_CAN], [_START])

    assert _row_ids(steps) == [
        'stopping_klipper', 'building_firmware', 'flashing_board',
        'starting_klipper', 'klipper_running',
    ]
    assert 'entering_bootloader' not in _row_ids(steps)


def test_derive_flash_steps_build_job_is_building_only():
    steps = derive_flash_steps([_OLDDEF, _MAKE_J], [])

    assert _row_ids(steps) == ['building_firmware']
    assert steps[0]['command_count'] == 2


def test_derive_flash_steps_cleanup_labels_starting_klipper_never_the_matcher():
    """THE cleanup LAW: a cleanup list routed through the command matcher
    would fall into the flashing_board default bucket (systemctl+start is
    not a stop shape) — a phantom 'Flashing board' row after every flash."""
    steps = derive_flash_steps([_OLDDEF], [_START])

    assert _row_ids(steps) == ['building_firmware', 'starting_klipper', 'klipper_running']
    assert 'flashing_board' not in _row_ids(steps)


def test_derive_flash_steps_unknown_shapes_default_into_flashing_board():
    # A single-token command must not IndexError and must not vanish.
    steps = derive_flash_steps([['gdbserver'], ['python3', 'custom_wrapper.sh']], [])

    assert _row_ids(steps) == ['flashing_board']
    assert steps[0]['command_count'] == 2


# ---------------------------------------------------------------------------
# User-level Klipper: when no Klipper SERVICE is active but a klippy.py
# process holds the serial flash device, the plan must insert the
# stop_klipper_port_holder step (no cleanup start — KWC cannot restart a
# process it did not start), refuse to kill foreign holders, and stay
# untouched when the service path controls the stop.
# ---------------------------------------------------------------------------

def _klipper_report():
    return {'klipper': [{'pid': 4242, 'cmdline': 'python klippy.py printer.cfg', 'is_klipper': True}],
            'other': []}


def test_plan_serial_flashtool_stops_user_level_klipper(monkeypatch, tmp_path):
    monkeypatch.setattr('services.klipper_rpc.klipper_port_holder_report',
                        lambda device: _klipper_report())

    planned = _flashtool_plan(monkeypatch, tmp_path, '/dev/serial/by-id/usb-Klipper_x-if00')

    assert planned['immediate'] is False
    assert planned['commands'][0][0] == 'python3'
    assert planned['commands'][0][1].endswith('stop_klipper_port_holder.py')
    assert planned['commands'][0][2] == '/dev/serial/by-id/usb-Klipper_x-if00'
    # No service exists to restart the process — no cleanup start row.
    assert planned['cleanup_commands'] == []
    assert any('restart Klipper' in warning for warning in planned['plan_warnings'])


def test_plan_refuses_to_stop_non_klipper_port_holder(monkeypatch, tmp_path):
    monkeypatch.setattr('services.klipper_rpc.klipper_port_holder_report',
                        lambda device: {'klipper': [], 'other': [
                            {'pid': 99, 'cmdline': '/usr/bin/picocom /dev/ttyACM0', 'is_klipper': False}]})

    result = _flashtool_plan(monkeypatch, tmp_path, '/dev/ttyACM0')

    assert result['immediate'] is True
    assert result['result']['success'] is False
    assert '99' in result['result']['error'] and 'picocom' in result['result']['error']


def test_plan_serial_flashtool_without_holder_or_service_is_unchanged(monkeypatch, tmp_path):
    planned = _flashtool_plan(monkeypatch, tmp_path, '/dev/serial/by-id/usb-Klipper_x-if00')

    assert planned['immediate'] is False
    assert not any('stop_klipper_port_holder.py' in token
                   for command in planned['commands'] for token in command)


def test_plan_service_active_never_consults_port_holder_scan(monkeypatch, tmp_path):
    def _never(*args, **kwargs):
        raise AssertionError('service-controlled stop must not reach the port-holder scan')

    # _flashtool_plan's setup patches klipper_service_stop_command -> None;
    # run it once for the scaffolding, then override the service trio and
    # re-plan so the SERVICE branch is the one under test.
    _flashtool_plan(monkeypatch, tmp_path, '/dev/serial/by-id/usb-Klipper_x-if00')
    monkeypatch.setattr('services.klipper_rpc.klipper_service_stop_command',
                        lambda: ['sudo', '-n', 'systemctl', 'stop', 'klipper'])
    monkeypatch.setattr('services.klipper_rpc.klipper_service_start_command',
                        lambda: ['sudo', '-n', 'systemctl', 'start', 'klipper'])
    monkeypatch.setattr('services.klipper_rpc.klipper_service_can_control', lambda: True)
    monkeypatch.setattr('services.klipper_rpc.klipper_port_holder_report', _never)

    planned = plan_flash_flash_job('klipper', str(tmp_path), '/dev/serial/by-id/usb-Klipper_x-if00',
                                   _FLASH_METHOD_FLASHTOOL)

    assert planned['commands'][0] == ['sudo', '-n', 'systemctl', 'stop', 'klipper']
    assert planned['cleanup_commands'] == [['sudo', '-n', 'systemctl', 'start', 'klipper']]


def test_plan_can_flashtool_without_service_skips_port_holder_scan(monkeypatch, tmp_path):
    # CAN holders are raw CAN sockets, not fds — the /proc scan cannot see
    # them, so a CAN plan must not run the serial scan at all. Restore the
    # REAL report (autouse neutralized it) and trip if it reaches the scan.
    from services import klipper_rpc

    def _never(*args, **kwargs):
        raise AssertionError('CAN flash devices must not reach the /proc scan')

    monkeypatch.setattr('services.klipper_rpc.klipper_port_holder_report',
                        klipper_rpc.klipper_port_holder_report)
    monkeypatch.setattr('services.klipper_rpc.stop_klipper_port_holder.scan_port_holders', _never)

    planned = _flashtool_plan(monkeypatch, tmp_path, 'aabbccddeeff')

    assert planned['immediate'] is False
    assert not any('stop_klipper_port_holder.py' in token
                   for command in planned['commands'] for token in command)

# ── Task 4.9: checkout identity, assignments, CAN config, runners ────

# Captured at import time: the autouse fixture below replaces the module
# attribute with a no-arg empty lambda; tests that exercise the real reader
# restore this reference.
_REAL_CONFIG_CAN_UUID_CANDIDATES = device_scan._config_can_uuid_candidates

def _make_checkout(root: Path) -> Path:
    (root / 'src').mkdir(parents=True, exist_ok=True)
    (root / 'src' / 'Kconfig').write_text('mainmenu "Klipper"\n', encoding='utf-8')
    kclib = root / 'lib' / 'kconfiglib'
    kclib.mkdir(parents=True, exist_ok=True)
    (kclib / 'kconfiglib.py').write_text('# stub\n', encoding='utf-8')
    (root / 'Makefile').write_text(
        'export KCONFIG_CONFIG := .config\nout/klipper.bin: target\n'
        '    $(MAKE) -C src\n',
        encoding='utf-8',
    )
    return root


def test_is_flash_target_checkout_identity_checks(tmp_path):
    good = _make_checkout(tmp_path / 'good')
    assert flash_targets._is_flash_target_checkout('klipper', good) is True

    # Missing directory
    assert flash_targets._is_flash_target_checkout('klipper', tmp_path / 'missing') is False

    # Symlinked checkout path is rejected
    link = tmp_path / 'link'
    link.symlink_to(good)
    assert flash_targets._is_flash_target_checkout('klipper', link) is False

    # Missing src/
    no_src = tmp_path / 'no_src'
    _make_checkout(no_src)
    import shutil
    shutil.rmtree(no_src / 'src')
    assert flash_targets._is_flash_target_checkout('klipper', no_src) is False

    # Missing required file (vendored kconfiglib)
    no_lib = tmp_path / 'no_lib'
    _make_checkout(no_lib)
    (no_lib / 'lib' / 'kconfiglib' / 'kconfiglib.py').unlink()
    assert flash_targets._is_flash_target_checkout('klipper', no_lib) is False

    # Kconfig without mainmenu
    no_menu = tmp_path / 'no_menu'
    _make_checkout(no_menu)
    (no_menu / 'src' / 'Kconfig').write_text('config FOO\n    bool "foo"\n', encoding='utf-8')
    assert flash_targets._is_flash_target_checkout('klipper', no_menu) is False

    # Makefile without the Kconfig project shape
    stub_make = tmp_path / 'stub_make'
    _make_checkout(stub_make)
    (stub_make / 'Makefile').write_text('all:\n\techo hi\n', encoding='utf-8')
    assert flash_targets._is_flash_target_checkout('klipper', stub_make) is False


def test_is_flash_target_checkout_tolerates_missing_kconfig_and_makefile(monkeypatch, tmp_path):
    checkout = _make_checkout(tmp_path / 'tree')
    real_read_text = Path.read_text

    def boom_for_kconfig(self, *args, **kwargs):
        if self.name == 'Kconfig':
            raise OSError('unreadable')
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'read_text', boom_for_kconfig)
    assert flash_targets._is_flash_target_checkout('klipper', checkout) is False
    monkeypatch.undo()

    (checkout / 'Makefile').unlink()
    assert flash_targets._is_flash_target_checkout('klipper', checkout) is False


def test_persist_checkout_path_writes_only_on_change(monkeypatch, tmp_path):
    saved = []
    settings = {}
    _setattr_native_bound(monkeypatch, 'load_settings', lambda: dict(settings))
    monkeypatch.setattr(flash_targets, 'save_settings', lambda data: saved.append(dict(data)))

    flash_targets._persist_checkout_path('klipper', tmp_path / 'k')
    assert saved == [{'klipper_path': str(tmp_path / 'k')}]

    # Same stored value -> early return, no write.
    settings['klipper_path'] = str(tmp_path / 'k')
    flash_targets._persist_checkout_path('klipper', tmp_path / 'k')
    assert len(saved) == 1

    # Unrelated keys preserved.
    flash_targets._persist_checkout_path('katapult', tmp_path / 'kt')
    assert saved[-1] == {'klipper_path': str(tmp_path / 'k'), 'katapult_path': str(tmp_path / 'kt')}


def test_apply_assignments_to_kconfig_ordering_dedupe_and_issues(monkeypatch, tmp_path):
    class TypeLib:
        BOOL, TRISTATE, STRING, INT, HEX = range(5)

    class FakeKconf:
        def __init__(self, syms):
            self.syms = syms
            self.loaded = None

        def load_config(self, path):
            from pathlib import Path as _P
            self.loaded = _P(path).read_text(encoding='utf-8').splitlines()

    lib = TypeLib()
    kconf = FakeKconf({
        'LOW_LEVEL_OPTIONS': SimpleNamespace(orig_type=lib.TRISTATE),
        'ENABLE_X': SimpleNamespace(orig_type=lib.BOOL),
        'DISABLE': SimpleNamespace(orig_type=lib.BOOL),
        'NAME': SimpleNamespace(orig_type=lib.STRING),
        'COUNT': SimpleNamespace(orig_type=lib.INT),
    })
    assert kconfig_io._apply_assignments_to_kconfig(lib, kconf, []) == []

    issues = kconfig_io._apply_assignments_to_kconfig(lib, kconf, [
        ('COUNT', '5'),
        ('NAME', '"abc"'),
        ('ENABLE_X', 'yes'),
        ('DISABLE', '0'),
        ('LOW_LEVEL_OPTIONS', 'module'),
        ('UNKNOWN_SYMBOL', '1'),
        ('COUNT', '7'),  # last value wins
    ])
    assert issues == ['Unknown symbol: UNKNOWN_SYMBOL']
    assert kconf.loaded == [
        'CONFIG_LOW_LEVEL_OPTIONS=m',
        '# CONFIG_DISABLE is not set',
        'CONFIG_ENABLE_X=y',
        'CONFIG_COUNT=7',
        'CONFIG_NAME="abc"',
    ]

    # Only unknown symbols -> no temp file load attempted.
    kconf2 = FakeKconf({})
    assert kconfig_io._apply_assignments_to_kconfig(lib, kconf2, [('NOPE', '1')]) == [
        'Unknown symbol: NOPE',
    ]
    assert kconf2.loaded is None


def test_config_can_uuid_candidates_reads_sections_and_skips_bad(monkeypatch, tmp_path):
    monkeypatch.setattr(
        device_scan, '_config_can_uuid_candidates', _REAL_CONFIG_CAN_UUID_CANDIDATES,
    )
    (tmp_path / 'printer.cfg').write_text(
        '[mcu]\n'
        'canbus_uuid: f3cc6f667348\n'
        'canbus_interface: can1\n'
        '\n'
        '[mcu secondary]\n'
        'canbus_uuid: 001122334455\n'
        '\n'
        '[mcu bad]\n'
        'canbus_uuid: not-hex\n'
        '\n'
        '[mcu zero]\n'
        'canbus_uuid: 000000000000\n'
        '\n'
        '[mcu commented]\n'
        '#canbus_interface: can2\n'
        'canbus_uuid: aabbccddeeff\n'
        '\n'
        '#[mcu off]\n'
        'canbus_uuid: 111122223333\n'
        '\n'
        '[printer]\n'
        'kinematics: cartesian\n',
        encoding='utf-8',
    )
    (tmp_path / 'broken.cfg').write_text('[mcu]\n', encoding='utf-8')

    real_parse = device_scan.parse_config_file

    def fake_parse(path):
        if path.name == 'broken.cfg':
            raise RuntimeError('unparseable')
        return real_parse(path)

    monkeypatch.setattr(device_scan, 'parse_config_file', fake_parse)

    candidates = device_scan._config_can_uuid_candidates(tmp_path)
    assert [c['value'] for c in candidates] == [
        'can1:f3cc6f667348',
        '001122334455',
        'aabbccddeeff',
    ]
    first = candidates[0]
    assert first == {
        'value': 'can1:f3cc6f667348',
        'label': 'CAN UUID: f3cc6f667348 (can1, Klipper (config))',
        'transport': 'can_uuid',
        'interface': 'can1',
        'preferred_flash_method': _FLASH_METHOD_FLASHTOOL,
    }
    assert 'mode' not in first
    # Default interface appears in label, value stays bare.
    assert candidates[1]['label'] == 'CAN UUID: 001122334455 (can0, Klipper (config))'
    assert candidates[2]['interface'] == 'can0'


def test_config_can_uuid_candidates_settings_fallback_and_oserror(monkeypatch, tmp_path):
    monkeypatch.setattr(
        device_scan, '_config_can_uuid_candidates', _REAL_CONFIG_CAN_UUID_CANDIDATES,
    )
    (tmp_path / 'a.cfg').write_text('[mcu]\ncanbus_uuid: f3cc6f667348\n', encoding='utf-8')
    _setattr_native_bound(monkeypatch, 'load_settings', lambda: {'config_path': str(tmp_path)})
    assert [c['value'] for c in device_scan._config_can_uuid_candidates()] == ['f3cc6f667348']

    _setattr_native_bound(monkeypatch, 'load_settings', lambda: {})
    monkeypatch.setattr(device_scan, 'get_default_config_path', lambda: str(tmp_path))
    assert [c['value'] for c in device_scan._config_can_uuid_candidates()] == ['f3cc6f667348']

    def boom(self, *args, **kwargs):
        raise OSError('glob failed')
    monkeypatch.setattr(Path, 'glob', boom)
    assert device_scan._config_can_uuid_candidates(tmp_path) == []


def test_resolve_dfu_util_flash_command_subprocess_errors(monkeypatch, tmp_path):
    def run_raises(exc):
        def fake_run(cmd, **kwargs):
            raise exc
        monkeypatch.setattr(flash_targets.subprocess, 'run', fake_run)

    run_raises(FileNotFoundError('no make'))
    assert flash_targets._resolve_dfu_util_flash_command(tmp_path, 'dev') == (
        None, 'The `make` command is not available on this SBC.', '',
    )

    run_raises(flash_targets.subprocess.TimeoutExpired(['make'], 30))
    assert flash_targets._resolve_dfu_util_flash_command(tmp_path, 'dev') == (
        None, 'Timed out while resolving the dfu-util flash command.', '',
    )


def test_resolve_dfu_util_flash_command_parses_and_falls_back(monkeypatch, tmp_path):
    import subprocess as _sp

    def fake_fallback(checkout, device, artifact, log):
        return ['FALLBACK', device], None, 'fb-log:' + log

    monkeypatch.setattr(flash_targets, '_try_dfu_util_fallback', fake_fallback)

    def completed(stdout, stderr='', rc=0):
        return _sp.CompletedProcess(['make'], rc, stdout, stderr)

    monkeypatch.setattr(
        flash_targets.subprocess, 'run',
        lambda cmd, **kw: completed('make: nothing\n', rc=2),
    )
    command, err, log = flash_targets._resolve_dfu_util_flash_command(tmp_path, 'dev')
    assert command == ['FALLBACK', 'dev']
    assert err is None
    assert 'fb-log:' in log

    monkeypatch.setattr(
        flash_targets.subprocess, 'run',
        lambda cmd, **kw: completed(
            'dfu-util=bad\n'
            'dfu-util "unterminated\n'
            'line without tool\n'
            'dfu-util -d ,0483:df11 -R -a 0 -s 0x8000000:leave -D out/firmware.bin\n',
        ),
    )
    command, err, log = flash_targets._resolve_dfu_util_flash_command(tmp_path, 'dev')
    assert command == [
        'dfu-util', '-d', ',0483:df11', '-R', '-a', '0', '-s', '0x8000000:leave',
        '-D', 'out/firmware.bin',
    ]
    assert err is None

    # Output with no usable dfu-util command -> fallback.
    monkeypatch.setattr(
        flash_targets.subprocess, 'run',
        lambda cmd, **kw: completed('just make noise\n'),
    )
    command, err, log = flash_targets._resolve_dfu_util_flash_command(tmp_path, 'dev')
    assert command == ['FALLBACK', 'dev']


def test_run_commands_handles_missing_make_and_timeouts(monkeypatch, tmp_path):
    def fake_run(cmd, **kwargs):
        raise FileNotFoundError('make missing')
    monkeypatch.setattr(flash_targets.subprocess, 'run', fake_run)

    result = flash_targets._run_commands(
        'klipper', tmp_path, [['make', 'flash']], timeout=5,
        plan_warnings=['plan note'],
    )
    assert result['success'] is False
    assert result['error'] == 'The `make` command is not available on this SBC.'
    assert 'plan note' in result['log']

    def fake_timeout(cmd, **kwargs):
        raise flash_targets.subprocess.TimeoutExpired(cmd, 5)
    monkeypatch.setattr(flash_targets.subprocess, 'run', fake_timeout)
    result = flash_targets._run_commands('klipper', tmp_path, [['make', 'flash']], timeout=5)
    assert result['success'] is False
    assert result['error'] == 'Klipper command timed out.'


def test_run_commands_exit_code_dfu_marker_and_klipper_recheck(monkeypatch, tmp_path):
    import subprocess as _sp
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[0] == 'sudo':
            return _sp.CompletedProcess(cmd, 0, 'stopped', '')
        return _sp.CompletedProcess(cmd, 0, 'ok', '')

    monkeypatch.setattr(flash_targets.subprocess, 'run', fake_run)
    monkeypatch.setattr(device_scan, '_print_recheck_before_stop', lambda: (None, 'recheck note'))

    result = flash_targets._run_commands(
        'klipper', tmp_path,
        [['sudo', '-n', 'systemctl', 'stop', 'klipper'], ['make', 'flash']],
        timeout=5,
    )
    assert result['success'] is True
    assert 'recheck note' in result['log']

    # Recheck error aborts before running the stop command.
    monkeypatch.setattr(device_scan, '_print_recheck_before_stop', lambda: ('print started', 'log'))
    calls.clear()
    result = flash_targets._run_commands(
        'klipper', tmp_path, [['sudo', '-n', 'systemctl', 'stop', 'klipper']], timeout=5,
    )
    assert result['success'] is False
    assert result['error'] == 'print started'
    assert calls == []

    # Non-zero exit without dfu marker fails with exit code in message.
    monkeypatch.setattr(flash_targets.subprocess, 'run',
                        lambda cmd, **kw: _sp.CompletedProcess(cmd, 3, 'out', 'err'))
    result = flash_targets._run_commands('klipper', tmp_path, [['make', 'flash']], timeout=5)
    assert result['error'] == 'make flash failed with exit code 3.'

    # dfu-util non-zero success marker continues to the next command.
    monkeypatch.setattr(flash_targets, '_is_dfu_util_success', lambda *a, **k: True)
    cmds = [['dfu-util', '-D', 'fw.bin'], ['make', 'post']]

    def fake_dfu(cmd, **kwargs):
        return _sp.CompletedProcess(cmd, 1 if cmd[0] == 'dfu-util' else 0, 'Downloaded!' if cmd[0] == 'dfu-util' else 'ok', '')

    monkeypatch.setattr(flash_targets.subprocess, 'run', fake_dfu)
    result = flash_targets._run_commands('klipper', tmp_path, cmds, timeout=5)
    assert result['success'] is True


def test_plan_flash_flash_job_immediate_rejection_branches(monkeypatch, tmp_path):
    monkeypatch.setattr(
        flash_targets, 'resolve_flash_target_checkout', lambda *a, **k: (None, 'no checkout'),
    )
    planned = flash_targets.plan_flash_flash_job('klipper')
    assert planned['immediate'] is True
    assert planned['result']['error'] == 'no checkout'

    checkout = _make_checkout(tmp_path / 'k')
    monkeypatch.setattr(
        flash_targets, 'resolve_flash_target_checkout', lambda *a, **k: (checkout, None),
    )
    monkeypatch.setattr(
        'services.moonraker_status._query_moonraker_print_status',
        lambda timeout=2.0: {'is_printing': False, 'print_state': None, 'print_filename': None},
    )
    monkeypatch.setattr(device_scan, '_print_guard_value', lambda status: 'clear')

    monkeypatch.setattr(
        flash_targets, 'get_flash_target_state',
        lambda *a, **k: {'flash_supported': False, 'flash_reason': 'board not configured'},
    )
    planned = flash_targets.plan_flash_flash_job('klipper')
    assert planned['result']['error'] == 'board not configured'

    monkeypatch.setattr(
        flash_targets, 'get_flash_target_state',
        lambda *a, **k: {
            'flash_supported': True, 'flash_reason': None,
            'flash_method_candidates': [], 'default_flash_device': '',
            'default_flash_method': 'make_flash', 'flash_device_candidates': [],
        },
    )
    planned = flash_targets.plan_flash_flash_job('klipper')
    assert planned['result']['error'] == 'A supported flash method must be selected for the current target.'

    monkeypatch.setattr(
        flash_targets, 'get_flash_target_state',
        lambda *a, **k: {
            'flash_supported': True, 'flash_reason': None,
            'flash_method_candidates': [{'value': 'make_flash', 'default_device': ''}],
            'default_flash_device': '', 'default_flash_method': 'make_flash',
            'flash_device_candidates': [],
        },
    )
    monkeypatch.setattr(device_scan, '_flash_device_unsafe_error', lambda device: 'unsafe device')
    planned = flash_targets.plan_flash_flash_job('klipper', flash_method='make_flash')
    assert planned['immediate'] is True
    assert planned['result']['error'] == 'unsafe device'


def test_build_flash_target_immediate_and_delegates(monkeypatch, tmp_path):
    monkeypatch.setattr(
        flash_targets, 'plan_build_flash_job',
        lambda target, checkout_path=None: {'immediate': True, 'result': {'success': False, 'error': 'none'}},
    )
    assert flash_targets.build_flash_target('klipper') == {'success': False, 'error': 'none'}

    calls = {}
    monkeypatch.setattr(
        flash_targets, 'plan_build_flash_job',
        lambda target, checkout_path=None: {
            'immediate': False, 'checkout_path': str(tmp_path),
            'commands': [['make', 'olddefconfig'], ['make', '-j4']],
        },
    )

    def fake_run(target, checkout, commands, timeout, **kwargs):
        calls['run'] = (target, checkout, commands, timeout)
        return {'success': True, 'log': 'built', 'primary_artifact': {'name': 'klipper.bin'}}

    monkeypatch.setattr(flash_targets, '_run_commands', fake_run)

    def fake_finalize(raw, target, kind, checkout_path):
        calls['finalize'] = (raw, target, kind, checkout_path)
        return {'success': True, 'primary_artifact': {'name': 'klipper.bin'}}

    monkeypatch.setattr(flash_targets, 'finalize_flash_job_result', fake_finalize)

    result = flash_targets.build_flash_target('klipper')
    assert result['success'] is True
    assert calls['run'][0] == 'klipper'
    assert calls['run'][1] == tmp_path
    assert calls['run'][3] == 900
    assert calls['finalize'][2] == 'build'


def test_flash_flash_target_cleanup_error_paths(monkeypatch, tmp_path):
    import subprocess as _sp

    monkeypatch.setattr(
        flash_targets, 'plan_flash_flash_job',
        lambda *a, **k: {
            'immediate': False, 'checkout_path': str(tmp_path),
            'commands': [['make', 'flash']], 'success_markers': None,
            'plan_warnings': [], 'flash_device': 'dev', 'flash_method': 'make_flash',
            'cleanup_commands': [['sudo', '-n', 'systemctl', 'start', 'klipper']],
        },
    )
    monkeypatch.setattr(
        flash_targets, '_run_commands',
        lambda *a, **k: {'success': True, 'log': 'done', 'error': None},
    )
    finalized = []
    monkeypatch.setattr(
        flash_targets, 'finalize_flash_job_result',
        lambda raw, target, kind, checkout_path, flash_device='', flash_method='': (
            finalized.append(raw) or raw
        ),
    )

    # Cleanup FileNotFoundError is swallowed and the flash result stands.
    monkeypatch.setattr(
        flash_targets.subprocess, 'run',
        lambda cmd, **kw: (_ for _ in ()).throw(FileNotFoundError('no systemctl')),
    )
    result = flash_targets.flash_flash_target('klipper')
    assert result['success'] is True
    assert finalized[-1]['success'] is True

    # Cleanup non-zero exit turns the result into a failure and stops.
    monkeypatch.setattr(
        flash_targets.subprocess, 'run',
        lambda cmd, **kw: _sp.CompletedProcess(cmd, 2, '', 'fail'),
    )
    flash_targets.flash_flash_target('klipper')
    assert finalized[-1]['success'] is False
    assert finalized[-1]['error'].startswith('Flash completed but cleanup failed:')



def test_bootloader_flash_device_ids_normalizes_filters_and_survives_probe_crash(monkeypatch):
    """The boot-mode id gate decides when a flash job waits for the
    bootloader device — case/space noise from lsusb must normalize, a
    foreign id must not qualify, and a missing probe binary must never
    crash the job (integrity audit: function had ZERO tests)."""
    monkeypatch.setattr(
        device_scan, '_dfu_flash_device_candidates',
        lambda: [{'value': ' 2E8A:0003 '}, {'value': 'dead:beef'}, {}],
    )
    monkeypatch.setattr(
        device_scan, '_rp2040_usb_flash_device_candidates',
        lambda: [{'value': '0483:DF11'}, {'value': None}],
    )
    assert device_scan._bootloader_flash_device_ids() == {'2e8a:0003', '0483:df11'}

    def boom():
        raise OSError('lsusb missing')
    monkeypatch.setattr(device_scan, '_dfu_flash_device_candidates', boom)
    assert device_scan._bootloader_flash_device_ids() == set()
