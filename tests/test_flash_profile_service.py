import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import services.native_services as native_services  # noqa: E402


def test_save_and_load_flash_profile(monkeypatch, tmp_path):
    monkeypatch.setattr(native_services, '_LAYOUT_DIR', tmp_path)

    saved = native_services.save_flash_profile('klipper', 'AVR Profile', {
        'checkout_path': '/home/pi/klipper',
        'flash_device': '/dev/serial/by-id/usb-avr',
        'flash_method': 'flashtool',
        'assignments': [
            {'symbol': 'MACH_AVR', 'value': 'y'},
            {'symbol': 'MCU', 'value': 'atmega2560'},
        ],
    })

    loaded = native_services.load_flash_profile('klipper', 'AVR Profile')
    listed = native_services.list_flash_profiles('klipper')

    assert saved['name'] == 'AVR Profile'
    assert loaded['assignments'] == [
        {'symbol': 'MACH_AVR', 'value': 'y'},
        {'symbol': 'MCU', 'value': 'atmega2560'},
    ]
    assert listed == [
        {
            'name': 'AVR Profile',
            'target': 'klipper',
            'checkout_path': '/home/pi/klipper',
            'flash_device': '/dev/serial/by-id/usb-avr',
            'flash_method': 'flashtool',
            'assignment_count': 2,
            'created': loaded['created'],
            'modified': loaded['modified'],
        },
    ]


def test_save_flash_profile_rejects_duplicate_names(monkeypatch, tmp_path):
    monkeypatch.setattr(native_services, '_LAYOUT_DIR', tmp_path)

    native_services.save_flash_profile('katapult', 'CAN Toolhead', {
        'checkout_path': '/home/pi/katapult',
        'flash_device': 'aabbccddeeff',
        'flash_method': 'flashtool',
        'assignments': [],
    })

    try:
        native_services.save_flash_profile('katapult', 'CAN Toolhead', {
            'checkout_path': '/home/pi/katapult',
            'flash_device': 'ffeeddccbbaa',
            'flash_method': 'flashtool',
            'assignments': [],
        })
        assert False, 'Expected duplicate flash profile names to be rejected'
    except FileExistsError as exc:
        assert 'already exists' in str(exc)


def test_save_flash_profile_replaces_existing_with_overwrite(monkeypatch, tmp_path):
    monkeypatch.setattr(native_services, '_LAYOUT_DIR', tmp_path)

    native_services.save_flash_profile('katapult', 'CAN Toolhead', {
        'checkout_path': '/home/pi/katapult',
        'flash_device': 'aabbccddeeff',
        'flash_method': 'flashtool',
        'assignments': [],
    })

    replaced = native_services.save_flash_profile(
        'katapult',
        'CAN Toolhead',
        {
            'checkout_path': '/home/pi/katapult',
            'flash_device': 'ffeeddccbbaa',
            'flash_method': 'flashtool',
            'assignments': [],
        },
        overwrite=True,
    )

    assert replaced['flash_device'] == 'ffeeddccbbaa'
    loaded = native_services.load_flash_profile('katapult', 'CAN Toolhead')
    assert loaded['flash_device'] == 'ffeeddccbbaa'
    # Only the final profile file should exist — no leftover temp files.
    assert sorted(path.name for path in (tmp_path / 'flash_profiles' / 'katapult').iterdir()) == [
        'CAN%20Toolhead.json',
    ]


def test_delete_flash_profile_removes_profile(monkeypatch, tmp_path):
    monkeypatch.setattr(native_services, '_LAYOUT_DIR', tmp_path)
    native_services.save_flash_profile('klipper', 'Temporary', {
        'checkout_path': '/home/pi/klipper',
        'flash_device': '',
        'flash_method': 'make_flash',
        'assignments': [],
    })

    deleted = native_services.delete_flash_profile('klipper', 'Temporary')

    assert deleted is True
    assert native_services.list_flash_profiles('klipper') == []


# ── Device alias store (guided flash wizard, D1b) ─────────────
#
# Aliases are device-scoped and asked BEFORE a target/profile exists, so
# they live in their own file next to settings.json (collision-safe: no
# code enumerates _LAYOUT_DIR). Device-key normalization (CAN bare-UUID
# == can0:<uuid>) happens in the ROUTE via flash_targets' normalizer —
# the service is a plain stripped-key/value store, see route tests.


def test_flash_device_aliases_missing_file_returns_empty(monkeypatch, tmp_path):
    monkeypatch.setattr(native_services, '_LAYOUT_DIR', tmp_path)
    assert native_services.flash_device_aliases() == {}


def test_flash_device_aliases_malformed_file_returns_empty(monkeypatch, tmp_path):
    monkeypatch.setattr(native_services, '_LAYOUT_DIR', tmp_path)
    (tmp_path / 'flash_device_aliases.json').write_text('{not json', encoding='utf-8')
    assert native_services.flash_device_aliases() == {}


def test_flash_device_aliases_non_dict_file_returns_empty(monkeypatch, tmp_path):
    monkeypatch.setattr(native_services, '_LAYOUT_DIR', tmp_path)
    (tmp_path / 'flash_device_aliases.json').write_text('["nope"]', encoding='utf-8')
    assert native_services.flash_device_aliases() == {}


def test_set_flash_device_alias_round_trip(monkeypatch, tmp_path):
    monkeypatch.setattr(native_services, '_LAYOUT_DIR', tmp_path)

    stored = native_services.set_flash_device_alias('  /dev/serial/by-id/usb-avr  ', '  Toolhead board  ')

    assert stored == {'/dev/serial/by-id/usb-avr': 'Toolhead board'}
    assert native_services.flash_device_aliases() == {'/dev/serial/by-id/usb-avr': 'Toolhead board'}
    # Atomic replace leaves no temp file behind.
    assert sorted(p.name for p in tmp_path.iterdir()) == ['flash_device_aliases.json']


def test_set_flash_device_alias_merges_and_last_write_wins(monkeypatch, tmp_path):
    monkeypatch.setattr(native_services, '_LAYOUT_DIR', tmp_path)

    native_services.set_flash_device_alias('/dev/ttyUSB0', 'First board')
    stored = native_services.set_flash_device_alias('/dev/ttyUSB1', 'Second board')
    stored = native_services.set_flash_device_alias('/dev/ttyUSB0', 'Renamed board')

    assert stored == {
        '/dev/ttyUSB0': 'Renamed board',
        '/dev/ttyUSB1': 'Second board',
    }


def test_set_flash_device_alias_rejects_empty_device_or_alias(monkeypatch, tmp_path):
    monkeypatch.setattr(native_services, '_LAYOUT_DIR', tmp_path)

    for device, alias in [('', 'Nameless'), ('   ', 'Nameless'), ('/dev/x', ''), ('/dev/x', '   ')]:
        try:
            native_services.set_flash_device_alias(device, alias)
            assert False, f'Expected empty {device!r}/{alias!r} to be rejected'
        except ValueError:
            pass
    assert native_services.flash_device_aliases() == {}


def test_set_flash_device_alias_length_limit(monkeypatch, tmp_path):
    monkeypatch.setattr(native_services, '_LAYOUT_DIR', tmp_path)

    native_services.set_flash_device_alias('/dev/x', 'a' * 80)
    try:
        native_services.set_flash_device_alias('/dev/y', 'a' * 81)
        assert False, 'Expected an 81-character alias to be rejected'
    except ValueError as exc:
        assert '80' in str(exc)