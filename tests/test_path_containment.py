"""Path containment for the raw-path native routes (security-work 1.2).

Live probe (2026-11-22, pre-fix): GET /api/native/config-files?path=/etc
→ 200 with a /etc listing; POST /api/native/apply {"config_path": <any dir>}
→ wrote files anywhere the backend user could write. The fix: every
request-supplied path must resolve INSIDE an allowed root — the settings
config_path plus KWC_EXTRA_CONFIG_DIRS — with symlinks resolved
(Moonraker file_manager semantics: a symlink escaping the root is an
escape).
"""
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import api.native_routes as native_routes  # noqa: E402
from main import app  # noqa: E402
from services import path_containment  # noqa: E402

client = TestClient(app)


# ── pure helper ───────────────────────────────────────────────────────

def test_within_root_passes_outside_rejected(tmp_path):
    cfg = tmp_path / 'config'
    cfg.mkdir()
    (cfg / 'printer.cfg').write_text('[mcu]\n')
    assert path_containment.resolve_within_roots(
        str(cfg / 'printer.cfg'), [cfg]) == (cfg / 'printer.cfg').resolve()
    assert path_containment.resolve_within_roots(
        str(cfg), [cfg]) == cfg.resolve()
    # 'real path inside, ugly spelling' normalizes through.
    assert path_containment.resolve_within_roots(
        str(cfg / '..' / 'config' / 'printer.cfg'), [cfg]
    ) == (cfg / 'printer.cfg').resolve()
    with pytest.raises(ValueError):
        path_containment.resolve_within_roots(str(tmp_path / 'other'), [cfg])
    with pytest.raises(ValueError):
        path_containment.resolve_within_roots('/etc', [cfg])


def test_error_names_the_escape_hatch(tmp_path):
    cfg = tmp_path / 'config'
    cfg.mkdir()
    with pytest.raises(ValueError, match='KWC_EXTRA_CONFIG_DIRS'):
        path_containment.resolve_within_roots('/etc', [cfg])


def test_symlink_outside_is_escape_inside_is_fine(tmp_path):
    cfg = tmp_path / 'config'
    cfg.mkdir()
    outside = tmp_path / 'elsewhere'
    outside.mkdir()
    (outside / 'kamp.cfg').write_text('[gcode_macro KAMP]\n')
    (cfg / 'kamp.cfg').symlink_to(outside / 'kamp.cfg')          # escapes
    (cfg / 'local-link').symlink_to(cfg)                          # loops back in
    with pytest.raises(ValueError):
        path_containment.resolve_within_roots(str(cfg / 'kamp.cfg'), [cfg])
    assert path_containment.resolve_within_roots(
        str(cfg / 'local-link'), [cfg]) == cfg.resolve()


def test_nonexistent_inside_root_is_allowed(tmp_path):
    # apply writes NEW files; containment must not require existence.
    cfg = tmp_path / 'config'
    cfg.mkdir()
    resolved = path_containment.resolve_within_roots(
        str(cfg / 'brand-new.cfg'), [cfg])
    assert resolved == (cfg / 'brand-new.cfg').resolve()


def test_extra_dirs_env_expands_roots(tmp_path, monkeypatch):
    cfg = tmp_path / 'config'
    extra = tmp_path / 'klippers'
    cfg.mkdir()
    extra.mkdir()
    monkeypatch.setenv('KWC_EXTRA_CONFIG_DIRS', str(extra))
    assert cfg in path_containment.config_roots(str(cfg))
    assert extra in path_containment.config_roots(str(cfg))
    assert path_containment.resolve_within_roots(
        str(extra / 'moonraker-obico.cfg'), path_containment.config_roots(str(cfg))
    ) == (extra / 'moonraker-obico.cfg').resolve()


# ── route level ───────────────────────────────────────────────────────

@pytest.fixture
def config_dir(tmp_path, monkeypatch):
    cfg = tmp_path / 'printer_data' / 'config'
    cfg.mkdir(parents=True)
    (cfg / 'printer.cfg').write_text(
        '[virtual_sdcard]\npath: gcodes\n', encoding='utf-8')
    monkeypatch.setattr(native_routes, 'load_settings',
                        lambda: {'config_path': str(cfg)})
    monkeypatch.delenv('KWC_EXTRA_CONFIG_DIRS', raising=False)
    return cfg


def test_config_files_listing_escapes_are_400(config_dir, tmp_path):
    resp = client.get('/api/native/config-files', params={'path': '/etc'})
    assert resp.status_code == 400
    assert 'KWC_EXTRA_CONFIG_DIRS' in resp.text
    # Inside the root still works, and the no-arg default is untouched.
    ok = client.get('/api/native/config-files',
                    params={'path': str(config_dir)})
    assert ok.status_code == 200
    default = client.get('/api/native/config-files')
    assert default.status_code == 200
    assert default.json()['config_path'] == str(config_dir)


def test_config_files_read_escape_is_400(config_dir, tmp_path):
    (tmp_path / 'elsewhere').mkdir()
    resp = client.post('/api/native/config-files/read', json={
        'config_path': str(tmp_path / 'elsewhere'),
        'filenames': ['x.cfg'],
    })
    assert resp.status_code == 400
    assert 'KWC_EXTRA_CONFIG_DIRS' in resp.text


def test_apply_escape_is_400_and_writes_nothing(config_dir, tmp_path):
    outside = tmp_path / 'scratch'
    outside.mkdir()
    resp = client.post('/api/native/apply', json={
        'config_path': str(outside),
        'files': {'evil.cfg': '[mcu]\n'},
    })
    assert resp.status_code == 400
    assert 'KWC_EXTRA_CONFIG_DIRS' in resp.text
    assert list(outside.iterdir()) == []
    # Legitimate apply inside the root still lands.
    ok = client.post('/api/native/apply', json={
        'files': {'extra.cfg': '[gcode_macro HI]\ngcode:\n    G28\n'},
    })
    assert ok.status_code == 200
    assert (config_dir / 'extra.cfg').is_file()


def test_apply_symlinked_target_is_400(config_dir, tmp_path):
    # A pre-existing symlink inside the config dir that points OUT must
    # not become a write primitive to its target.
    outside = tmp_path / 'victim.cfg'
    outside.write_text('PRECIOUS\n', encoding='utf-8')
    (config_dir / 'link.cfg').symlink_to(outside)
    resp = client.post('/api/native/apply', json={
        'files': {'link.cfg': '[mcu]\n'},
    })
    assert resp.status_code == 400
    assert outside.read_text(encoding='utf-8') == 'PRECIOUS\n'


# ── save path vs symlinked files (Obico/Mainsail installer pattern) ──
#
# Installers symlink their .cfg INTO the config dir with the bytes
# living OUTSIDE (moonraker-obico's include_cfgs, mainsail-config).
# The project reads them fine, so every whole-project save re-sends
# them — and the write-side containment used to 400 the WHOLE save on
# those untouched bytes, while having already written every file that
# came earlier in the payload (the same partial-application hole the
# ROUND-2 delete pre-pass fixed for deletes). Contract now: deletes
# AND writes are validated up front (400 = nothing touched), the extra
# roots honored on save exactly as on read, and an out-of-root file
# whose bytes are unchanged is a no-op SKIP, never a failure.

def test_apply_unchanged_symlink_is_skipped_not_400(config_dir, tmp_path):
    outside = tmp_path / 'moonraker-obico' / 'include_cfgs'
    outside.mkdir(parents=True)
    target = outside / 'macros.cfg'
    target.write_text('[gcode_macro OBICO]\n', encoding='utf-8')
    (config_dir / 'obico_macros.cfg').symlink_to(target)
    resp = client.post('/api/native/apply', json={'files': {
        'printer.cfg': '[virtual_sdcard]\npath: gcodes  # edited\n',
        'obico_macros.cfg': '[gcode_macro OBICO]\n',  # untouched bytes
    }})
    assert resp.status_code == 200
    assert 'edited' in (config_dir / 'printer.cfg').read_text(encoding='utf-8')
    assert target.read_text(encoding='utf-8') == '[gcode_macro OBICO]\n'
    body = resp.json()
    assert body['skipped'] == ['obico_macros.cfg']
    assert 'obico_macros.cfg' not in body['files']


def test_apply_modified_symlink_writes_nothing_at_all(config_dir, tmp_path):
    victim = tmp_path / 'victim.cfg'
    victim.write_text('PRECIOUS\n', encoding='utf-8')
    (config_dir / 'link.cfg').symlink_to(victim)
    resp = client.post('/api/native/apply', json={'files': {
        'printer.cfg': '[virtual_sdcard]\npath: gcodes  # changed\n',
        'link.cfg': 'MUTATED\n',  # a real mutation outside the root
    }})
    assert resp.status_code == 400
    assert 'symlink escape' in resp.text
    assert 'KWC_EXTRA_CONFIG_DIRS' in resp.text        # names the fix
    # 400 must mean NOTHING was touched — no partial application.
    assert (config_dir / 'printer.cfg').read_text(
        encoding='utf-8') == '[virtual_sdcard]\npath: gcodes\n'
    assert victim.read_text(encoding='utf-8') == 'PRECIOUS\n'


def test_apply_symlink_to_nonregular_never_opens_or_skips(config_dir, tmp_path):
    # The no-op comparison must not OPEN whatever the symlink points
    # at: a symlinked FIFO would block the request thread forever.
    # Non-regular targets count as mutations -> immediate 400.
    fifo = tmp_path / 'pipe'
    os.mkfifo(fifo)
    (config_dir / 'pipe.cfg').symlink_to(fifo)
    resp = client.post('/api/native/apply', json={'files': {
        'printer.cfg': 'X',  # would be the partial-write victim
        'pipe.cfg': 'anything\n',
    }})
    assert resp.status_code == 400
    assert (config_dir / 'printer.cfg').read_text(
        encoding='utf-8') == '[virtual_sdcard]\npath: gcodes\n'
    # Deterministic companion: /dev/null READS CLEANLY (b''), so a
    # neutered S_ISREG guard would byte-equal content='' and SKIP (200)
    # instead of refusing — this half goes RED, not hangs, if the
    # regular-file gate is removed.
    (config_dir / 'null.cfg').symlink_to('/dev/null')
    resp2 = client.post('/api/native/apply', json={'files': {'null.cfg': ''}})
    assert resp2.status_code == 400


def test_apply_nul_in_filename_is_400_not_500(config_dir):
    # resolve() raises ValueError on embedded NUL — it must arrive as
    # the uniform 'Invalid filename' 400, never a 500 traceback.
    for payload in ({'files': {'evil\x00.cfg': 'x'}},
                    {'files': {}, 'deleted': ['evil\x00.cfg']}):
        resp = client.post('/api/native/apply', json=payload)
        assert resp.status_code == 400
        assert 'Invalid filename' in resp.text


def test_apply_delete_removes_dangling_inroot_symlink(config_dir):
    # A deleted name that is a dangling symlink (resolves inside the
    # root, is_file() False) must have the LINK removed — silently
    # leaving it behind means the printer still ships it on next boot.
    (config_dir / 'ghost.cfg').symlink_to(config_dir / 'nowhere.cfg')
    resp = client.post('/api/native/apply', json={
        'files': {}, 'deleted': ['ghost.cfg']})
    assert resp.status_code == 200
    assert 'ghost.cfg' in resp.json()['removed']
    assert not config_dir.joinpath('ghost.cfg').exists()
    assert not config_dir.joinpath('ghost.cfg').is_symlink()


def test_apply_symlink_target_in_extra_dirs_is_writable(config_dir, tmp_path,
                                                        monkeypatch):
    # KWC_EXTRA_CONFIG_DIRS already expands the roots on the READ side;
    # save must honor the same roots, or the documented escape hatch
    # cannot fix a symlinked install.
    extra = tmp_path / 'obico_include'
    extra.mkdir()
    target = extra / 'macros.cfg'
    target.write_text('[gcode_macro OBICO]\n', encoding='utf-8')
    (config_dir / 'obico_macros.cfg').symlink_to(target)
    monkeypatch.setenv('KWC_EXTRA_CONFIG_DIRS', str(extra))
    resp = client.post('/api/native/apply', json={'files': {
        'obico_macros.cfg': '[gcode_macro OBICO]\n# edited\n',
    }})
    assert resp.status_code == 200
    assert target.read_text(encoding='utf-8').endswith('# edited\n')


def test_apply_delete_symlink_follows_the_same_roots(config_dir, tmp_path,
                                                     monkeypatch):
    extra = tmp_path / 'obico_include'
    extra.mkdir()
    target = extra / 'macros.cfg'
    target.write_text('[gcode_macro OBICO]\n', encoding='utf-8')
    link = config_dir / 'obico_macros.cfg'
    link.symlink_to(target)
    # No escape hatch set: the delete stays refused, link untouched.
    refused = client.post('/api/native/apply', json={
        'files': {}, 'deleted': ['obico_macros.cfg']})
    assert refused.status_code == 400
    assert link.is_symlink()
    # With the extra dir added, the link sits in-root ENOUGH to delete:
    # unlink() removes the LINK, never the target bytes.
    monkeypatch.setenv('KWC_EXTRA_CONFIG_DIRS', str(extra))
    ok = client.post('/api/native/apply', json={
        'files': {}, 'deleted': ['obico_macros.cfg']})
    assert ok.status_code == 200
    assert not link.exists() and not link.is_symlink()
    assert target.exists()
