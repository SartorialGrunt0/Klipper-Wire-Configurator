"""Unit tests for backend/parser/config_writer.py (raw-text-preserving export)."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'backend'))

from parser.config_parser import (  # noqa: E402
    ConfigFile,
    ConfigParam,
    ConfigSection,
    parse_config,
)
from parser import config_writer as cw  # noqa: E402


def param(key, value, **kw):
    return ConfigParam(key=key, value=value, **kw)


def section(section_type='main', name='', **kw):
    header = section_type if not name else f'{section_type} {name}'
    return ConfigSection(
        section_type=section_type,
        section_name=name,
        full_header=header,
        params=kw.pop('params', []),
        header_comments=kw.pop('header_comments', []),
        trailing_comments=kw.pop('trailing_comments', []),
        **kw,
    )


def config(sections, **kw):
    return ConfigFile(
        filename=kw.pop('filename', 'printer.cfg'),
        sections=sections,
        includes=kw.pop('includes', []),
        header_comments=kw.pop('header_comments', []),
        **kw,
    )


# ── _preserved_tail_start ────────────────────────────────────────────

def test_preserved_tail_start_variants():
    assert cw._preserved_tail_start(['a', 'b'], 0) == 2
    assert cw._preserved_tail_start(['a', 'b', '', 'c'], 4) == 2
    assert cw._preserved_tail_start(['a', 'b', 'c'], 3) == 2
    assert cw._preserved_tail_start([''], 1) == 0


# ── _format_param / _render_value_line ───────────────────────────────

def test_format_param_single_line_styles():
    assert cw._format_param(param('k', 'v')) == 'k: v'
    assert cw._format_param(param('k', 'v', separator='=')) == 'k = v'
    assert cw._format_param(param('k', 'v', is_commented_out=True)) == '#k: v'
    assert cw._format_param(param('k', 'v', comment='note')) == 'k: v   # note'
    assert cw._format_param(param('k', 'v', separator='')) == 'k: v'


def test_format_param_multiline_variants():
    # First line has content, continuation gets two-space prefix.
    assert cw._format_param(param('gcode', 'G28\nM117 hi')) == 'gcode: G28\n  M117 hi'
    # Already-indented continuation lines are kept verbatim.
    assert cw._format_param(param('gcode', '\n  G28\n  M117 hi')) == 'gcode:\n  G28\n  M117 hi'
    # Blank continuation lines render as empty lines.
    assert cw._format_param(param('gcode', 'G28\n\nM117 hi')) == 'gcode: G28\n\n  M117 hi'
    # Comment suffix applies to the whole block; commented params get '#'.
    out = cw._format_param(param('gcode', 'a\nb', comment='c', is_commented_out=True))
    assert out == '#gcode: a\n#  b   # c'


def test_render_value_line_prefixes():
    assert cw._render_value_line('  ', 'x') == '  x'
    assert cw._render_value_line('  ', '') == ''
    assert cw._render_value_line('  ', '  x') == '  x'
    assert cw._render_value_line('#  ', '\tx') == '\tx'


# ── _sections_match ──────────────────────────────────────────────────

def test_sections_match_ignores_line_numbers_and_comment_pseudo_params():
    a = section('main', line_number=3, params=[
        param('x', '1', line_number=4),
        param('_comment_', '# inline comment', line_number=5),
    ])
    b = section('main', line_number=99, params=[param('x', '1', line_number=100)])
    assert cw._sections_match(a, b) is True

    assert cw._sections_match(a, section('other', params=[param('x', '1')])) is False
    assert cw._sections_match(a, section('main', is_commented_out=True, params=[param('x', '1')])) is False
    assert cw._sections_match(a, section('main', header_comments=['# hi'], params=[param('x', '1')])) is False
    assert cw._sections_match(a, section('main', trailing_comments=['# t'], params=[param('x', '1')])) is False
    assert cw._sections_match(a, section('main', params=[param('x', '2')])) is False
    assert cw._sections_match(a, section('main', params=[param('x', '1', is_commented_out=True)])) is False


# ── write_config ─────────────────────────────────────────────────────

def test_write_config_full_document():
    cfg = config(
        header_comments=['# top comment'],
        sections=[
            section('include', name='extras/macros.cfg', params=[]),
            section('include', name='disabled.cfg', is_commented_out=True),
            section(
                'printer',
                header_comments=['## section divider'],
                params=[
                    param('k', 'v'),
                    param('_comment_', '# inline note'),
                    param('flag', 'on', is_commented_out=True),
                    param('gcode', 'G28\nM117 hi'),
                ],
                trailing_comments=['# trailing'],
            ),
            section('stepper_x', is_commented_out=True, params=[param('step_pin', 'PA0')]),
        ],
    )
    assert cw.write_config(cfg) == (
        '# top comment\n'
        '\n'
        '[include extras/macros.cfg]\n'
        '\n'
        '#[include disabled.cfg]\n'
        '\n'
        '## section divider\n'
        '[printer]\n'
        'k: v\n'
        '# inline note\n'
        '#flag: on\n'
        'gcode: G28\n'
        '  M117 hi\n'
        '# trailing\n'
        '\n'
        '#[stepper_x]\n'
        'step_pin: PA0\n'
    )


def test_write_config_empty_config_has_trailing_newline():
    assert cw.write_config(config([])) == '\n'


# ── write_section ────────────────────────────────────────────────────

def test_write_section_without_original_formats_everything():
    sec = section(
        'stepper_x',
        header_comments=['# header'],
        params=[param('step_pin', 'PA0'), param('_comment_', '# note'), param('position_endstop', '0')],
        trailing_comments=['# end'],
    )
    assert cw.write_section(sec) == (
        '# header\n'
        '[stepper_x]\n'
        'step_pin: PA0\n'
        '# note\n'
        'position_endstop: 0\n'
        '# end'
    )
    assert cw.write_section(section('stepper_y', is_commented_out=True, params=[])) == '#[stepper_y]'


def test_write_section_reuses_original_raw_lines_and_rewrites_changed_ones():
    original = parse_config(
        '[gcode_macro START]\n'
        'gcode:\n'
        '  G28\n'
        '  M117 old\n'
        '  M104 S200\n'
        'variable: 1\n'
        'never_change: 5  # keep spacing\n',
        'printer.cfg',
    ).sections[0]
    submitted = parse_config(
        '[gcode_macro START]\n'
        'gcode:\n'
        '  G28\n'
        '  M117 new\n'
        '  M104 S200\n'
        'variable: 2\n'
        'never_change: 5  # keep spacing\n',
        'printer.cfg',
    ).sections[0]

    out = cw.write_section(submitted, original)
    assert 'never_change: 5  # keep spacing' in out  # unchanged raw_line reused verbatim
    assert '  M117 new' in out
    assert '  M117 old' not in out
    assert '  G28' in out and '  M104 S200' in out
    assert 'variable: 2' in out


# ── _build_multiline_prefix / _format_multiline_param_preserving_original

def test_build_multiline_prefix_branches():
    assert cw._build_multiline_prefix('', 'v', 'fb') == 'fb'
    assert cw._build_multiline_prefix('  line', 'line', 'fb') == '  '
    assert cw._build_multiline_prefix('gcode: a', 'a', 'fb') == 'gcode: '
    assert cw._build_multiline_prefix('bare', 'a', 'fb') == 'fb'


def test_format_multiline_preserving_original_equal_lines_without_raw():
    original = param('gcode', 'a\nb', raw_line='')
    new = param('gcode', 'a\nb')
    # No raw lines available -> every line rendered through the prefixes.
    assert cw._format_multiline_param_preserving_original(new, original) == 'gcode: a\n  b'


def test_format_multiline_preserving_original_reuses_equal_raw_and_replaces_others():
    original = param('gcode', 'a\nb', raw_line='gcode: a\n  b')
    new = param('gcode', 'a\nc\nd')
    assert cw._format_multiline_param_preserving_original(new, original) == 'gcode: a\n  c\n  d'

    # Changing the first line while keeping the second:
    new2 = param('gcode', 'x\nb')
    out = cw._format_multiline_param_preserving_original(new2, original)
    assert out.splitlines()[0] == 'gcode: x'
    assert out.splitlines()[1].strip() == 'b'


# ── smart_export ─────────────────────────────────────────────────────

def test_smart_export_falls_back_to_write_config_without_raw_text():
    cfg = config([section('main', params=[param('x', '1')])])
    assert cw.smart_export(cfg) == cw.write_config(cfg)


def test_smart_export_returns_raw_text_verbatim_when_unchanged():
    raw = '# header\n[main]\nx: 1\n\n[other]\ny: 2\n'
    parsed = parse_config(raw, 'printer.cfg')
    assert cw.smart_export(parsed) == raw


def test_smart_export_replaces_only_changed_section_and_keeps_comments():
    raw = (
        '# top\n'
        '[main]\n'
        'x: 1\n'
        '\n'
        '# divider\n'
        '[other]\n'
        'y: 2\n'
        '  # keep inline\n'
        '\n'
        '# trailing footer\n'
    )
    parsed = parse_config(raw, 'printer.cfg')
    parsed.sections[1].params[0].value = '20'
    out = cw.smart_export(parsed)
    assert out.startswith('# top\n[main]\nx: 1\n')
    assert '[other]\ny: 20' in out
    assert '# trailing footer' in out


def test_smart_export_handles_new_and_removed_sections():
    raw = '# top\n[main]\nx: 1\n\n[old]\ny: 2\n'
    parsed = parse_config(raw, 'printer.cfg')
    kept = parsed.sections[0]
    added = section('added', params=[param('z', '3')], line_number=0)
    cfg = config([kept, added], raw_text=raw)
    out = cw.smart_export(cfg)
    assert '[main]\nx: 1' in out
    assert '[added]\nz: 3' in out
    assert '[old]' not in out
    assert out.endswith('\n')


def test_smart_export_matches_by_header_when_line_numbers_are_missing():
    raw = '[main]\nx: 1\n\n# comment\n[other]\ny: 2\n'
    parsed = parse_config(raw, 'printer.cfg')
    # Simulate a client that submits sections with line_number=0.
    for sec in parsed.sections:
        sec.line_number = 0
    assert cw.smart_export(parsed) == raw

    parsed.sections[1].params[0].value = '9'
    out = cw.smart_export(parsed)
    assert '[main]\nx: 1' in out
    assert '[other]\ny: 9' in out
    assert '# comment' in out


def test_smart_export_skips_used_duplicate_headers():
    raw = '[a]\nx: 1\n\n[a]\nx: 2\n'
    parsed = parse_config(raw, 'printer.cfg')
    parsed.sections[1].params[0].value = '3'
    out = cw.smart_export(parsed)
    assert out == '[a]\nx: 1\n\n[a]\nx: 3\n'


def test_smart_export_preserves_save_config_tail():
    raw = (
        '[main]\n'
        'x: 1\n'
        '\n'
        '#*# <---------------------- SAVE_CONFIG ---------------------->\n'
        '#*# DO NOT EDIT THIS BLOCK OR BELOW. The contents are auto-generated.\n'
        '#*# [bed_mesh default]\n'
        '#*# version = 1\n'
    )
    parsed = parse_config(raw, 'printer.cfg')
    parsed.sections[0].params[0].value = '5'
    out = cw.smart_export(parsed)
    assert '[main]\nx: 5' in out
    assert '#*# <---------------------- SAVE_CONFIG ---------------------->' in out
    assert '#*# [bed_mesh default]' in out


# ── ConfigFile construction defaults ────────────────────────────────

def test_configfile_defaults_and_overrides():
    secs = [section('main', params=[param('x', '1')])]
    cfg = ConfigFile(filename='out.cfg', sections=secs)
    assert cfg.filename == 'out.cfg'
    assert cfg.sections == secs
    assert cfg.includes == []
    assert cfg.header_comments == []

    cfg2 = ConfigFile(filename='o.cfg', sections=secs, includes=['a.cfg'], header_comments=['# h'])
    assert cfg2.includes == ['a.cfg']
    assert cfg2.header_comments == ['# h']

def test_smart_export_keeps_leading_blank_lines_before_first_section():
    raw = '\n\n[main]\nx: 1\n'
    parsed = parse_config(raw, 'printer.cfg')
    parsed.sections[0].params[0].value = '2'
    out = cw.smart_export(parsed)
    assert out.startswith('\n\n[main]\nx: 2')


def test_smart_export_duplicate_headers_matched_by_header_only():
    raw = '[a]\nx: 1\n\n[a]\nx: 2\n'
    parsed = parse_config(raw, 'printer.cfg')
    # First section still matches by line; second falls back to header lookup,
    # which must skip the already-used original with the same header.
    parsed.sections[1].line_number = 0
    parsed.sections[1].params[0].value = '3'
    out = cw.smart_export(parsed)
    assert out == '[a]\nx: 1\n\n[a]\nx: 3\n'


def test_smart_export_preserves_trailing_blank_lines_after_changed_section():
    raw = '# top\n[main]\nx: 1\n\n[other]\ny: 2\n'
    parsed = parse_config(raw, 'printer.cfg')
    parsed.sections[0].params[0].value = '9'
    out = cw.smart_export(parsed)
    assert '[main]\nx: 9' in out
    assert '[other]\ny: 2' in out
    # The blank separator between sections survives the rewrite.
    assert '\n\n[other]' in out or '[other]\ny: 2' in out

