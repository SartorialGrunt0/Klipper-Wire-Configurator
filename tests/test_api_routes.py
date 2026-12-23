"""Tests for the main config editor API routes (api/routes.py).

Covers import/parse, validate, export, generate, examples, reference docs,
schema lookup, project persistence, and warning
acknowledgements — the core workflow endpoints the frontend uses.
"""
import re
import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import api.routes as routes  # noqa: E402
import api.ai_routes as ai_routes  # noqa: E402
from main import app  # noqa: E402


client = TestClient(app)

SIMPLE_CFG = """[printer]
kinematics: corexy
max_velocity: 500
max_accel: 5000

[mcu]
serial: /dev/serial/by-id/usb-klipper
"""

PROJECT_CFG = """[printer]
kinematics: corexy
max_velocity: 500
max_accel: 5000

[mcu]
serial: /dev/serial/by-id/usb-klipper

[include other.cfg]
"""

OTHER_CFG = """[extruder]
step_pin: PA0
heater_pin: PA1
sensor_pin: PA2
"""


def _section(section_type, params, full_header=None):
    return {
        "full_header": full_header or section_type,
        "section_type": section_type,
        "section_name": "",
        "line_number": 0,
        "params": [
            {
                "key": k,
                "value": v,
                "is_commented_out": False,
                "comment": "",
                "separator": ":",
            }
            for k, v in params.items()
        ],
        "header_comments": [],
        "trailing_comments": [],
        "is_commented_out": False,
    }


def _config_update(filename="printer.cfg", sections=None, includes=None, raw_text=None):
    return {
        "filename": filename,
        "sections": sections or [
            _section("printer", {
                "kinematics": "corexy",
                "max_velocity": "500",
                "max_accel": "5000",
            }),
            _section("mcu", {"serial": "/dev/serial/by-id/usb-klipper"}),
        ],
        "includes": includes or [],
        "header_comments": [],
        "raw_text": raw_text,
    }


# ── Import / Parse ──────────────────────────────────────────────────────


def test_import_single_cfg(tmp_path):
    response = client.post(
        '/api/import',
        files={'file': ('printer.cfg', SIMPLE_CFG.encode(), 'text/plain')},
    )

    assert response.status_code == 200
    body = response.json()
    assert body['config']['filename'] == 'printer.cfg'
    section_types = {s['section_type'] for s in body['config']['sections']}
    assert 'printer' in section_types
    assert 'mcu' in section_types
    assert 'validation' in body
    assert 'board_info' in body


def test_import_project_multi_file():
    response = client.post(
        '/api/import-project',
        files=[
            ('files', ('printer.cfg', PROJECT_CFG.encode(), 'text/plain')),
            ('files', ('other.cfg', OTHER_CFG.encode(), 'text/plain')),
        ],
    )

    assert response.status_code == 200
    body = response.json()
    assert set(body['files'].keys()) == {'printer.cfg', 'other.cfg'}
    assert body['project']['main_file'] == 'printer.cfg'
    assert body['project']['file_count'] == 2
    # Include in printer.cfg resolves to the imported other.cfg.
    assert body['project']['includes'] == [{
        'path': 'other.cfg',
        'resolved': True,
        'filename': 'other.cfg',
    }]
    # MCU discovered from printer.cfg.
    mcu_names = [m['name'] for m in body['project']['mcus']]
    assert mcu_names == ['']


def test_import_project_ignores_non_cfg():
    response = client.post(
        '/api/import-project',
        files=[
            ('files', ('notes.txt', b'not a config', 'text/plain')),
            ('files', ('printer.cfg', SIMPLE_CFG.encode(), 'text/plain')),
        ],
    )

    assert response.status_code == 200
    assert set(response.json()['files'].keys()) == {'printer.cfg'}


def _legacy_store_snapshot() -> set[str]:
    """Files under the retired user-config store and the projects directory.

    Both used to be written by the deleted local-save endpoints. Import parses,
    it never persists (REQ-CONF-01) — so neither may grow.
    """
    backend = Path(__file__).resolve().parents[1] / 'backend'
    files: set[str] = set()
    for sub in ('user_configs', 'projects'):
        base = backend / sub
        if not base.exists():
            continue
        files |= {
            f'{sub}/{p.relative_to(base)}' for p in base.rglob('*') if p.is_file()
        }
    return files


def test_import_single_cfg_writes_nothing_to_disk():
    before = _legacy_store_snapshot()

    response = client.post(
        '/api/import',
        files={'file': ('printer.cfg', SIMPLE_CFG.encode(), 'text/plain')},
    )

    assert response.status_code == 200
    assert _legacy_store_snapshot() == before


def test_import_project_writes_nothing_to_disk():
    before = _legacy_store_snapshot()

    response = client.post(
        '/api/import-project',
        files=[
            ('files', ('printer.cfg', PROJECT_CFG.encode(), 'text/plain')),
            ('files', ('other.cfg', OTHER_CFG.encode(), 'text/plain')),
        ],
    )

    assert response.status_code == 200
    assert _legacy_store_snapshot() == before


def test_import_project_no_cfg_files():
    response = client.post(
        '/api/import-project',
        files=[('files', ('notes.txt', b'not a config', 'text/plain'))],
    )

    assert response.status_code == 400
    assert response.json()['detail'] == 'No .cfg files found in upload'


def test_parse_text():
    response = client.post('/api/parse', json={'text': SIMPLE_CFG, 'filename': 'printer.cfg'})

    assert response.status_code == 200
    body = response.json()
    assert body['config']['filename'] == 'printer.cfg'
    assert body['config']['sections'][0]['section_type'] == 'printer'
    assert 'validation' in body


# ── Validate ────────────────────────────────────────────────────────────


def test_validate_config():
    response = client.post('/api/validate', json=_config_update())

    assert response.status_code == 200
    body = response.json()
    assert isinstance(body, dict)
    assert 'errors' in body or 'warnings' in body or 'sections' in body


def test_validate_project():
    response = client.post('/api/validate-project', json={
        'config_files': [
            _config_update(),
            _config_update(filename='other.cfg', sections=[
                _section('extruder', {
                    'step_pin': 'PA0',
                    'heater_pin': 'PA1',
                    'sensor_pin': 'PA2',
                }),
            ]),
        ],
    })

    assert response.status_code == 200
    body = response.json()
    assert set(body['files'].keys()) == {'printer.cfg', 'other.cfg'}


# ── Export ──────────────────────────────────────────────────────────────


def test_export_config_returns_cfg_text():
    response = client.post('/api/export', json=_config_update(raw_text=SIMPLE_CFG))

    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/plain')
    assert '[printer]' in response.text
    assert 'kinematics: corexy' in response.text
    assert '[mcu]' in response.text


def test_export_rejects_escaping_filenames(tmp_path):
    # ConfigUpdate.filename containment lives at the model edge: every
    # consumer inherits the 422 before the route body runs. Pinned here via
    # the live /api/export entrance after the server-projects surface was
    # retired.
    for bad in ('../escaped.cfg',
                str(tmp_path / 'abs.cfg'),      # absolute join replaces base
                'sub/../../escaped2.cfg',
                'a\x00b.cfg',                   # NUL crashes the join
                '',
                'sub/',                         # trailing slash: pathlib drops
                                                # the empty segment
                'a//b.cfg'):                    # empty interior segment
        resp = client.post('/api/export', json=_config_update(filename=bad))
        assert resp.status_code == 422, bad


def test_export_allows_plain_and_nested_filenames():
    # Containment, not basename-maximalism: real Klipper installs include
    # '[include calibrations/shell.cfg]', so inner separators are legal as
    # long as the join cannot leave its directory.
    for legal in ('printer.cfg', 'calib/shell.cfg', 'a..b.cfg', './nested/x.cfg'):
        resp = client.post(
            '/api/export',
            json=_config_update(filename=legal, raw_text=SIMPLE_CFG),
        )
        assert resp.status_code == 200, legal


def test_export_project_returns_files():
    response = client.post('/api/export-project', json={
        'project': {
            'name': 'test-project',
            'config_files': [
                _config_update(raw_text=SIMPLE_CFG),
                _config_update(filename='other.cfg', sections=[
                    _section('extruder', {
                        'step_pin': 'PA0',
                        'heater_pin': 'PA1',
                        'sensor_pin': 'PA2',
                    }),
                ], raw_text=OTHER_CFG),
            ],
            'graph_layout': {'nodes': [], 'edges': []},
        },
    })

    assert response.status_code == 200
    body = response.json()
    assert set(body['files'].keys()) == {'printer.cfg', 'other.cfg'}
    assert '[extruder]' in body['files']['other.cfg']


# ── Generate ────────────────────────────────────────────────────────────


def test_generate_blank_corexy():
    response = client.post('/api/generate', json={'template': None, 'kinematics': 'corexy'})

    assert response.status_code == 200
    body = response.json()
    section_types = {s['section_type'] for s in body['config']['sections']}
    assert 'printer' in section_types
    assert 'mcu' in section_types
    assert 'extruder' in section_types
    printer = next(s for s in body['config']['sections'] if s['section_type'] == 'printer')
    assert any(p['key'] == 'kinematics' and p['value'] == 'corexy' for p in printer['params'])


def test_generate_from_template(monkeypatch):
    # Reference examples are bundled and tracked in git.
    response = client.post('/api/generate', json={
        'template': 'generic-bigtreetech-manta-m4p.cfg',
        'kinematics': 'cartesian',
    })

    assert response.status_code == 200
    body = response.json()
    assert body['config']['filename'] == 'printer.cfg'
    assert len(body['config']['sections']) > 0


def test_generate_template_not_found():
    response = client.post('/api/generate', json={'template': 'does-not-exist.cfg'})

    assert response.status_code == 404


# ── Examples ────────────────────────────────────────────────────────────


def test_list_examples():
    response = client.get('/api/examples')

    assert response.status_code == 200
    body = response.json()
    assert isinstance(body['examples'], list)
    assert len(body['examples']) > 0
    assert 'filename' in body['examples'][0]


def test_search_examples_with_query():
    response = client.get('/api/examples/search', params={'q': 'manta'})

    assert response.status_code == 200
    body = response.json()
    assert isinstance(body['results'], list)
    assert all('manta' in ex['name'].lower() for ex in body['results'])


def test_get_example_by_filename():
    response = client.get('/api/examples/generic-bigtreetech-manta-m4p.cfg')

    assert response.status_code == 200
    body = response.json()
    assert body['config']['filename'] == 'generic-bigtreetech-manta-m4p.cfg'
    assert body['raw_text'].strip()


def test_get_example_rejects_path_traversal():
    # Encoded slashes are rejected by the framework before the route (404);
    # the route's own guard catches any filename containing "..".
    response = client.get('/api/examples/foo..bar.cfg')

    assert response.status_code == 400
    assert response.json()['detail'] == 'Invalid filename'


def test_get_example_not_found():
    response = client.get('/api/examples/nope.cfg')

    assert response.status_code == 404


# ── Reference docs ──────────────────────────────────────────────────────


def test_get_config_reference():
    response = client.get('/api/reference/config-reference')

    assert response.status_code == 200
    assert '# ' in response.json()['content']
    # source labels WHICH docset was served: the installed Klipper repo's
    # docs (version-matched to the user's firmware) or the bundled mirror.
    assert response.json()['source'] in ('installed', 'bundled')


def test_get_klipper_doc():
    response = client.get('/api/reference/klipper-docs/Bed_Mesh.md')

    assert response.status_code == 200
    body = response.json()
    assert body['filename'] == 'Bed_Mesh.md'
    assert body['content'].startswith('# Bed Mesh')


def test_get_klipper_doc_rejects_bad_filename():
    # Non-.md filenames are rejected by the route's guard.
    response = client.get('/api/reference/klipper-docs/printer.cfg')

    assert response.status_code == 400
    assert response.json()['detail'] == 'Invalid doc filename'


def test_get_klipper_doc_not_found():
    response = client.get('/api/reference/klipper-docs/Nope.md')

    assert response.status_code == 404


# ── Schema ──────────────────────────────────────────────────────────────


def test_get_all_schemas():
    response = client.get('/api/schema')

    assert response.status_code == 200
    schemas = response.json()['schemas']
    assert 'printer' in schemas
    assert 'mcu' in schemas
    assert 'extruder' in schemas
    assert 'section_type' in schemas['printer']
    assert 'params' in schemas['printer']


def test_get_section_schema():
    response = client.get('/api/schema/extruder')

    assert response.status_code == 200
    body = response.json()
    assert body['section_type'] == 'extruder'
    assert any(p['name'] == 'heater_pin' for p in body['params'])


def test_get_section_schema_unknown():
    response = client.get('/api/schema/not_a_real_section')

    assert response.status_code == 404


# ── Projects ────────────────────────────────────────────────────────────


def test_save_and_list_and_load_project(monkeypatch, tmp_path):
    monkeypatch.setattr(routes, 'PROJECTS_DIR', tmp_path)

    save_resp = client.post('/api/projects/save', json={
        'name': 'My Test Project',
        'config_files': [_config_update()],
        'graph_layout': {
            'nodes': [{
                'id': 'n1',
                'type': 'hardware',
                'component_type': 'mainboard',
                'section_header': 'mcu',
                'label': 'Spider',
            }],
            'edges': [],
        },
    })

    assert save_resp.status_code == 200
    assert save_resp.json() == {'status': 'saved', 'name': 'My Test Project'}

    list_resp = client.get('/api/projects')
    assert list_resp.status_code == 200
    assert list_resp.json()['projects'] == [{
        'name': 'My Test Project',
        'files': ['printer.cfg'],
        'has_layout': True,
    }]

    load_resp = client.get('/api/projects/My%20Test%20Project')
    assert load_resp.status_code == 200
    body = load_resp.json()
    assert body['name'] == 'My Test Project'
    assert 'printer.cfg' in body['configs']
    assert body['layout'] is not None
    assert body['layout']['nodes'][0]['id'] == 'n1'


def _project_save_payload(filename):
    return {
        'name': 'p',
        'config_files': [_config_update(filename=filename)],
        'graph_layout': {'nodes': [], 'edges': []},
    }


def test_project_save_rejects_escaping_filenames(monkeypatch, tmp_path):
    # (project_dir / filename).write_text used to join '..' segments and
    # absolute paths straight OUT of the projects sandbox — an
    # arbitrary-path write reachable from any LAN peer or drive-by page
    # (CORS *, host guard admits direct LAN-IP POSTs). Rejection lives at
    # the model edge (ConfigUpdate.filename), so the whole body 422s
    # before the route runs: the projects dir stays completely empty.
    monkeypatch.setattr(routes, 'PROJECTS_DIR', tmp_path)
    for bad in ('../escaped.cfg',
                str(tmp_path / 'abs.cfg'),      # absolute join replaces base
                'sub/../../escaped2.cfg',
                'a\x00b.cfg',                   # was a 500 via write_text
                '',
                'sub/',                         # trailing slash: writes file
                                                # named 'sub', or 500s via
                                                # IsADirectoryError when a
                                                # crafted save made it a dir
                'a//b.cfg'):                    # empty interior segment
        resp = client.post('/api/projects/save',
                           json=_project_save_payload(bad))
        assert resp.status_code == 422, bad
    assert list(tmp_path.iterdir()) == []


def test_project_save_allows_plain_and_nested_filenames(monkeypatch, tmp_path):
    # Containment, not basename-maximalism: real Klipper installs include
    # '[include calibrations/shell.cfg]', so inner separators are legal as
    # long as the join cannot leave project_dir.
    monkeypatch.setattr(routes, 'PROJECTS_DIR', tmp_path)
    payload = {
        'name': 'p',
        'config_files': [_config_update(filename='printer.cfg'),
                         _config_update(filename='calib/shell.cfg'),
                         _config_update(filename='a..b.cfg'),
                         _config_update(filename='./nested/x.cfg')],
        'graph_layout': {'nodes': [], 'edges': []},
    }
    resp = client.post('/api/projects/save', json=payload)
    assert resp.status_code == 200
    assert (tmp_path / 'p' / 'printer.cfg').is_file()
    assert (tmp_path / 'p' / 'calib' / 'shell.cfg').is_file()
    # '..' as a name SUBSTRING stays legal (pathlib only treats it as a
    # parent ref when it's a whole segment); './' prefix is dot-stripped.
    assert (tmp_path / 'p' / 'a..b.cfg').is_file()
    assert (tmp_path / 'p' / 'nested' / 'x.cfg').is_file()
    # Containment sweep: nothing may land outside project_dir ('..' on a
    # Path is a lexical parent join, so a literal exists() check on it is
    # vacuous — assert the sandbox root holds only the project dir).
    assert [f.name for f in tmp_path.iterdir()] == ['p']


def test_save_project_invalid_name(monkeypatch, tmp_path):
    monkeypatch.setattr(routes, 'PROJECTS_DIR', tmp_path)

    response = client.post('/api/projects/save', json={
        'name': '!!!',
        'config_files': [],
        'graph_layout': {'nodes': [], 'edges': []},
    })

    assert response.status_code == 400
    assert response.json()['detail'] == 'Invalid project name'


def test_load_project_not_found(monkeypatch, tmp_path):
    monkeypatch.setattr(routes, 'PROJECTS_DIR', tmp_path)

    response = client.get('/api/projects/Missing')

    assert response.status_code == 404
    assert response.json()['detail'] == 'Project not found'


# ── Config saving / loading ─────────────────────────────────────────────


# ── Warning acknowledgements ────────────────────────────────────────────


def test_acknowledge_warning(monkeypatch, tmp_path):
    monkeypatch.setenv('KWC_LAYOUT_DIR', str(tmp_path))

    response = client.post('/api/warning-acknowledgements', json={
        'section': _section('my_plugin_section', {'some_param': '1'}),
    })

    assert response.status_code == 200
    body = response.json()
    assert body['status'] == 'acknowledged'
    assert Path(body['file']).name == 'acknowledged_warnings.cfg'
    ack_file = tmp_path / 'acknowledged_warnings.cfg'
    assert ack_file.exists()
    assert '[my_plugin_section]' in ack_file.read_text(encoding='utf-8')


# ── Tool advertisement (_build_mcp_tool_context) ─────────────────────────


def test_tool_context_advertises_exposed_tools():
    ctx = ai_routes._build_mcp_tool_context()
    for tool in (
        "list_klipper_docs",
        "search_user_configs",
        "list_user_configs",
        "generate_macro_template",
    ):
        assert f"- {tool}:" in ctx, f"{tool} should be advertised"


def test_tool_context_shows_specialized_tools():
    # Niche helpers are always visible (native/text parity), grouped under a
    # "Specialized tools" heading rather than hidden or conditionally added.
    ctx = ai_routes._build_mcp_tool_context()
    assert "Specialized tools (use only for specific problems):" in ctx
    assert "- detect_board:" in ctx
    assert "- calculate_rotation_distance:" in ctx


def test_tool_context_snippets_match_registered_tools():
    # Every advertised snippet (main + specialized) must map to a real
    # registered MCP tool, so a rename/typo can't silently advertise a tool
    # that the executor doesn't know.
    registered = {t["name"] for t in ai_routes._mcp_server._list_tools()}
    advertised = set(ai_routes._MCP_TOOL_SNIPPETS) | set(
        ai_routes._SPECIALIZED_TOOL_SNIPPETS
    )
    assert advertised <= registered, (
        f"advertised tools not registered: {advertised - registered}"
    )


def test_tool_context_snippets_cover_schema_params():
    # Text-protocol models learn tools ONLY from these snippets (no JSON
    # schema is sent), so every inputSchema param of an advertised tool must
    # appear in the snippet — or be explicitly skipped because its default is
    # safe. This is the lock that keeps text and native protocols in sync:
    # adding a param to a tool schema fails this test until the snippet is
    # updated (or the param is consciously skipped with a reason).
    schema_by_name = {t["name"]: t for t in ai_routes._mcp_server._list_tools()}
    # Params intentionally omitted from snippets (safe defaults / niche use).
    skipped: dict[str, set[str]] = {
        "validate_klipper_config": {"filename"},  # default 'printer.cfg'
        "validate_macro": {  # optional bed-bounds/no-go checks
            "bed_x", "bed_y", "max_z",
            "probe_offset_x", "probe_offset_y", "no_go_zones",
        },
        "generate_macro_template": {  # park/retract defaults are fine
            "park_x", "park_y", "park_z",
            "retract_distance", "retract_speed",
        },
        "calculate_rotation_distance": {  # niche math tool: method suffices
            "pitch", "starts", "pulley_teeth", "belt_pitch",
            "motor_steps", "microsteps", "steps_per_mm",
        },
    }
    all_snippets = dict(ai_routes._MCP_TOOL_SNIPPETS)
    all_snippets.update(ai_routes._SPECIALIZED_TOOL_SNIPPETS)
    missing: dict[str, list[str]] = {}
    for name, snippet in all_snippets.items():
        params = set(schema_by_name[name]["inputSchema"].get("properties", {}))
        params -= skipped.get(name, set())
        absent = sorted(
            p for p in params
            if not re.search(rf"\b{re.escape(p)}\b", snippet)
        )
        if absent:
            missing[name] = absent
    assert not missing, (
        "text snippets missing schema params (add them or skip explicitly): "
        f"{missing}"
    )


# ── Retired local-storage endpoints (non-native mode removal) ────────────
# Import stages in the session and Apply writes the host config dir. Nothing
# may repopulate the retired user_configs store, so both routes are gone
# rather than merely unused.


def test_local_storage_endpoints_are_gone():
    # Assert on the OpenAPI path map. app.routes is NOT usable here: FastAPI
    # keeps included routers as opaque `_IncludedRouter` objects with path='',
    # so a route-table scan sees no /api/* route at all — that is how the first
    # version of this test passed with POST /api/configs/save re-registered and
    # serving 200.
    paths = app.openapi().get('paths', {})

    # Anti-vacuity guard: only meaningful if the map is actually populated.
    assert '/api/native/status' in paths

    assert '/api/configs/save' not in paths
    assert '/api/project/load-saved' not in paths
