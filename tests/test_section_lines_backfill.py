"""#74 part 2 — a parsed section's TEXT always carries its model section.

The law (Sir's call, #74): fix the add operation, leave the ApplyDialog /
ExportDialog `line_number < 1` guards exactly as they are — they stay the
honest floor for any other line-0 source. The frontend half (commit 1 of this
card) puts an added section into the file's text at click time. This half is
the receiving end: `_config_update_to_config_file` copies a submitted section's
`line_number` VERBATIM and `_reconcile_param_lines` restores PARAM lines only,
so a section the graph editor added (line 0) kept line 0 even when its header
was sitting right there in the raw text — every SECTION-anchored finding
(missing required param, validator.py `_check_missing_required_params`) then
landed on line 0 and the editor could not anchor it.

The fix is a backfill, not a rewrite: after the param reconciliation, a
submitted section whose line is 0/None takes the header's real line from the
fresh re-parse, matched by `full_header` with the same consumed-pool ordering
discipline `_reconcile_param_lines` uses (two sections never share one text
header). Sections that already carry a real line are untouched, and a section
the text never carried STAYS at 0 — the backfill can invent a line only where
the text proves one exists.
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))

from parser.config_parser import parse_config, parse_section_header  # noqa: E402
from parser.validator import validate_config  # noqa: E402
from models.config_models import ConfigUpdate, ParamUpdate, SectionUpdate  # noqa: E402
from api.routes import _config_update_to_config_file  # noqa: E402

PRINTER_ONLY = "[printer]\nkinematics: corexy\n"


def _header_line(text: str, header: str) -> int:
    """1-based line of a header's first occurrence — the ground truth."""
    for idx, raw in enumerate(text.splitlines()):
        stripped = raw.strip()
        if stripped == f"[{header}]" or stripped == f"#[{header}]":
            return idx + 1
    raise AssertionError(f"fixture has no [{header}] header")


def _section_update(full_header: str, params=(), line_number: int = 0) -> SectionUpdate:
    sec_type, sec_name = parse_section_header(full_header)
    return SectionUpdate(
        section_type=sec_type,
        section_name=sec_name,
        full_header=full_header,
        line_number=line_number,
        params=[
            ParamUpdate(key=key, value=value, is_commented_out=False, comment='')
            for key, value in params
        ],
        header_comments=[],
        trailing_comments=[],
        is_commented_out=False,
    )


def _rebuild(raw_text: str, sections: list[SectionUpdate]):
    """What the validate endpoints actually reconstruct from the posted model."""
    cu = ConfigUpdate(
        filename='printer.cfg',
        sections=sections,
        includes=[],
        header_comments=[],
        raw_text=raw_text,
    )
    return _config_update_to_config_file(cu)


def _section(config, full_header: str):
    found = config.get_section(full_header)
    assert found is not None, f'{full_header} missing from the rebuilt config'
    return found


def _findings(config, section: str, needle: str):
    result = validate_config(config, gcode_registry=False)
    return [e for e in result.errors if e.section == section and needle in e.message]


# ── pins ────────────────────────────────────────────────────────────────


def test_param_anchored_finding_already_reaches_its_line():
    """Mechanism quote, green at birth: a param that exists in the text gets a
    real line from `_reconcile_param_lines`, so a param-anchored finding is
    already anchored. The section-line backfill must not disturb that."""
    text = PRINTER_ONLY + "\n[fan]\npin:\n"
    rebuilt = _rebuild(text, [
        _section_update('printer', [('kinematics', 'corexy')], line_number=1),
        _section_update('fan', [('pin', '')]),
    ])
    assert _section(rebuilt, 'fan').get_param('pin').line_number == _header_line(text, 'fan') + 1
    hits = _findings(rebuilt, 'fan', 'Empty value')
    assert hits, 'a present-but-empty required param must report an empty-value finding'
    assert hits[0].line_number == _header_line(text, 'fan') + 1


def test_section_anchored_finding_reaches_the_header_line():
    """RED before the backfill: the section the add-menu created carries
    line_number 0, but its header IS in the text — the missing-required
    finding has a real line to live on and used to be dumped on line 0."""
    text = PRINTER_ONLY + "\n[heater_bed]\n"
    rebuilt = _rebuild(text, [
        _section_update('printer', [('kinematics', 'corexy')], line_number=1),
        _section_update('heater_bed'),
    ])
    hits = _findings(rebuilt, 'heater_bed', 'is missing')
    assert hits, 'a required param absent from both halves must still be reported'
    assert hits[0].line_number == _header_line(text, 'heater_bed'), (
        'a section-anchored finding on a section that IS in the text may never '
        'be filed at line 0 — that is the leak #74 closes'
    )


def test_section_the_text_never_carried_stays_at_line_zero():
    """The floor, deliberately unpinned-to: no header in the text means no
    line to backfill. Inventing one would point the editor at a line that
    holds someone else's config."""
    rebuilt = _rebuild(PRINTER_ONLY, [
        _section_update('printer', [('kinematics', 'corexy')], line_number=1),
        _section_update('fan'),
    ])
    assert _section(rebuilt, 'fan').line_number == 0
    hits = _findings(rebuilt, 'fan', 'is missing')
    assert hits and all(e.line_number == 0 for e in hits), (
        'the ApplyDialog/ExportDialog line_number < 1 guards remain the honest '
        'floor for a section that exists in the model only'
    )


def test_a_commented_header_never_backfills_a_live_section():
    """A '#[fan]' block is inert text — its line belongs to a commented-out
    section. An ACTIVE line-0 section must never claim it: the pool holds
    only un-commented headers, so with nothing to prove the line the floor
    holds and the finding stays at 0."""
    text = PRINTER_ONLY + "\n#[fan]\n#pin: PB0\n"
    rebuilt = _rebuild(text, [
        _section_update('printer', [('kinematics', 'corexy')], line_number=1),
        _section_update('fan'),
    ])
    assert _section(rebuilt, 'fan').line_number == 0, (
        'an active section must not be anchored onto a #[fan] block'
    )
    hits = _findings(rebuilt, 'fan', 'is missing')
    assert hits and all(e.line_number == 0 for e in hits)


def test_backfilled_line_matches_the_header_after_materialize_and_reparse():
    """The two halves of #74 end to end: materialize the added section into the
    text (what `materializeFileText` does in the frontend), re-post, and the
    model's line-0 section lands on the header's real line — the same line a
    fresh parse of that text reports."""
    model = [
        _section_update('printer', [('kinematics', 'corexy')], line_number=1),
        _section_update('fan', [('pin', '')]),
    ]
    before = _rebuild(PRINTER_ONLY, model)
    assert _section(before, 'fan').line_number == 0, 'text never carried it: floor holds'

    materialized = PRINTER_ONLY + "\n[fan]\npin:\n"
    after = _rebuild(materialized, model)
    expected = _header_line(materialized, 'fan')
    assert _section(after, 'fan').line_number == expected
    assert parse_config(materialized, 'printer.cfg').get_section('fan').line_number == expected, (
        'the backfilled line must be the line a re-parse of the same text finds'
    )
    # Params that came from the text keep their own lines; the section line
    # does not shadow them.
    assert _section(after, 'fan').get_param('pin').line_number == expected + 1


def test_duplicate_headers_never_share_one_text_header():
    """Consumed-pool ordering: two model sections with the same header take the
    two headers in declaration order — never the same line twice (and never a
    line that belongs to a header another section already claimed)."""
    text = "[fan]\npin: PB0\n\n[fan]\npin: PC1\n"
    rebuilt = _rebuild(text, [_section_update('fan'), _section_update('fan')])
    fan_sections = [s for s in rebuilt.sections if s.full_header == 'fan']
    assert [s.line_number for s in fan_sections] == [1, 4]


def test_a_section_with_a_real_line_number_is_left_alone():
    """The backfill fills 0/None, nothing else: a submitted line that is
    already real survives, even when the text header sits elsewhere."""
    text = PRINTER_ONLY + "\n[fan]\npin: PB0\n"
    rebuilt = _rebuild(text, [
        _section_update('printer', [('kinematics', 'corexy')], line_number=1),
        _section_update('fan', [('pin', 'PB0')], line_number=7),
    ])
    assert _section(rebuilt, 'fan').line_number == 7


def test_materialized_empty_param_is_present_and_no_default_is_invented():
    """The other half of the law: what the frontend materialized reads back as
    a PRESENT param with value '', and nothing sneaks a schema default in.
    Present-but-empty is what converts a location-less 'missing' into an
    anchored 'Empty value' — default-filling would hide the finding."""
    text = PRINTER_ONLY + "\n[fan]\npin:\n"
    rebuilt = _rebuild(text, [
        _section_update('printer', [('kinematics', 'corexy')], line_number=1),
        _section_update('fan', [('pin', '')]),
    ])
    fan = _section(rebuilt, 'fan')
    assert [p.key for p in fan.params] == ['pin'], 'params come from the model, never from a schema'
    assert fan.get_all_param('pin')[0].value == ''
    assert fan.get_param('pin') is not None, 'value "" is PRESENT, not absent'
    missing = _findings(rebuilt, 'fan', 'is missing')
    empty = _findings(rebuilt, 'fan', 'Empty value')
    assert empty and not missing, (
        'a materialized required param must report an empty value AT A LINE, '
        'never a missing param with nowhere to point'
    )


def test_backfill_never_adds_a_section_the_model_lacks():
    """Lines only, never content: a header that lives in the text but not in
    the posted model stays out of the rebuilt config — the backfill is not a
    way for deleted sections to sneak back in through their own text."""
    text = PRINTER_ONLY + "\n[fan]\npin: PB0\n"
    rebuilt = _rebuild(text, [
        _section_update('printer', [('kinematics', 'corexy')], line_number=1),
    ])
    assert [s.full_header for s in rebuilt.sections] == ['printer']


def test_no_raw_text_leaves_every_line_as_submitted():
    """A model posted with no text at all (the AI loop's shape) must be
    untouched by the backfill — there is no text to read lines from. The
    submitted line must SURVIVE (asserting on a submitted 0 would be a
    fixture tautology: nothing could make it fail)."""
    rebuilt = _rebuild('', [_section_update('fan', [('pin', 'PB0')], line_number=7)])
    assert _section(rebuilt, 'fan').line_number == 7
