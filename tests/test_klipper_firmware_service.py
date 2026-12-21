import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import services.klipper_firmware as kf  # noqa: E402
from services.klipper_firmware import (  # noqa: E402
    get_klipper_firmware_artifact_path,
    list_klipper_firmware_artifacts,
    pick_primary_klipper_firmware_artifact,
)


def test_list_klipper_firmware_artifacts_prefers_known_primary_names(tmp_path):
    out_dir = tmp_path / 'out'
    out_dir.mkdir()
    # RP-configured checkout: the static name priority stands (uf2 leads).
    (tmp_path / '.config').write_text('CONFIG_MACH_RPXXXX=y\n', encoding='utf-8')
    (out_dir / 'klipper.bin').write_bytes(b'bin')
    (out_dir / 'klipper.uf2').write_bytes(b'uf2')
    (out_dir / 'notes.txt').write_text('ignore me', encoding='utf-8')

    artifacts = list_klipper_firmware_artifacts(tmp_path)

    assert [artifact['name'] for artifact in artifacts] == ['klipper.uf2', 'klipper.bin']
    assert pick_primary_klipper_firmware_artifact(artifacts)['name'] == 'klipper.uf2'


def test_get_klipper_firmware_artifact_path_rejects_path_traversal(tmp_path, monkeypatch):
    checkout = tmp_path / 'klipper'
    (checkout / 'out').mkdir(parents=True)
    (checkout / 'out' / 'klipper.bin').write_bytes(b'firmware')

    monkeypatch.setattr(
        'services.klipper_firmware.resolve_klipper_checkout',
        # **kw: GET-reachable reads now pass persist=False (round-2).
        lambda requested_path=None, **kw: (checkout, None),
    )

    try:
        get_klipper_firmware_artifact_path('../secrets.bin')
        assert False, 'Expected invalid artifact filename to be rejected'
    except ValueError as exc:
        assert 'Invalid artifact filename' in str(exc)


def test_get_klipper_firmware_artifact_path_returns_existing_artifact(tmp_path, monkeypatch):
    checkout = tmp_path / 'klipper'
    (checkout / 'out').mkdir(parents=True)
    artifact = checkout / 'out' / 'klipper.bin'
    artifact.write_bytes(b'firmware')

    seen = []

    def fake_resolve(requested_path=None, **kw):
        seen.append((requested_path, kw.get('persist', 'MISSING')))
        return checkout, None

    monkeypatch.setattr(
        'services.klipper_firmware.resolve_klipper_checkout',
        fake_resolve,
    )

    resolved = get_klipper_firmware_artifact_path('klipper.bin')

    assert resolved == artifact
    # PR48 read law: artifact-path is a GET-reachable read — no user
    # path into the resolver, and persist=False so a status poll never
    # writes settings. (Round-2 site; the kwarg was unfaked '**kw' until
    # the integrity audit.)
    assert seen == [(None, False)]

def test_legacy_key_renaming_helpers():
    assert kf._legacy_state_keys({'checkout_path': '/k', 'configured': True}) == {
        'klipper_path': '/k', 'configured': True,
    }
    assert kf._legacy_state_keys({'klipper_path': '/old'}) == {'klipper_path': ''}
    assert kf._legacy_result_keys({'checkout_path': '/k', 'ok': 1}) == {
        'klipper_path': '/k', 'ok': 1,
    }
    assert kf._legacy_result_keys({}) == {'klipper_path': ''}


def test_resolve_and_kconfig_delegate_to_flash_target_service(monkeypatch, tmp_path):
    calls = []
    def fake_resolve(target, requested, persist=True):
        calls.append((target, requested, persist))
        return tmp_path, None
    monkeypatch.setattr(kf, 'resolve_flash_target_checkout', fake_resolve)
    assert kf.resolve_klipper_checkout('/req', persist=False) == (tmp_path, None)
    assert calls == [('klipper', '/req', False)]

    monkeypatch.setattr(kf, '_load_target_kconfig_state', lambda target, path: (target, path))
    assert kf._load_kconfig_state(tmp_path) == ('klipper', tmp_path)


def test_state_preview_save_build_and_flash_wrappers_map_legacy_keys(monkeypatch):
    calls = []
    monkeypatch.setattr(kf, 'get_flash_target_state', lambda target, path: {'checkout_path': '/c', 'configured': True})
    assert kf.get_klipper_firmware_state() == {'klipper_path': '/c', 'configured': True}

    def fake_preview(target, assignments, path):
        calls.append(('preview', target, assignments, path))
        return {'checkout_path': '/c', 'config_diff': 'x'}
    monkeypatch.setattr(kf, 'preview_flash_target_config', fake_preview)
    assert kf.preview_klipper_menuconfig([('MCU', 'RP2040')], '/c') == {
        'klipper_path': '/c', 'config_diff': 'x',
    }
    assert calls[-1] == ('preview', 'klipper', [('MCU', 'RP2040')], '/c')

    def fake_save(target, assignments, path):
        calls.append(('save', target, assignments, path))
        return {'checkout_path': '/c', 'saved': True}
    monkeypatch.setattr(kf, 'save_flash_target_config', fake_save)
    assert kf.save_klipper_menuconfig([], None) == {'klipper_path': '/c', 'saved': True}
    assert calls[-1] == ('save', 'klipper', [], None)

    monkeypatch.setattr(kf, 'build_flash_target', lambda target, path: {'checkout_path': '/c', 'ok': True})
    assert kf.build_klipper_firmware('/c') == {'klipper_path': '/c', 'ok': True}

    def fake_flash(target, path, device, method):
        calls.append(('flash', target, path, device, method))
        return {'checkout_path': '/c', 'flashed': True}
    monkeypatch.setattr(kf, 'flash_flash_target', fake_flash)
    assert kf.flash_klipper_firmware('/c', '/dev/ttyACM0', 'usb') == {
        'klipper_path': '/c', 'flashed': True,
    }
    assert calls[-1] == ('flash', 'klipper', '/c', '/dev/ttyACM0', 'usb')


def test_artifact_path_rejects_empty_and_nested_filenames():
    for bad in ('', '.', 'sub/klipper.bin', '../klipper.bin'):
        try:
            get_klipper_firmware_artifact_path(bad)
            assert False, f'Expected {bad!r} to be rejected'
        except ValueError as exc:
            assert 'Invalid artifact filename' in str(exc)


def test_artifact_path_raises_when_checkout_is_missing(monkeypatch):
    monkeypatch.setattr(kf, 'resolve_klipper_checkout', lambda *a, **k: (None, 'No checkout configured'))
    try:
        get_klipper_firmware_artifact_path('klipper.bin')
        assert False
    except FileNotFoundError as exc:
        assert 'No checkout configured' in str(exc)

    monkeypatch.setattr(kf, 'resolve_klipper_checkout', lambda *a, **k: (None, None))
    try:
        get_klipper_firmware_artifact_path('klipper.bin')
        assert False
    except FileNotFoundError as exc:
        assert 'Klipper checkout not found' in str(exc)


def test_artifact_path_raises_when_artifact_is_missing(monkeypatch, tmp_path):
    checkout = tmp_path / 'klipper'
    (checkout / 'out').mkdir(parents=True)
    monkeypatch.setattr(kf, 'resolve_klipper_checkout', lambda *a, **k: (checkout, None))
    try:
        get_klipper_firmware_artifact_path('missing.bin')
        assert False
    except FileNotFoundError as exc:
        assert 'Firmware artifact not found: missing.bin' in str(exc)

