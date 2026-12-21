"""FTI-002 — full diff-pipeline roundtrip on the Trident CRLF backup.

Converted 2026-12-21 (test-suite integrity audit) from a print-only
diagnostic that collected ZERO tests. It pins the raw-text re-derivation
law of `_config_update_to_config_file` (routes.py): a config parsed from
raw text, sent through the API models with NO changes, must re-export
byte-identical to the parser's normalized `raw_text` — that string IS
the frontend's originalTexts diff baseline, so any drift here makes
every diff in the UI show phantom changes. Measured at conversion:
byte-identical (19,966 chars, 722 LF lines — this file carries NO CR;
CRLF preservation is pinned by the import-upload tests, not here).

The second leg pins the economy law for a real change: editing exactly
one param value reddens exactly one line — comments, separators, and
layout are untouched by the rebuild.
"""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))

from parser.config_parser import parse_config  # noqa: E402
from parser.config_writer import smart_export  # noqa: E402
from models.config_models import (  # noqa: E402
    ConfigUpdate,
    ParamUpdate,
    SectionUpdate,
)
from api.routes import _config_update_to_config_file  # noqa: E402

CFG_PATH = ROOT / 'reference' / 'Trident_backup' / 'printer_data' / 'config' / 'printer.cfg'


@pytest.fixture(scope='module')
def parsed() -> dict:
    # Read with CRLF preserved — this is what a browser upload sends and
    # what the import endpoint receives.
    text = CFG_PATH.read_bytes().decode('utf-8')
    return json.loads(json.dumps(parse_config(text, 'printer.cfg').to_dict()))


def _rebuild(data: dict, change: tuple[str, str, str] | None = None):
    sections = []
    for s in data['sections']:
        params = []
        for p in s['params']:
            value = p['value']
            if (change and s['full_header'] == change[0]
                    and p['key'] == change[1] and not p['is_commented_out']):
                value = change[2]
            params.append(ParamUpdate(
                key=p['key'], value=value,
                is_commented_out=p['is_commented_out'], comment=p['comment'],
                separator=p.get('separator', ':'),
            ))
        sections.append(SectionUpdate(
            full_header=s['full_header'], section_type=s['section_type'],
            section_name=s['section_name'], params=params,
            header_comments=s.get('header_comments', []),
            trailing_comments=s.get('trailing_comments', []),
            is_commented_out=s.get('is_commented_out', False),
        ))
    cu = ConfigUpdate(
        filename=data['filename'], sections=sections,
        includes=data.get('includes', []),
        header_comments=data.get('header_comments', []),
        raw_text=data.get('raw_text', ''),
    )
    rebuilt = _config_update_to_config_file(cu)
    rebuilt.raw_text = cu.raw_text
    return rebuilt


def test_no_change_rebuild_is_byte_identical(parsed):
    exported = smart_export(_rebuild(parsed))
    assert exported == parsed['raw_text'], (
        'no-change API roundtrip drifted from raw_text — every UI diff '
        'would now show phantom edits'
    )


def test_single_param_change_touches_exactly_one_line(parsed):
    original = parsed['raw_text']
    exported = smart_export(_rebuild(parsed, ('mcu', 'baud', '115200')))
    ol, el = original.splitlines(), exported.splitlines()
    assert len(ol) == len(el), 'a value edit must never resize the file'
    changed = [i for i, (a, b) in enumerate(zip(ol, el)) if a != b]
    assert len(changed) == 1, f'value edit reddened {len(changed)} lines'
    assert 'baud' in ol[changed[0]], 'the only reddened line must be the edited param'
    assert el[changed[0]].strip() == 'baud: 115200'


def test_param_separators_survive_a_surgical_rebuild():
    """Round-2 review found the param-separator law unpinned. Klipper
    accepts both 'key: value' and 'key = value'; a surgical edit must
    never rewrite the untouched param's separator (phantom diff lines).
    Probed implementation detail: the law is enforced by the writer's
    line-level preservation, NOT by the API model's separator field —
    zeroing the converter's separator kept this test green (belt and
    braces). This test is the end-to-end law pin: it reddens whenever
    an untouched line's bytes change (either belt alone keeps it green
    — correctly — because the output law still holds)."""
    text = "[printer]\nmax_velocity = 200\nmax_accel: 3000\n"
    data = json.loads(json.dumps(parse_config(text, "printer.cfg").to_dict()))
    assert [prm["separator"] for prm in data["sections"][0]["params"]] == ["=", ":"]
    sections = [SectionUpdate(
        full_header="printer", section_type="printer", section_name="",
        params=[ParamUpdate(key=prm["key"],
                            value=("3100" if prm["key"] == "max_accel" else prm["value"]),
                            is_commented_out=prm["is_commented_out"],
                            comment=prm["comment"], separator=prm["separator"])
                for prm in data["sections"][0]["params"]],
        header_comments=[], trailing_comments=[], is_commented_out=False,
    )]
    cu = ConfigUpdate(filename="printer.cfg", sections=sections, includes=[],
                      header_comments=[], raw_text=data["raw_text"])
    rebuilt = _config_update_to_config_file(cu)
    rebuilt.raw_text = cu.raw_text
    exported = smart_export(rebuilt)
    assert "max_velocity = 200" in exported, "untouched '=' separator was rewritten"
    assert "max_accel: 3100" in exported
